"""Computer 级控制租约（任务书 §7.5）。

Browser 与 Desktop 共用同一控制权，避免两个租约互相争抢：
- ``lease_token`` 单调递增，所有写操作必须携带当前 token（Fencing）；
- 用户接管后 Agent 输入操作必须被拒绝；
- 租约变更同步 BrowserSession 租约与 Browser Service 进程内控制者。
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.browser import BrowserSession
from app.models.computer import ComputerControlLease
from app.models.sandbox import SandboxInstance
from app.services.sandbox.common import emit_event, emit_event_detached

from .policy import ComputerControlConflict, ComputerLeaseStale

logger = logging.getLogger("ai_plat.computer.lease")

_ACTIVE_BROWSER_STATUSES = (
    "created", "starting", "ready", "agent_running", "user_takeover",
    "waiting_approval", "interrupted",
)


def _utcnow() -> datetime:
    return datetime.utcnow()


def _ttl(ttl_seconds: int) -> int:
    return max(30, int(ttl_seconds or settings.COMPUTER_CONTROL_LEASE_SECONDS or 180))


def _expired(row: ComputerControlLease, now: datetime) -> bool:
    return row.expires_at is None or row.expires_at <= now


async def _row(
    db: AsyncSession, workspace_id: int, sandbox: Optional[SandboxInstance] = None,
) -> ComputerControlLease:
    row = (await db.execute(
        select(ComputerControlLease).where(
            ComputerControlLease.workspace_id == int(workspace_id))
    )).scalar_one_or_none()
    if row is None:
        row = ComputerControlLease(
            workspace_id=int(workspace_id),
            sandbox_id=int(sandbox.id) if sandbox else None,
            sandbox_generation=int(sandbox.generation) if sandbox else None,
            controller_type="none",
            lease_token=0,
            status="idle",
        )
        db.add(row)
        await db.flush()
    elif sandbox is not None:
        row.sandbox_id = int(sandbox.id)
        row.sandbox_generation = int(sandbox.generation)
    return row


async def status(db: AsyncSession, workspace_id: int) -> dict:
    row = (await db.execute(
        select(ComputerControlLease).where(
            ComputerControlLease.workspace_id == int(workspace_id))
    )).scalar_one_or_none()
    if row is None:
        return {"controller_type": "none", "lease_token": 0, "status": "idle",
                "expires_at": None, "sandbox_generation": None}
    return {
        "controller_type": row.controller_type or "none",
        "controller_id": row.controller_id,
        "lease_token": int(row.lease_token or 0),
        "status": row.status or "idle",
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "sandbox_id": row.sandbox_id,
        "sandbox_generation": row.sandbox_generation,
        "heartbeat_at": row.heartbeat_at.isoformat() if row.heartbeat_at else None,
    }


async def ensure_agent_input_allowed(db: AsyncSession, workspace_id: int) -> None:
    """用户接管期间禁止 Agent 桌面键鼠输入（任务书 §7.5）。"""
    row = (await db.execute(
        select(ComputerControlLease).where(
            ComputerControlLease.workspace_id == int(workspace_id))
    )).scalar_one_or_none()
    if row is None:
        return
    if row.controller_type == "user" and not _expired(row, _utcnow()):
        raise ComputerControlConflict("用户正在接管 Computer，Agent 桌面输入已暂停")


async def _audit_rejected(
    workspace_id: int, action: str, reason: str, *,
    sandbox_id: Optional[int] = None, generation: Optional[int] = None,
) -> None:
    """拒绝/冲突事件独立提交，避免主事务回滚吞掉审计（§7.5 / §9.1）。"""
    try:
        await emit_event_detached(
            "computer.control.rejected",
            workspace_id=int(workspace_id), sandbox_id=sandbox_id,
            generation=generation,
            payload={"action": action, "reason": reason},
        )
    except Exception as exc:  # noqa: BLE001 审计失败不改变业务拒绝结果
        logger.info("控制权拒绝事件写入失败：%s", exc)


async def _sync_browser_control(
    db: AsyncSession, workspace_id: int, controller_type: str,
    *, ttl_seconds: int, reason: str,
) -> list[dict]:
    """同步 BrowserSession 租约并通知 Browser Service（规则 107）。"""
    rows = (await db.execute(
        select(BrowserSession).where(
            BrowserSession.workspace_id == int(workspace_id),
            BrowserSession.status.in_(_ACTIVE_BROWSER_STATUSES),
        )
    )).scalars().all()
    now = _utcnow()
    synced: list[dict] = []
    for row in rows:
        new_version = int(row.control_lease_version or 0) + 1
        row.control_owner = controller_type
        row.control_lease_version = new_version
        row.control_lease_expires_at = (
            now + timedelta(seconds=ttl_seconds)
            if controller_type in ("agent", "user") else None
        )
        if controller_type == "user":
            row.status = "user_takeover"
        elif controller_type == "agent":
            row.status = "agent_running"
        elif row.status not in ("interrupted", "waiting_approval"):
            row.status = "ready"
        row.last_active_at = now
        row.updated_at = now
        synced.append({
            "session_id": row.id,
            "lease_version": new_version,
            "controller": controller_type,
            "mode": row.mode,
        })
    if synced:
        await db.flush()
    # Browser Service 进程内控制者必须同步，否则用户交还后 Agent 仍被拒绝
    try:
        from app.services.browser import browser_client

        for item in synced:
            try:
                await browser_client.set_control(
                    item["session_id"], control_owner=controller_type,
                    control_lease_version=item["lease_version"],
                )
            except Exception as exc:  # noqa: BLE001 服务不可达不影响数据库权威状态
                logger.info(
                    "同步 Browser Service 控制权失败（%s, %s）：%s",
                    item["session_id"], reason, exc,
                )
    except Exception as exc:  # noqa: BLE001
        logger.info("Browser Service 控制权同步跳过：%s", exc)
    return synced


async def takeover(
    db: AsyncSession, *, workspace_id: int, sandbox: SandboxInstance,
    controller_id: str, ttl_seconds: int = 0,
) -> dict:
    """用户接管（强制迁移控制权）。"""
    ttl = _ttl(ttl_seconds)
    row = await _row(db, workspace_id, sandbox)
    new_token = int(row.lease_token or 0) + 1
    now = _utcnow()
    result = await db.execute(
        update(ComputerControlLease)
        .where(
            ComputerControlLease.workspace_id == int(workspace_id),
            ComputerControlLease.lease_token == int(row.lease_token or 0),
        )
        .values(
            controller_type="user",
            controller_id=controller_id,
            lease_token=new_token,
            status="user_controlled",
            sandbox_id=int(sandbox.id),
            sandbox_generation=int(sandbox.generation),
            expires_at=now + timedelta(seconds=ttl),
            heartbeat_at=now,
            updated_at=now,
        )
    )
    if result.rowcount != 1:
        await db.rollback()
        await _audit_rejected(
            workspace_id, "takeover", "lease_changed",
            sandbox_id=int(sandbox.id), generation=int(sandbox.generation),
        )
        raise ComputerControlConflict("接管失败：控制状态已变化，请重试")
    await _sync_browser_control(
        db, workspace_id, "user", ttl_seconds=ttl, reason="user_takeover",
    )
    await emit_event(
        db, "computer.control.takeover",
        workspace_id=int(workspace_id), sandbox_id=int(sandbox.id),
        generation=int(sandbox.generation),
        payload={"controller_id": controller_id, "lease_token": new_token,
                 "ttl_seconds": ttl},
    )
    await db.commit()
    return {
        "controller_type": "user",
        "controller_id": controller_id,
        "lease_token": new_token,
        "expires_at": (now + timedelta(seconds=ttl)).isoformat(),
        "sandbox_id": int(sandbox.id),
        "sandbox_generation": int(sandbox.generation),
    }


async def acquire_agent(
    db: AsyncSession, *, workspace_id: int, sandbox: SandboxInstance,
    controller_id: str, ttl_seconds: int = 0,
    expected_token: Optional[int] = None,
) -> dict:
    """Agent 获取控制权（用户接管或未过期时拒绝）。"""
    ttl = _ttl(ttl_seconds)
    row = await _row(db, workspace_id, sandbox)
    now = _utcnow()
    if expected_token is not None and int(row.lease_token or 0) != int(expected_token):
        await _audit_rejected(
            workspace_id, "agent_acquire", "stale_token",
            sandbox_id=int(sandbox.id), generation=int(sandbox.generation),
        )
        raise ComputerLeaseStale("控制租约版本已过期")
    if row.controller_type == "user" and not _expired(row, now):
        await _audit_rejected(
            workspace_id, "agent_acquire", "user_controlled",
            sandbox_id=int(sandbox.id), generation=int(sandbox.generation),
        )
        raise ComputerControlConflict("用户正在接管 Computer，Agent 必须等待交还")
    if row.controller_type == "agent" and not _expired(row, now) and (
        expected_token is None or int(row.lease_token) == int(expected_token)
    ):
        row.expires_at = now + timedelta(seconds=ttl)
        row.heartbeat_at = now
        await db.flush()
        return {
            "controller_type": "agent",
            "controller_id": row.controller_id,
            "lease_token": int(row.lease_token),
            "expires_at": row.expires_at.isoformat(),
        }
    new_token = int(row.lease_token or 0) + 1
    result = await db.execute(
        update(ComputerControlLease)
        .where(
            ComputerControlLease.workspace_id == int(workspace_id),
            ComputerControlLease.lease_token == int(row.lease_token or 0),
        )
        .values(
            controller_type="agent",
            controller_id=controller_id,
            lease_token=new_token,
            status="agent_controlled",
            sandbox_id=int(sandbox.id),
            sandbox_generation=int(sandbox.generation),
            expires_at=now + timedelta(seconds=ttl),
            heartbeat_at=now,
            updated_at=now,
        )
    )
    if result.rowcount != 1:
        await db.rollback()
        await _audit_rejected(
            workspace_id, "agent_acquire", "lease_changed",
            sandbox_id=int(sandbox.id), generation=int(sandbox.generation),
        )
        raise ComputerControlConflict("获取控制权失败：控制状态已变化，请重试")
    await _sync_browser_control(
        db, workspace_id, "agent", ttl_seconds=ttl, reason="agent_acquire",
    )
    await emit_event(
        db, "computer.control.agent",
        workspace_id=int(workspace_id), sandbox_id=int(sandbox.id),
        generation=int(sandbox.generation),
        payload={"controller_id": controller_id, "lease_token": new_token,
                 "ttl_seconds": ttl},
    )
    await db.commit()
    return {
        "controller_type": "agent",
        "controller_id": controller_id,
        "lease_token": new_token,
        "expires_at": (now + timedelta(seconds=ttl)).isoformat(),
    }


async def release(
    db: AsyncSession, *, workspace_id: int, controller_type: str,
    controller_id: str, lease_token: int,
) -> dict:
    row = (await db.execute(
        select(ComputerControlLease).where(
            ComputerControlLease.workspace_id == int(workspace_id))
    )).scalar_one_or_none()
    if row is None:
        await _audit_rejected(workspace_id, "release", "lease_missing")
        raise ComputerLeaseStale("Computer 控制租约不存在")
    if int(row.lease_token or 0) != int(lease_token):
        await _audit_rejected(
            workspace_id, "release", "stale_token",
            sandbox_id=row.sandbox_id, generation=row.sandbox_generation,
        )
        raise ComputerLeaseStale(
            f"控制租约版本已过期（提交 {lease_token}，当前 {row.lease_token}）"
        )
    if (row.controller_type or "none") != controller_type:
        await _audit_rejected(
            workspace_id, "release", "controller_mismatch",
            sandbox_id=row.sandbox_id, generation=row.sandbox_generation,
        )
        raise ComputerControlConflict(
            f"当前控制者为 {row.controller_type}，不能由 {controller_type} 释放"
        )
    if controller_id and row.controller_id and row.controller_id != controller_id:
        await _audit_rejected(
            workspace_id, "release", "controller_id_mismatch",
            sandbox_id=row.sandbox_id, generation=row.sandbox_generation,
        )
        raise ComputerControlConflict("控制者 ID 不匹配，不能释放他人租约")
    new_token = int(row.lease_token or 0) + 1
    now = _utcnow()
    result = await db.execute(
        update(ComputerControlLease)
        .where(
            ComputerControlLease.workspace_id == int(workspace_id),
            ComputerControlLease.lease_token == int(lease_token),
        )
        .values(
            controller_type="none",
            controller_id=None,
            lease_token=new_token,
            status="idle",
            expires_at=None,
            heartbeat_at=now,
            updated_at=now,
        )
    )
    if result.rowcount != 1:
        await db.rollback()
        await _audit_rejected(
            workspace_id, "release", "lease_changed",
            sandbox_id=row.sandbox_id, generation=row.sandbox_generation,
        )
        raise ComputerControlConflict("释放失败：控制状态已变化")
    await _sync_browser_control(
        db, workspace_id, "none", ttl_seconds=0, reason="release",
    )
    await emit_event(
        db, "computer.control.release",
        workspace_id=int(workspace_id), sandbox_id=row.sandbox_id,
        generation=row.sandbox_generation,
        payload={"lease_token": new_token, "previous_controller": controller_type},
    )
    await db.commit()
    return {"controller_type": "none", "lease_token": new_token, "status": "idle"}


async def expire_stale(db: AsyncSession, *, limit: int = 50) -> int:
    """清理过期控制租约并写审计事件（§7.5：超时必须审计）。"""
    now = _utcnow()
    rows = (await db.execute(
        select(ComputerControlLease).where(
            ComputerControlLease.controller_type.in_(("user", "agent")),
            ComputerControlLease.expires_at.isnot(None),
            ComputerControlLease.expires_at <= now,
        ).limit(limit)
    )).scalars().all()
    for row in rows:
        previous = row.controller_type
        row.controller_type = "none"
        row.controller_id = None
        row.status = "expired"
        row.lease_token = int(row.lease_token or 0) + 1
        row.expires_at = None
        row.updated_at = now
        await _sync_browser_control(
            db, int(row.workspace_id), "none", ttl_seconds=0, reason="expired",
        )
        await emit_event(
            db, "computer.control.expired",
            workspace_id=int(row.workspace_id), sandbox_id=row.sandbox_id,
            generation=row.sandbox_generation,
            payload={"previous_controller": previous,
                     "lease_token": int(row.lease_token)},
        )
    return len(rows)


async def touch(
    db: AsyncSession, *, workspace_id: int, controller_type: str,
    ttl_seconds: int = 0,
) -> bool:
    now = _utcnow()
    ttl = _ttl(ttl_seconds)
    result = await db.execute(
        update(ComputerControlLease)
        .where(
            ComputerControlLease.workspace_id == int(workspace_id),
            ComputerControlLease.controller_type == controller_type,
        )
        .values(
            expires_at=now + timedelta(seconds=ttl),
            heartbeat_at=now,
        )
    )
    await db.flush()
    return result.rowcount == 1


async def verify(
    db: AsyncSession, *, workspace_id: int, controller_type: str,
    lease_token: int,
) -> ComputerControlLease:
    row = (await db.execute(
        select(ComputerControlLease).where(
            ComputerControlLease.workspace_id == int(workspace_id))
    )).scalar_one_or_none()
    if row is None:
        raise ComputerLeaseStale("Computer 控制租约不存在")
    if (row.controller_type or "none") != controller_type:
        raise ComputerControlConflict(
            f"Computer 当前由 {row.controller_type or 'none'} 控制"
        )
    if int(row.lease_token or 0) != int(lease_token):
        raise ComputerLeaseStale("控制租约版本已过期")
    if _expired(row, _utcnow()):
        raise ComputerLeaseStale("控制租约已过期，请重新获取控制权")
    return row
