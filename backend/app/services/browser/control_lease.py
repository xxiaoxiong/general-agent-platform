"""Agent / User 浏览器控制租约（任务书 §5.3）。

- 同一时刻只有一个控制者；``control_lease_version`` 每次变更单调递增（Fencing）；
- 所有 Agent 写操作必须携带有效版本；旧版本 / 过期 / 已关闭会话一律拒绝；
- 用户接管是安全边界上的显式迁移：Browser Service 的 action_lock 保证
  当前动作完成后才执行下一次动作；
- 租约是数据库权威记录，不是进程内状态（Run / 进程重启后仍可判断控制权）。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.browser import BrowserSession

DEFAULT_LEASE_SECONDS = 180

_ACTIVE_STATUSES = ("created", "starting", "ready", "agent_running", "user_takeover",
                    "waiting_approval", "interrupted")


class BrowserLeaseError(Exception):
    code = "browser_control_conflict"


class BrowserLeaseConflict(BrowserLeaseError):
    """控制权被其他控制者持有。"""

    def __init__(self, message: str, *, owner: str = ""):
        super().__init__(message)
        self.owner = owner


class BrowserStaleLease(BrowserLeaseError):
    """旧租约版本 / 控制者不匹配（Fencing 拒绝）。"""

    code = "browser_stale_lease"


class BrowserSessionClosed(BrowserLeaseError):
    code = "browser_session_closed"


def _utcnow() -> datetime:
    return datetime.utcnow()


def _lease_expired(row: BrowserSession, now: datetime) -> bool:
    return row.control_lease_expires_at is None or row.control_lease_expires_at <= now


async def acquire(
    db: AsyncSession,
    session_id: str,
    *,
    owner: str,
    ttl_seconds: int = DEFAULT_LEASE_SECONDS,
    expected_version: Optional[int] = None,
) -> int:
    """获取 / 续期控制租约，返回新的 lease 版本。

    规则：
    - 无控制者或租约已过期：任何合法控制者可获取；
    - 同一控制者：按 ``expected_version`` 续期（不传则按当前版本续期）；
    - 其他控制者持有：拒绝（用户接管必须走 ``takeover``）。
    """
    if owner not in ("agent", "user"):
        raise ValueError("owner 只能为 agent / user")
    now = _utcnow()
    for _ in range(2):
        row = await db.get(BrowserSession, session_id)
        if row is None:
            raise BrowserLeaseError("浏览器会话不存在")
        if row.status not in _ACTIVE_STATUSES:
            raise BrowserSessionClosed(f"浏览器会话已结束（status={row.status}）")
        if expected_version is not None and int(row.control_lease_version) != int(expected_version):
            raise BrowserStaleLease(
                f"控制租约版本已过期（期望 {expected_version}，当前 {row.control_lease_version}）"
            )
        current_owner = row.control_owner or "none"
        if current_owner not in ("none", owner) and not _lease_expired(row, now):
            raise BrowserLeaseConflict(
                f"浏览器当前由 {current_owner} 控制，不能并发操作；"
                "用户接管后 Agent 必须等待交还",
                owner=current_owner,
            )
        new_version = int(row.control_lease_version) + 1
        result = await db.execute(
            update(BrowserSession)
            .where(
                BrowserSession.id == session_id,
                BrowserSession.control_lease_version == row.control_lease_version,
                BrowserSession.status.in_(_ACTIVE_STATUSES),
            )
            .values(
                control_owner=owner,
                control_lease_version=new_version,
                control_lease_expires_at=now + timedelta(seconds=max(30, int(ttl_seconds))),
                status=("agent_running" if owner == "agent" else "user_takeover"),
                last_active_at=now,
                updated_at=now,
            )
        )
        if result.rowcount == 1:
            await db.commit()
            return new_version
        await db.rollback()
    raise BrowserLeaseConflict("控制租约更新冲突，请重试")


async def takeover(db: AsyncSession, session_id: str, *, ttl_seconds: int = DEFAULT_LEASE_SECONDS) -> int:
    """用户强制接管（需要 operator ACL，由 API 层校验后调用）。

    不等待 Agent 的当前动作在数据库层结束：Browser Service 的 action_lock
    保证动作串行；租约版本递增后，Agent 的后续动作会因版本不匹配被拒绝。
    """
    now = _utcnow()
    row = await db.get(BrowserSession, session_id)
    if row is None:
        raise BrowserLeaseError("浏览器会话不存在")
    if row.status not in _ACTIVE_STATUSES:
        raise BrowserSessionClosed(f"浏览器会话已结束（status={row.status}）")
    new_version = int(row.control_lease_version) + 1
    result = await db.execute(
        update(BrowserSession)
        .where(
            BrowserSession.id == session_id,
            BrowserSession.control_lease_version == row.control_lease_version,
        )
        .values(
            control_owner="user",
            control_lease_version=new_version,
            control_lease_expires_at=now + timedelta(seconds=max(30, int(ttl_seconds))),
            status="user_takeover",
            last_active_at=now,
            updated_at=now,
        )
    )
    if result.rowcount != 1:
        await db.rollback()
        raise BrowserLeaseConflict("用户接管失败：控制状态已变化，请重试")
    await db.commit()
    return new_version


async def release(
    db: AsyncSession, session_id: str, *, owner: str, lease_version: int,
) -> int:
    """释放控制权（用户交还 / Agent 主动释放），版本继续递增。"""
    now = _utcnow()
    row = await db.get(BrowserSession, session_id)
    if row is None:
        raise BrowserLeaseError("浏览器会话不存在")
    if int(row.control_lease_version) != int(lease_version):
        raise BrowserStaleLease(
            f"控制租约版本已过期（提交 {lease_version}，当前 {row.control_lease_version}）"
        )
    if (row.control_owner or "none") != owner:
        raise BrowserLeaseConflict(
            f"当前控制者为 {row.control_owner}，不能由 {owner} 释放",
            owner=row.control_owner or "none",
        )
    new_version = int(row.control_lease_version) + 1
    result = await db.execute(
        update(BrowserSession)
        .where(
            BrowserSession.id == session_id,
            BrowserSession.control_lease_version == int(lease_version),
        )
        .values(
            control_owner="none",
            control_lease_version=new_version,
            control_lease_expires_at=None,
            status="ready" if row.status != "interrupted" else "interrupted",
            last_active_at=now,
            updated_at=now,
        )
    )
    if result.rowcount != 1:
        await db.rollback()
        raise BrowserLeaseConflict("释放控制权失败：控制状态已变化")
    await db.commit()
    return new_version


async def touch(
    db: AsyncSession,
    session_id: str,
    *,
    owner: str = "user",
    ttl_seconds: int = DEFAULT_LEASE_SECONDS,
) -> bool:
    """续期当前控制租约（不递增版本）。

    用户持续操作时若租约到期，Agent 会按“过期可获取”规则抢回控制权，
    导致用户输入被拒绝、控制权来回争夺。WS 输入路径按需调用本方法续期。
    """
    now = _utcnow()
    result = await db.execute(
        update(BrowserSession)
        .where(
            BrowserSession.id == session_id,
            BrowserSession.control_owner == owner,
            BrowserSession.status.in_(_ACTIVE_STATUSES),
        )
        .values(
            control_lease_expires_at=now + timedelta(seconds=max(30, int(ttl_seconds))),
            last_active_at=now,
        )
    )
    await db.commit()
    return result.rowcount == 1


async def verify(
    db: AsyncSession, session_id: str, *, owner: str, lease_version: int,
) -> BrowserSession:
    """校验租约有效（写操作执行前必须调用）。"""
    row = await db.get(BrowserSession, session_id)
    if row is None:
        raise BrowserLeaseError("浏览器会话不存在")
    if row.status not in _ACTIVE_STATUSES:
        raise BrowserSessionClosed(f"浏览器会话已结束（status={row.status}）")
    if (row.control_owner or "none") != owner:
        raise BrowserLeaseConflict(
            f"浏览器当前由 {row.control_owner or 'none'} 控制，{owner} 不能操作",
            owner=row.control_owner or "none",
        )
    if int(row.control_lease_version) != int(lease_version):
        raise BrowserStaleLease(
            f"控制租约版本已过期（提交 {lease_version}，当前 {row.control_lease_version}）"
        )
    if _lease_expired(row, _utcnow()):
        raise BrowserStaleLease("控制租约已过期，请重新获取控制权")
    return row


async def active_session_for_run(db: AsyncSession, run_id: str) -> Optional[BrowserSession]:
    """当前 Run 的活动浏览器会话（最新优先）。"""
    row = (await db.execute(
        select(BrowserSession)
        .where(
            BrowserSession.run_id == run_id,
            BrowserSession.status.in_(_ACTIVE_STATUSES),
        )
        .order_by(BrowserSession.created_at.desc())
        .limit(1)
    )).scalar_one_or_none()
    return row
