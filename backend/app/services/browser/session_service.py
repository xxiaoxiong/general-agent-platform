"""Browser Session 生命周期、权限与控制权服务（Backend Control Plane）。

职责边界（任务书 §3.1）：
- 会话身份 / ACL / 控制租约 / 审批 / 文件与审计在这里；
- 不直接操作 Playwright Page（由 Browser Service 执行）；
- Agent 工具只能通过本服务访问 Browser Service，模型参数不能携带 user/run/project。
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, Optional
from urllib.parse import quote_plus, urlsplit

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.browser import BrowserDownload, BrowserSession
from app.models.sandbox import Workspace
from app.models.user import User

from . import browser_client, control_lease
from .artifacts import (
    BrowserArtifactError, read_upload_bytes, safe_filename, save_download,
    save_screenshot,
)
from .contracts import UNTRUSTED_NOTICE, BrowserActionRequest, BrowserSnapshot
from .control_lease import (
    BrowserLeaseConflict, BrowserSessionClosed, BrowserStaleLease,
)
from .policy import BrowserUrlPolicy, is_dangerous_action_text, preview_token

logger = logging.getLogger("ai_plat.browser.session")

_ACTIVE_STATUSES = ("created", "starting", "ready", "agent_running", "user_takeover",
                    "waiting_approval", "interrupted")
_TERMINAL_STATUSES = ("closed", "expired", "failed")
# Runner Gateway 的基础设施 404：Computer 暂不可用，不等于浏览器会话被关闭
_COMPUTER_TRANSIENT_CODES = frozenset({
    "sandbox_not_ready", "sandbox_container_missing", "sandbox_not_found",
    "runner_not_ready", "computer_runtime_disabled",
})
_MAX_BATCH_ACTIONS = 5
_BATCH_BLOCKED_ACTIONS = frozenset({
    "upload", "confirm", "open", "navigate", "close_tab",
})


class BrowserSessionError(Exception):
    """浏览器会话业务错误（API / Tool 统一映射）。"""

    status_code = 400
    code = "browser_session_error"


class BrowserAgentDisabled(BrowserSessionError):
    status_code = 403
    code = "browser_agent_disabled"


class BrowserSessionNotFound(BrowserSessionError):
    status_code = 404
    code = "browser_session_not_found"


class BrowserSessionExpired(BrowserSessionError):
    status_code = 410
    code = "browser_session_expired"


class BrowserSessionInterrupted(BrowserSessionError):
    status_code = 409
    code = "browser_session_interrupted"


class BrowserAccessDenied(BrowserSessionError):
    status_code = 403
    code = "browser_access_denied"


class BrowserQuotaExceeded(BrowserSessionError):
    status_code = 429
    code = "browser_quota_exceeded"


class BrowserConfirmationRequired(BrowserSessionError):
    status_code = 409
    code = "browser_confirmation_required"


def new_session_id() -> str:
    return f"br{uuid.uuid4().hex[:30]}"


def _utcnow() -> datetime:
    return datetime.utcnow()


def _ttl_seconds(value: int = 0) -> int:
    return max(60, min(86400, int(value or settings.BROWSER_SESSION_TTL)))


def _active_filter():
    return BrowserSession.status.in_(_ACTIVE_STATUSES)


async def _expire_if_needed(db: AsyncSession, row: BrowserSession) -> BrowserSession:
    now = _utcnow()
    if row.expires_at and row.expires_at <= now and row.status not in _TERMINAL_STATUSES:
        try:
            await browser_client.delete_session(row.id)
        except browser_client.BrowserServiceError:
            # Browser Service 不可达时仍要完成平台侧过期，避免列表/详情整页 500
            logger.info("过期会话远端清理失败 session=%s", row.id)
        row.status = "expired"
        row.control_owner = "none"
        row.control_lease_expires_at = None
        row.updated_at = now
        await db.commit()
        raise BrowserSessionExpired("浏览器会话已过期，请重新打开网站")
    return row


async def _count_active_for_user(db: AsyncSession, user_id: int) -> int:
    return int((await db.execute(
        select(func.count()).select_from(BrowserSession).where(
            BrowserSession.user_id == int(user_id),
            _active_filter(),
        )
    )).scalar_one() or 0)


async def create_session(
    db: AsyncSession,
    *,
    user_id: int,
    agent_id: Optional[int] = None,
    run_id: Optional[str] = None,
    thread_id: Optional[str] = None,
    chat_session_id: Optional[int] = None,
    project_id: Optional[int] = None,
    workspace_id: Optional[int] = None,
    mode: str = "agent",
    url: str = "",
    viewport: Optional[dict] = None,
    ttl_seconds: int = 0,
    keep_open: bool = False,
    check_quota: bool = True,
    url_checked: bool = False,
    sandbox_id: Optional[int] = None,
    sandbox_generation: Optional[int] = None,
    browser_runtime_id: str = "",
    browser_profile_id: str = "",
    allowed_origins: Optional[list[str]] = None,
) -> BrowserSession:
    """创建平台 Browser Session（agent / preview 两种模式）。

    ``url_checked`` 仅供已在本进程完成 ``check_navigation`` 的内部调用使用，
    避免同一目标在一次工具调用里重复做 DNS 解析。

    项目会话会绑定当前 Sandbox Generation（任务书 §7.1）；Generation 变化后由
    ``computer_runtime.session_manager`` 统一失效。
    """
    if mode not in ("agent", "preview", "local"):
        raise BrowserSessionError("浏览器会话模式只能是 agent / preview / local")
    if mode == "agent" and not settings.BROWSER_AGENT_ENABLED:
        raise BrowserAgentDisabled(
            "Agent 浏览器能力未启用（BROWSER_AGENT_ENABLED=false）"
        )
    if not browser_client.browser_available():
        raise browser_client.BrowserServiceUnavailable(
            "Computer 浏览器不可用：请启动项目 Computer 并确认 Runner Gateway 正常"
        )
    if mode == "agent" and url and not url_checked:
        await BrowserUrlPolicy.from_settings().check_navigation(url)
    if (mode == "agent" and sandbox_id is None and workspace_id is None
            and project_id is None and bool(settings.COMPUTER_RUNTIME_ENABLED)):
        # ADR-06：未显式选择项目的会话自动挂接用户默认项目，避免生成没有
        # Computer identity 的活动会话；Sandbox 未对该用户开放时明确失败。
        from app.models.user import User
        from app.services.sandbox.common import sandbox_enabled_for
        from app.services.sandbox.projects import default_project

        user = await db.get(User, int(user_id))
        if user is not None and sandbox_enabled_for(user.id):
            project = await default_project(db, user)
            project_id = int(project.id)
        else:
            raise BrowserSessionError("会话未绑定项目，无法创建 Computer 浏览器会话")
    if check_quota and int(settings.BROWSER_AGENT_MAX_SESSIONS_PER_USER) > 0:
        active = await _count_active_for_user(db, user_id)
        if active >= int(settings.BROWSER_AGENT_MAX_SESSIONS_PER_USER):
            raise BrowserQuotaExceeded(
                f"每个用户最多同时保留 {settings.BROWSER_AGENT_MAX_SESSIONS_PER_USER} 个"
                "浏览器会话，请先关闭其他会话"
            )
    width = int((viewport or {}).get("width") or settings.BROWSER_VIEWPORT_WIDTH)
    height = int((viewport or {}).get("height") or settings.BROWSER_VIEWPORT_HEIGHT)
    width = max(320, min(3840, width))
    height = max(240, min(2160, height))
    if sandbox_id is None and workspace_id is None and project_id:
        # 项目会话：Workspace 由 Project 唯一决定（调用方无需传内部 ID）
        workspace = (await db.execute(
            select(Workspace).where(
                Workspace.project_id == int(project_id),
                Workspace.deleted_at.is_(None),
            )
        )).scalar_one_or_none()
        if workspace is not None:
            workspace_id = int(workspace.id)
    if sandbox_id is None and workspace_id:
        # 项目会话必须绑定当前 Computer Generation；Sandbox 未就绪时不绑定，
        # 由调用方按能力缺失处理（不伪造 generation）。
        try:
            from app.services.sandbox.runtime import latest_sandbox

            sandbox = await latest_sandbox(db, int(workspace_id))
            if sandbox is not None and sandbox.observed_state == "ready":
                sandbox_id = int(sandbox.id)
                sandbox_generation = int(sandbox.generation)
        except Exception:  # noqa: BLE001 绑定失败不阻断旧链路
            pass
    session_id = new_session_id()
    ttl = _ttl_seconds(ttl_seconds)
    row = BrowserSession(
        id=session_id,
        browser_service_session_id=session_id,
        run_id=run_id,
        thread_id=thread_id,
        chat_session_id=chat_session_id,
        user_id=int(user_id),
        agent_id=agent_id,
        project_id=project_id,
        workspace_id=workspace_id,
        sandbox_id=sandbox_id,
        sandbox_generation=sandbox_generation,
        browser_runtime_id=(browser_runtime_id or "")[:80] or None,
        browser_profile_id=(browser_profile_id or "")[:80] or None,
        connection_status="connecting",
        mode=mode,
        status="starting",
        generation=1,
        control_owner="none",
        control_lease_version=0,
        keep_open=bool(keep_open),
        checkpoint_json={
            "viewport": {"width": width, "height": height}, "last_url": url,
            "allowed_origins": list(allowed_origins or []),
        },
        expires_at=_utcnow() + timedelta(seconds=ttl),
        last_active_at=_utcnow(),
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    try:
        remote = await browser_client.create_session(
            session_id, mode=mode, url=url, width=width, height=height,
            # Run 绑定的会话（含 Agent 的 preview 会话）在 Run 结束后保留，
            # 便于用户查看最终页面并接管；只有显式 TTL 才回收。
            persistent=bool(run_id),
            allowed_origins=list(allowed_origins or []),
            ttl_seconds=ttl,
        )
    except browser_client.BrowserServiceError as exc:
        row.status = "failed"
        row.updated_at = _utcnow()
        await db.commit()
        raise
    except Exception:
        row.status = "failed"
        row.updated_at = _utcnow()
        await db.commit()
        raise
    row.status = "ready"
    row.connection_status = "connected"
    row.last_seen_at = _utcnow()
    row.current_url = str(remote.get("url") or url or "")
    row.current_title = str(remote.get("title") or "")
    row.active_tab_id = str(remote.get("tab_id") or "")
    row.updated_at = _utcnow()
    row.last_active_at = _utcnow()
    checkpoint = dict(row.checkpoint_json or {})
    checkpoint.update({"last_url": row.current_url, "active_tab_id": row.active_tab_id})
    row.checkpoint_json = checkpoint
    await db.commit()
    await db.refresh(row)
    return row


async def get_session(db: AsyncSession, session_id: str) -> BrowserSession:
    row = await db.get(BrowserSession, session_id)
    if row is None:
        raise BrowserSessionNotFound("浏览器会话不存在")
    return row


async def authorize_user(
    db: AsyncSession, row: BrowserSession, user: User, *, min_role: str = "viewer",
) -> str:
    """会话访问权限：owner 隐式 operator；项目成员按项目角色复核。

    viewer 只允许观看；control / 输入等操作要求 operator（任务书 §5.3.8）。
    """
    if int(row.user_id) == int(user.id):
        return "operator"
    if row.project_id and settings.SANDBOX_ENABLED:
        from app.services.sandbox import acl as sandbox_acl
        from app.services.sandbox.common import SandboxError

        try:
            _project, role = await sandbox_acl.require_project_access(
                db, int(row.project_id), user, "viewer",
            )
        except SandboxError:
            raise BrowserSessionNotFound("浏览器会话不存在或无权限") from None
        if min_role == "operator" and role == "viewer":
            raise BrowserAccessDenied("viewer 只能观看浏览器，不能接管控制")
        return role
    raise BrowserSessionNotFound("浏览器会话不存在或无权限")


async def session_view(db: AsyncSession, row: BrowserSession) -> dict:
    """会话视图：数据库权威状态 + Browser Service 实时 Tab/URL（尽力刷新）。"""
    await _expire_if_needed(db, row)
    tabs: list[dict] = []
    try:
        remote = await browser_client.get_session(row.id)
        tabs = list(remote.get("tabs") or [])
        row.current_url = str(remote.get("url") or row.current_url or "")
        row.current_title = str(remote.get("title") or row.current_title or "")
        row.active_tab_id = str(remote.get("active_tab_id") or row.active_tab_id or "")
        row.last_active_at = _utcnow()
        await db.commit()
    except browser_client.BrowserServiceError as exc:
        # Browser Service 重启导致会话丢失（404）：如实标记 interrupted，不伪装 ready；
        # 其他错误（503 等）只返回缓存状态，不把暂时不可达当作会话丢失
        if exc.status_code == 404 and exc.code not in _COMPUTER_TRANSIENT_CODES and row.status in (
            "ready", "agent_running", "user_takeover",
        ):
            row.status = "interrupted"
            await db.commit()
    lease_expires = row.control_lease_expires_at.isoformat() if row.control_lease_expires_at else None
    return {
        "id": row.id,
        "mode": row.mode,
        "status": row.status,
        "run_id": row.run_id,
        "project_id": row.project_id,
        "workspace_id": row.workspace_id,
        "sandbox_id": row.sandbox_id,
        "sandbox_generation": row.sandbox_generation,
        "connection_status": row.connection_status or "unknown",
        "current_url": row.current_url or "",
        "current_title": row.current_title or "",
        "control_owner": row.control_owner or "none",
        "control_lease_version": int(row.control_lease_version or 0),
        "control_lease_expires_at": lease_expires,
        "active_tab_id": row.active_tab_id or "",
        "tabs": tabs,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "keep_open": bool(row.keep_open),
        "generation": int(row.generation or 1),
        "content_kind": "untrusted_web_content",
    }


async def list_user_sessions(
    db: AsyncSession, user_id: int, *, run_id: str = "",
    chat_session_id: Optional[int] = None,
) -> list[dict]:
    stmt = select(BrowserSession).where(
        BrowserSession.user_id == int(user_id), _active_filter(),
    )
    if run_id:
        stmt = stmt.where(BrowserSession.run_id == run_id)
    if chat_session_id:
        stmt = stmt.where(BrowserSession.chat_session_id == int(chat_session_id))
    rows = (await db.execute(
        stmt.order_by(BrowserSession.created_at.desc()).limit(20)
    )).scalars().all()
    # 过期会话在读取时会被确认为 expired；列表接口跳过它们，
    # 不能让单个过期会话把整页会话列表打成 500。
    views: list[dict] = []
    for row in rows:
        try:
            views.append(await session_view(db, row))
        except BrowserSessionExpired:
            continue
    return views


async def close_session(db: AsyncSession, row: BrowserSession, *, remote: bool = True) -> None:
    if row.status in ("closed",):
        return
    if remote:
        await browser_client.delete_session(row.id)
    row.status = "closed"
    row.control_owner = "none"
    row.control_lease_expires_at = None
    row.updated_at = _utcnow()
    await db.commit()


async def close_run_sessions(
    run_id: str, *, keep_open: bool = False, db: Optional[AsyncSession] = None,
) -> int:
    """Run 结束关闭临时会话（keep_open=True 的会话保留给用户继续查看）。"""
    async def _run(session: AsyncSession) -> int:
        rows = (await session.execute(
            select(BrowserSession).where(
                BrowserSession.run_id == run_id, _active_filter(),
            )
        )).scalars().all()
        closed = 0
        for row in rows:
            if keep_open or row.keep_open:
                continue
            try:
                await close_session(session, row)
                closed += 1
            except Exception:  # noqa: BLE001 关闭失败不阻断 Run 收尾
                logger.info("关闭 Run 浏览器会话失败 run=%s session=%s", run_id, row.id)
        return closed

    if db is not None:
        return await _run(db)
    async with AsyncSessionLocal() as session:
        return await _run(session)


async def release_agent_control(
    run_id: str, *, db: Optional[AsyncSession] = None,
) -> int:
    """Run 结束但保留会话时释放 Agent 控制权：页面继续可见，用户可直接接管。"""
    async def _run(session: AsyncSession) -> int:
        rows = (await session.execute(
            select(BrowserSession).where(
                BrowserSession.run_id == run_id, _active_filter(),
            )
        )).scalars().all()
        released = 0
        for row in rows:
            if (row.control_owner or "none") != "agent":
                continue
            try:
                version = await control_lease.release(
                    session, row.id, owner="agent",
                    lease_version=int(row.control_lease_version or 0),
                )
                await _sync_service_control(row.id, "none", version)
                released += 1
            except Exception:  # noqa: BLE001 租约已变化不阻断 Run 收尾
                await session.rollback()
                logger.info("释放 Run 浏览器控制权失败 run=%s session=%s", run_id, row.id)
        return released

    if db is not None:
        return await _run(db)
    async with AsyncSessionLocal() as session:
        return await _run(session)


async def ensure_remote_alive(db: AsyncSession, row: BrowserSession) -> None:
    """确认 Browser Service 会话仍存在；丢失时标记 interrupted（不伪造成功）。"""
    try:
        await browser_client.get_session(row.id)
        return
    except browser_client.BrowserServiceError as exc:
        if exc.status_code != 404:
            logger.info(
                "浏览器会话探测失败（非 404）session=%s code=%s: %s",
                row.id, exc.code, exc,
            )
            raise BrowserSessionInterrupted(
                f"浏览器服务暂不可用：{exc}"
            ) from exc
    row.status = "interrupted"
    row.control_owner = "none"
    row.control_lease_expires_at = None
    row.updated_at = _utcnow()
    await db.commit()
    raise BrowserSessionInterrupted(
        "浏览器会话已中断（Browser Service 重启或会话已回收）。"
        "页面状态无法确认；请重新调用 browser_open 打开网站后再继续。"
    )


async def recover_session(db: AsyncSession, row: BrowserSession) -> BrowserSession:
    """Browser Service 重启后的会话恢复：重建 Context 并导航到最近 URL。

    诚实语义：只恢复 URL / 新页面，Cookie、表单和登录态不保证保留。
    """
    last_url = str((row.checkpoint_json or {}).get("last_url") or row.current_url or "")
    if not last_url:
        raise BrowserSessionInterrupted("浏览器会话已中断，且没有可恢复的页面地址")
    # Generation 变化后旧 Sandbox 已删除：恢复必须重新绑定最新 Computer，
    # 否则会继续向旧 sandbox 请求并得到 sandbox_not_ready。
    if row.workspace_id:
        from app.services.sandbox.runtime import latest_sandbox

        latest = await latest_sandbox(db, int(row.workspace_id))
        if latest is not None and (
            int(row.sandbox_id or 0) != int(latest.id)
            or int(row.sandbox_generation or 0) != int(latest.generation)
        ):
            row.sandbox_id = int(latest.id)
            row.sandbox_generation = int(latest.generation)
            await db.commit()
    if row.mode == "agent":
        await BrowserUrlPolicy.from_settings().check_navigation(last_url)
    width = int((row.checkpoint_json or {}).get("viewport", {}).get("width")
                or settings.BROWSER_VIEWPORT_WIDTH)
    height = int((row.checkpoint_json or {}).get("viewport", {}).get("height")
                 or settings.BROWSER_VIEWPORT_HEIGHT)
    try:
        remaining_ttl = max(
            60, int((row.expires_at - _utcnow()).total_seconds())
        ) if row.expires_at else 0
        remote = await browser_client.create_session(
            row.id, mode=row.mode, url=last_url, width=width, height=height,
            persistent=bool(row.run_id),
            allowed_origins=list((row.checkpoint_json or {}).get("allowed_origins") or []),
            ttl_seconds=remaining_ttl,
        )
    except browser_client.BrowserServiceError as exc:
        # 并发恢复：多个工具调用同时发现会话丢失时，只有一个能创建成功，
        # 其余会收到“会话已存在”。此时按已恢复处理，避免整批调用失败。
        remote = None
        if exc.status_code == 409:
            try:
                info = await browser_client.get_session(row.id)
                remote = {
                    "url": info.get("url") or last_url,
                    "tab_id": info.get("active_tab_id") or "",
                }
            except browser_client.BrowserServiceError:
                remote = None
        if remote is None:
            raise BrowserSessionInterrupted(f"浏览器会话恢复失败：{exc}") from exc
    row.status = "ready"
    row.generation = int(row.generation or 1) + 1
    row.current_url = str(remote.get("url") or last_url)
    row.active_tab_id = str(remote.get("tab_id") or "")
    row.control_owner = "none"
    row.control_lease_version = int(row.control_lease_version or 0) + 1
    row.control_lease_expires_at = None
    row.updated_at = _utcnow()
    checkpoint = dict(row.checkpoint_json or {})
    checkpoint["recovered_at"] = _utcnow().isoformat()
    checkpoint["recovery_note"] = "只恢复页面地址；Cookie / 表单 / 登录态不保证保留"
    row.checkpoint_json = checkpoint
    await db.commit()
    await db.refresh(row)
    return row


# ── 控制权（用户侧，API 调用）─────────────────────────────────────────────

async def user_takeover(db: AsyncSession, row: BrowserSession, user: User) -> dict:
    await authorize_user(db, row, user, min_role="operator")
    await _expire_if_needed(db, row)
    try:
        version = await control_lease.takeover(db, row.id)
    except BrowserSessionClosed as exc:
        raise BrowserSessionError(str(exc)) from exc
    await _sync_service_control(row.id, "user", version)
    await db.refresh(row)
    view = await session_view(db, row)
    view["control_lease_version"] = version
    return view


async def user_release(db: AsyncSession, row: BrowserSession, user: User, *, lease_version: int) -> dict:
    """用户交还控制权（幂等）。

    交还是安全动作：前端缓存的租约版本可能落后于数据库（轮询/WS 竞态），
    不能因为版本过期就把用户永久留在“接管中”。只要用户仍是控制者，
    就按数据库当前版本释放；用户已不是控制者时视为已交还。
    """
    await authorize_user(db, row, user, min_role="operator")
    row = await db.get(BrowserSession, row.id) or row
    if (row.control_owner or "none") != "user":
        return await session_view(db, row)
    current = int(row.control_lease_version or 0)
    try:
        version = await control_lease.release(
            db, row.id, owner="user", lease_version=current,
        )
    except BrowserStaleLease as exc:
        raise BrowserSessionError(f"控制租约已失效：{exc}") from exc
    except BrowserLeaseConflict as exc:
        raise BrowserSessionError(str(exc)) from exc
    await _sync_service_control(row.id, "none", version)
    await db.refresh(row)
    view = await session_view(db, row)
    view["control_lease_version"] = version
    return view


async def _sync_service_control(session_id: str, owner: str, version: int) -> None:
    """把数据库控制权变更同步到 Browser Service。

    失败只记日志：浏览器服务重启/网络抖动不能阻塞用户交还；
    后续 Agent 动作遇到控制冲突时会按数据库权威状态再自愈一次。
    """
    try:
        await browser_client.set_control(
            session_id, control_owner=owner, control_lease_version=int(version or 0),
        )
    except Exception as exc:  # noqa: BLE001 同步失败不阻断控制权变更
        logger.info("同步浏览器控制权失败 session=%s owner=%s: %s", session_id, owner, exc)


async def check_user_input_allowed(
    db: AsyncSession, row: BrowserSession, user: User, *, lease_version: int,
) -> None:
    """WebSocket 用户输入：必须由当前用户持有 operator 控制租约。"""
    await authorize_user(db, row, user, min_role="operator")
    if (row.control_owner or "none") != "user":
        raise BrowserAccessDenied("当前不是用户控制状态，请先接管浏览器")
    if int(row.control_lease_version or 0) != int(lease_version):
        raise BrowserAccessDenied("控制租约版本已过期，请刷新后重试")


# ── Agent 工具入口 ──────────────────────────────────────────────────────────

async def _load_run_session(db: AsyncSession, ctx: Any) -> Optional[BrowserSession]:
    row = await control_lease.active_session_for_run(db, ctx.run_id)
    if row is None:
        return None
    try:
        await _expire_if_needed(db, row)
    except BrowserSessionExpired:
        return None
    return row


async def _require_run_session(db: AsyncSession, ctx: Any) -> BrowserSession:
    row = await _load_run_session(db, ctx)
    if row is None:
        raise BrowserSessionNotFound(
            "当前任务还没有浏览器会话，请先调用 browser_open 打开网站"
        )
    return row


def _takeover_wait_seconds(ctx: Any) -> float:
    """用户接管时 Agent 等待交还的时长（受 Run 剩余时间约束）。"""
    wait = float(getattr(settings, "BROWSER_USER_TAKEOVER_WAIT_SECONDS", 0) or 0)
    if wait <= 0 or ctx is None:
        return max(0.0, wait)
    deadline = getattr(ctx, "budget_deadline_at", None)
    if deadline is not None:
        try:
            remaining = (deadline - _utcnow()).total_seconds() - 15.0
        except (TypeError, ValueError):
            return wait
        wait = min(wait, max(0.0, remaining))
    return max(0.0, wait)


async def _ensure_agent_lease(
    db: AsyncSession, row: BrowserSession, ctx: Any = None,
) -> int:
    """获取 Agent 控制租约；用户接管时有界等待交还，而不是立刻失败。

    用户短暂查看/登录页面后点“交还”，在途的浏览器工具应接着执行；
    立刻失败会让模型反复重试并耗尽浏览器工具预算，任务看起来“无响应”。
    """
    wait_seconds = _takeover_wait_seconds(ctx)
    deadline = time.monotonic() + wait_seconds
    session_id = row.id
    while True:
        try:
            return await control_lease.acquire(db, session_id, owner="agent")
        except BrowserLeaseConflict as exc:
            if exc.owner != "user":
                raise BrowserSessionError(str(exc)) from exc
            if time.monotonic() >= deadline:
                raise BrowserConfirmationRequired(
                    "用户正在接管浏览器，Agent 操作已暂停。请停止本轮浏览器操作并说明当前进度；"
                    "用户交还后可继续"
                ) from exc
            await db.rollback()
            # 先释放数据库连接再等待，避免多个 Run 同时等待时占满连接池；
            # 回滚后 row 已过期，下一轮 acquire 会重新读取最新租约状态。
            await asyncio.sleep(min(2.0, max(0.5, wait_seconds / 30.0)))
        except BrowserStaleLease as exc:
            raise BrowserSessionError(str(exc)) from exc
        except BrowserSessionClosed as exc:
            raise BrowserSessionError(str(exc)) from exc


async def _run_action(
    row: BrowserSession, call: Any, payload: dict,
) -> dict:
    """执行 Agent 动作；控制权冲突时按数据库权威状态同步后重试一次。"""
    result: Optional[dict] = None
    conflict = False
    try:
        result = await call(row.id, payload)
        conflict = str(result.get("error_type") or "") == "control_lease_invalid"
    except browser_client.BrowserServiceError as exc:
        if exc.code != "browser_control_conflict":
            raise
        conflict = True
    if not conflict and result is not None:
        return result
    # Browser Service 进程内控制状态与数据库租约可能因历史异常而不同步：
    # 数据库是权威记录，先同步再重试，避免 Agent 被永久拒绝。
    await _sync_service_control(
        row.id, row.control_owner or "none", int(row.control_lease_version or 0),
    )
    return await call(row.id, payload)


def _compact_element(item: Any) -> dict:
    """单元素最小字段：省略默认值，减少模型上下文与事件体积。"""
    entry: dict[str, Any] = {
        "element_id": item.element_id,
        "role": item.role,
        "name": item.name,
    }
    if item.placeholder:
        entry["placeholder"] = item.placeholder
    if item.input_type:
        entry["input_type"] = item.input_type
    if not item.enabled:
        entry["enabled"] = False
    if item.checked is not None:
        entry["checked"] = item.checked
    if item.filled:
        entry["filled"] = True
    if item.options:
        entry["options"] = list(item.options)
    if item.frame and item.frame != "main":
        entry["frame"] = item.frame
    if item.rect:
        entry["rect"] = dict(item.rect)
    return entry


def _compact_snapshot(data: dict) -> dict:
    """工具输出限制：只保留必要字段，避免上下文膨胀。"""
    try:
        snapshot = BrowserSnapshot.model_validate(data)
    except Exception:  # noqa: BLE001 非规范响应不直接回传
        return {"error": "浏览器返回的 Snapshot 结构非法", "raw_type": type(data).__name__}
    return {
        "session_id": snapshot.session_id,
        "tab_id": snapshot.tab_id,
        "snapshot_id": snapshot.snapshot_id,
        "url": snapshot.url,
        "title": snapshot.title,
        "element_count": snapshot.element_count,
        "truncated": snapshot.truncated,
        "elements": [_compact_element(item) for item in snapshot.elements],
        "text_excerpt": snapshot.text_excerpt,
        "content_kind": snapshot.content_kind,
        "viewport": snapshot.viewport,
        "layout": snapshot.layout,
        "notice": UNTRUSTED_NOTICE,
    }


def _result_payload(result: dict) -> dict:
    allowed = {
        "action_id", "tab_id", "action", "status", "error_type", "message",
        "duration_ms", "url_before", "url_after", "title_after", "navigated",
        "snapshot_valid", "needs_snapshot", "element_state", "risk",
    }
    return {key: value for key, value in (result or {}).items() if key in allowed}


async def _close_other_conversation_sessions(
    db: AsyncSession, *, user_id: int, chat_session_id: Optional[int], run_id: str,
) -> None:
    """同一会话开启新浏览器任务时，关闭上一轮遗留的浏览器会话。

    避免面板继续显示上一任务页面、旧会话长期占用用户配额与 Chromium 资源。
    """
    if not chat_session_id:
        return
    rows = (await db.execute(
        select(BrowserSession).where(
            BrowserSession.user_id == int(user_id),
            BrowserSession.chat_session_id == int(chat_session_id),
            or_(BrowserSession.run_id.is_(None), BrowserSession.run_id != run_id),
            _active_filter(),
        )
    )).scalars().all()
    for row in rows:
        try:
            await close_session(db, row)
        except Exception:  # noqa: BLE001 清理旧会话失败不阻断新任务
            logger.info("关闭会话旧浏览器会话失败 session=%s", row.id)


async def _preview_target(
    db: AsyncSession, ctx: Any, raw_url: str,
) -> Optional[dict]:
    """把用户侧预览地址转换成 Agent 浏览器可访问的内部地址。

    安全边界（任务书 §3.1）：
    - Grant 必须有效（未撤销/未过期）且 Sandbox/Service 仍在运行；
    - Grant 所属 Workspace 必须属于当前 Run 的项目，并再次复核用户项目 ACL；
    - Agent 浏览器会话以 preview 模式创建，Browser Service 只允许
      ``*.preview.internal``，不能借此访问任意内网地址。
    返回 ``{"url", "workspace_id", "mode"}``；不是预览地址返回 None。
    """
    token = preview_token(raw_url)
    if not token:
        return None
    from app.services.sandbox import acl as sandbox_acl
    from app.services.sandbox import preview as preview_service

    try:
        grant, _sandbox, _service = await preview_service.resolve_grant(db, token)
    except preview_service.PreviewDenied as exc:
        raise BrowserSessionError(
            f"项目预览地址不可用（{exc.reason}），请重新调用 get_preview_url 获取新的预览地址"
        ) from exc
    workspace = await db.get(Workspace, grant.workspace_id)
    project_id = getattr(ctx, "project_id", None)
    if (
        workspace is None or workspace.deleted_at is not None
        or not project_id or int(workspace.project_id or 0) != int(project_id)
    ):
        raise BrowserSessionError("项目预览地址不属于当前项目，已拒绝访问")
    user = await db.get(User, int(ctx.scope.user_id))
    if user is None:
        raise BrowserSessionError("项目预览地址的访问用户已失效")
    try:
        await sandbox_acl.require_project_access(db, int(project_id), user, "viewer")
    except Exception as exc:  # noqa: BLE001 成员被移除后不再允许预览
        raise BrowserSessionError("当前用户已无该项目访问权限") from exc
    parts = urlsplit(raw_url)
    path = parts.path or "/"
    prefix = f"/p/{token}"
    if path == prefix or path.startswith(prefix + "/"):
        path = path[len(prefix):] or "/"
    query = f"?{parts.query}" if parts.query else ""
    if settings.COMPUTER_RUNTIME_ENABLED:
        # 统一 Computer：浏览器就在项目 Sandbox 内，直接访问同容器服务端口，
        # 不再经 Preview Proxy 绕出容器。Origin 由 Grant 解析出的服务端口精确授权。
        service_port = int(getattr(_service, "port", 0) or 0)
        if service_port:
            origin = f"http://127.0.0.1:{service_port}"
            return {
                "url": f"{origin}{path}{query}",
                "workspace_id": workspace.id,
                "mode": "local",
                "allowed_origins": [origin],
            }
    internal = (settings.PREVIEW_INTERNAL_BASE_DOMAIN or "preview.internal").lower()
    port = int(settings.PREVIEW_PROXY_PORT)
    return {
        "url": f"http://{token}.{internal}:{port}{path}{query}",
        "workspace_id": workspace.id,
        "mode": "preview",
    }



async def tool_open(ctx: Any, params: dict) -> dict:
    """browser_open：创建 / 复用当前 Run 的会话并打开网站。

    项目预览地址（``get_preview_url`` 返回的公开子域或 /p/{token}/ 兜底地址）
    会转换为 preview 模式的内部地址：只允许 ``*.preview.internal``，并重新核验
    Grant 有效期与项目 ACL；普通公网 URL 仍走 Agent 模式与现有 URL 策略。
    """
    url = str(params.get("url") or "").strip()
    if not url:
        raise BrowserSessionError("browser_open 需要 url 参数")
    ttl = int(params.get("ttl_seconds") or 0)
    async with AsyncSessionLocal() as db:
        target = await _preview_target(db, ctx, url)
        mode = str((target or {}).get("mode") or "agent")
        target_url = str((target or {}).get("url") or url)
        if target is None:
            policy = BrowserUrlPolicy.from_settings()
            await policy.check_navigation(target_url)
        row = await _load_run_session(db, ctx)
        if row is not None and row.mode != mode:
            # 同一 Run 只保留一个浏览器会话；公网 / 项目预览切换时重建，
            # 不复用另一模式的 Context（否则 URL 策略与页面状态会串）。
            await close_session(db, row)
            row = None
        if row is None:
            await _close_other_conversation_sessions(
                db, user_id=int(ctx.scope.user_id),
                chat_session_id=ctx.session_id, run_id=ctx.run_id,
            )
            row = await create_session(
                db,
                user_id=int(ctx.scope.user_id),
                agent_id=int(ctx.agent_id),
                run_id=ctx.run_id,
                thread_id=ctx.thread_id,
                chat_session_id=ctx.session_id,
                project_id=ctx.project_id,
                workspace_id=(target or {}).get("workspace_id"),
                mode=mode,
                url=target_url,
                viewport={
                    "width": int(params.get("viewport_width") or 0),
                    "height": int(params.get("viewport_height") or 0),
                },
                ttl_seconds=ttl,
                keep_open=bool(params.get("keep_open")),
                url_checked=True,
                allowed_origins=(target or {}).get("allowed_origins") or [],
            )
        else:
            recovered = False
            try:
                await ensure_remote_alive(db, row)
            except BrowserSessionInterrupted:
                # Browser Service 重启 / 会话被回收：重建 Context 并导航到最近 URL，
                # 只恢复页面地址，不宣称 Cookie / 表单 / 登录态已恢复
                row = await recover_session(db, row)
                recovered = True
            version = await _ensure_agent_lease(db, row, ctx)
            # 复用会话时 viewport 参数必须真实生效：桌面/移动视口切换是响应式
            # 验收的必要动作，只导航不改视口会让模型误以为已切换（L1-02 实录）。
            want_w = int(params.get("viewport_width") or 0)
            want_h = int(params.get("viewport_height") or 0)
            if want_w or want_h:
                checkpoint = dict(row.checkpoint_json or {})
                current = checkpoint.get("viewport") or {}
                target_w = max(320, min(
                    3840, want_w or int(current.get("width") or settings.BROWSER_VIEWPORT_WIDTH),
                ))
                target_h = max(240, min(
                    2160, want_h or int(current.get("height") or settings.BROWSER_VIEWPORT_HEIGHT),
                ))
                if (
                    target_w != int(current.get("width") or 0)
                    or target_h != int(current.get("height") or 0)
                ):
                    await browser_client.resize_session(
                        row.id, width=target_w, height=target_h,
                    )
                    checkpoint["viewport"] = {"width": target_w, "height": target_h}
                    row.checkpoint_json = checkpoint
                    await db.commit()
            result = await _run_action(row, browser_client.action, {
                "action_id": f"open-{uuid.uuid4().hex[:16]}",
                "action": "navigate",
                "tab_id": str(params.get("tab_id") or row.active_tab_id or ""),
                "value": target_url,
                "timeout_ms": int(settings.BROWSER_NAVIGATION_TIMEOUT_SECONDS * 1000),
                "expected_lease_version": version,
            })
            if result.get("status") != "succeeded":
                if str(result.get("error_type") or "") == "control_lease_invalid":
                    raise BrowserConfirmationRequired(
                        "用户正在接管浏览器，Agent 操作已暂停"
                    )
                raise BrowserSessionError(str(result.get("message") or "页面打开失败"))
            row.current_url = str(result.get("url_after") or target_url)
            row.current_title = str(result.get("title_after") or "")
            row.last_active_at = _utcnow()
            checkpoint = dict(row.checkpoint_json or {})
            checkpoint["last_url"] = row.current_url
            if recovered:
                checkpoint["recovered"] = True
            row.checkpoint_json = checkpoint
            await db.commit()
        snapshot = await browser_client.snapshot(row.id, tab_id=row.active_tab_id or "")
        checkpoint = dict(row.checkpoint_json or {})
        checkpoint["last_url"] = snapshot.get("url") or row.current_url
        checkpoint["active_tab_id"] = snapshot.get("tab_id") or row.active_tab_id
        row.checkpoint_json = checkpoint
        row.current_url = str(snapshot.get("url") or row.current_url or "")
        row.current_title = str(snapshot.get("title") or row.current_title or "")
        row.active_tab_id = str(snapshot.get("tab_id") or row.active_tab_id or "")
        await db.commit()
        payload = _compact_snapshot(snapshot)
        payload.update({
            "session_id": row.id,
            "status": row.status,
            "mode": row.mode,
            "control_owner": row.control_owner or "none",
            "note": (
                "页面 Snapshot 已包含在本结果中（snapshot_id / elements / text_excerpt），"
                "可直接用于下一步动作，不需要紧接着再调用 browser_snapshot。"
            ),
        })
    return payload


async def tool_search(ctx: Any, params: dict) -> dict:
    """browser_search：在内置浏览器中搜索并打开一个真实来源。

    检索词由服务端搜索索引解析成结构化结果（query 相关），再让浏览器打开前 1~2 条
    来源；模型拿到的 search_results 是可点击的真实 URL，不再依赖搜索引擎页面的易变 DOM。
    """
    query = " ".join(str(params.get("query") or "").split()).strip()
    if not query:
        raise BrowserSessionError("browser_search 需要 query 参数")
    if len(query) > 300:
        query = query[:300]
    template = (
        str(getattr(settings, "BROWSER_SEARCH_URL_TEMPLATE", "") or "").strip()
        or "https://www.bing.com/search?q={query}"
    )
    if "{query}" not in template:
        raise BrowserSessionError("浏览器搜索模板配置非法：缺少 {query}")
    search_url = template.replace("{query}", quote_plus(query))

    search_count = 0
    async with AsyncSessionLocal() as db:
        row = await _load_run_session(db, ctx)
        if row is not None:
            search_count = int((row.checkpoint_json or {}).get("search_count") or 0)
    max_searches = max(0, int(getattr(settings, "BROWSER_SEARCH_MAX_PER_RUN", 0) or 0))
    if max_searches > 0 and search_count >= max_searches:
        raise BrowserSessionError(
            f"本轮已执行 {search_count} 次浏览器搜索（上限 {max_searches} 次）。"
            "请停止继续搜索，基于已打开的页面与 search_results 整理回答；"
            "信息不足时如实说明缺口，不要重复 browser_search。"
        )

    results: list[dict] = []
    engine = ""
    try:
        # 复用平台搜索索引生成 query 相关的来源 URL；只取 URL/标题，不预抓正文。
        from app.services.tools.web_tools import execute_web_search

        search = await execute_web_search({
            "query": query, "max_results": 8, "engine": "auto", "_enhance": False,
        })
        metadata = getattr(search, "metadata", None) or {}
        engine = str(metadata.get("engine") or "")
        for item in (metadata.get("sources") or []):
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            results.append({
                "title": str(item.get("title") or "")[:200],
                "url": url[:2048],
                "snippet": str(item.get("desc") or item.get("snippet") or "")[:300],
                "published": str(item.get("published") or "")[:32],
            })
            if len(results) >= 8:
                break
    except Exception as exc:  # noqa: BLE001 搜索索引不可用时仍回退到浏览器搜索页
        logger.info("browser_search 检索失败 query=%s: %s", query, exc)

    payload: Optional[dict] = None
    opened: Optional[dict] = None
    for item in results[:2]:
        try:
            payload = await tool_open(ctx, {**params, "url": item["url"]})
            opened = item
            break
        except BrowserConfirmationRequired:
            # 用户接管期间不再尝试其它候选来源：交还后一次工具调用即可继续
            raise
        except Exception as exc:  # noqa: BLE001 单条来源不可访问时尝试下一条
            logger.info("browser_search 打开来源失败 url=%s: %s", item.get("url"), exc)
    if payload is None:
        payload = await tool_open(ctx, {**params, "url": search_url})
        if not results:
            # 搜索索引不可用时：从浏览器搜索页尽力提取一次结果
            try:
                extracted = await browser_client.search_results(
                    str(payload.get("session_id") or ""),
                    tab_id=str(payload.get("tab_id") or ""),
                )
                results = [
                    item for item in (extracted.get("results") or [])
                    if isinstance(item, dict) and str(item.get("url") or "").startswith(("http://", "https://"))
                ][:8]
                if extracted.get("url"):
                    payload["url"] = extracted["url"]
                if extracted.get("title"):
                    payload["title"] = extracted["title"]
            except Exception as exc:  # noqa: BLE001
                logger.info("浏览器搜索结果提取失败 session=%s: %s", payload.get("session_id"), exc)
    payload["search_query"] = query
    payload["search_url"] = search_url
    payload["search_engine"] = engine
    payload["search_results"] = results
    payload["search_result_count"] = len(results)
    payload["search_count"] = search_count + 1
    payload["opened_result"] = opened
    payload["search_note"] = (
        f"已在内置浏览器中检索并打开 {len(results)} 条候选中的一条；"
        "请基于页面正文作答；需要更多来源时直接 browser_open(search_results[i].url)，"
        "信息足够就停止搜索，不要为搜索而搜索。"
        if results else
        "搜索页已打开，但未提取到结构化结果；请 browser_snapshot 查看页面，"
        "或换更具体的关键词后重试。"
    )
    # 记录本轮搜索次数（跨 Resume 保留），供后续 browser_search 的循环保护判断。
    async with AsyncSessionLocal() as db:
        session_row = await db.get(BrowserSession, str(payload.get("session_id") or ""))
        if session_row is not None:
            checkpoint = dict(session_row.checkpoint_json or {})
            checkpoint["search_count"] = int(checkpoint.get("search_count") or 0) + 1
            session_row.checkpoint_json = checkpoint
            await db.commit()
    return payload


async def tool_snapshot(ctx: Any, params: dict) -> dict:
    async with AsyncSessionLocal() as db:
        row = await _require_run_session(db, ctx)
        await ensure_remote_alive(db, row)
        tab_id = str(params.get("tab_id") or row.active_tab_id or "")
        snapshot = await browser_client.snapshot(row.id, tab_id=tab_id)
        row.active_tab_id = str(snapshot.get("tab_id") or row.active_tab_id or "")
        row.current_url = str(snapshot.get("url") or row.current_url or "")
        row.current_title = str(snapshot.get("title") or row.current_title or "")
        row.last_active_at = _utcnow()
        checkpoint = dict(row.checkpoint_json or {})
        checkpoint.update({
            "last_url": row.current_url, "active_tab_id": row.active_tab_id,
        })
        row.checkpoint_json = checkpoint
        await db.commit()
    return _compact_snapshot(snapshot)


async def tool_console(ctx: Any, params: dict) -> dict:
    """读取浏览器控制台与未捕获异常：诊断“动作成功但页面无变化”。"""
    async with AsyncSessionLocal() as db:
        row = await _require_run_session(db, ctx)
        await ensure_remote_alive(db, row)
        data = await browser_client.console_entries(
            row.id,
            tab_id=str(params.get("tab_id") or row.active_tab_id or ""),
            limit=int(params.get("limit") or 100),
        )
        row.last_active_at = _utcnow()
        await db.commit()
    return data


async def tool_action(ctx: Any, params: dict) -> dict:
    """受控动作统一入口（click / fill / press / select / scroll / wait / navigate）。"""
    action = str(params.get("action") or "").strip().lower()
    if action not in ("click", "fill", "press", "select", "scroll", "wait", "navigate"):
        raise BrowserSessionError(f"不支持的浏览器动作：{action}")
    async with AsyncSessionLocal() as db:
        row = await _require_run_session(db, ctx)
        await ensure_remote_alive(db, row)
        version = await _ensure_agent_lease(db, row, ctx)
        value = str(params.get("value") or "")
        if action == "navigate" and value:
            target = await _preview_target(db, ctx, value)
            if row.mode == "preview":
                if target is None:
                    raise BrowserSessionError(
                        "当前是项目预览会话，只能访问本项目的预览地址；"
                        "如需访问公网请调用 browser_open"
                    )
                value = target["url"]
            elif target is not None:
                # local 会话已在创建时锁定了授权 Origin。若预览地址解析到的
                # local Origin 正是已授权服务，允许原地导航（服务重启后刷新页面
                # 的常见路径）；跨服务/跨模式仍要求走 browser_open 重建会话。
                allowed = {
                    str(item).rstrip("/")
                    for item in ((row.checkpoint_json or {}).get("allowed_origins") or [])
                }
                target_url = str(target.get("url") or "")
                parts = urlsplit(target_url)
                try:
                    port = parts.port or (443 if parts.scheme == "https" else 80)
                except ValueError:
                    port = 0
                origin = f"{parts.scheme}://{parts.hostname}:{port}"
                if not (
                    row.mode == "local" and target.get("mode") == "local"
                    and origin in allowed
                ):
                    raise BrowserSessionError(
                        "检测到项目预览地址，请改用 browser_open 打开（会切换到 local 会话）"
                    )
                value = target_url
        request = BrowserActionRequest(
            action_id=str(params.get("action_id") or f"a-{uuid.uuid4().hex[:16]}"),
            action=action,
            tab_id=str(params.get("tab_id") or row.active_tab_id or ""),
            snapshot_id=str(params.get("snapshot_id") or ""),
            element_id=str(params.get("element_id") or ""),
            value=value,
            key=str(params.get("key") or ""),
            option=str(params.get("option") or ""),
            direction=str(params.get("direction") or ""),
            amount=int(params.get("amount") or 0),
            timeout_ms=int(params.get("timeout_ms") or 0),
            full_page=False,
            allow_dangerous=False,
            expected_lease_version=version,
        )
        result = await _run_action(row, browser_client.action, request.model_dump(),
        )
        payload = _result_payload(result)
        if payload.get("status") == "blocked" and payload.get("error_type") == "confirmation_required":
            checkpoint = dict(row.checkpoint_json or {})
            checkpoint["pending_action"] = {
                "payload": request.model_dump(),
                "risk": payload.get("risk") or {},
                "created_at": _utcnow().isoformat(),
            }
            row.checkpoint_json = checkpoint
            row.status = "waiting_approval"
            await db.commit()
        elif payload.get("status") in ("succeeded", "failed", "unknown"):
            row.current_url = str(payload.get("url_after") or row.current_url or "")
            row.current_title = str(payload.get("title_after") or row.current_title or "")
            row.last_active_at = _utcnow()
            checkpoint = dict(row.checkpoint_json or {})
            checkpoint["last_url"] = row.current_url
            row.checkpoint_json = checkpoint
            await db.commit()
        return payload


async def tool_tabs(ctx: Any, params: dict) -> dict:
    async with AsyncSessionLocal() as db:
        row = await _require_run_session(db, ctx)
        await ensure_remote_alive(db, row)
        data = await browser_client.tabs(row.id)
        row.active_tab_id = str(data.get("active_tab_id") or row.active_tab_id or "")
        await db.commit()
        return {
            "session_id": row.id,
            "active_tab_id": row.active_tab_id,
            "tabs": data.get("tabs") or [],
        }


async def tool_tab_action(ctx: Any, params: dict) -> dict:
    action = str(params.get("action") or "").strip().lower()
    if action not in ("new", "switch", "close"):
        raise BrowserSessionError("Tab 操作只能是 new / switch / close")
    async with AsyncSessionLocal() as db:
        row = await _require_run_session(db, ctx)
        await ensure_remote_alive(db, row)
        version = await _ensure_agent_lease(db, row, ctx)
        url = str(params.get("url") or "")
        if action == "new" and url:
            target = await _preview_target(db, ctx, url)
            if row.mode == "preview":
                if target is None:
                    raise BrowserSessionError(
                        "当前是项目预览会话，只能打开本项目的预览地址"
                    )
                url = target["url"]
            elif target is not None:
                raise BrowserSessionError(
                    "检测到项目预览地址，请改用 browser_open 打开（会切换到 preview 会话）"
                )
        data = await _run_action(row, browser_client.tab_action, {
            "action": action,
            "tab_id": str(params.get("tab_id") or ""),
            "url": url,
            "expected_lease_version": version,
        })
        row.active_tab_id = str(data.get("active_tab_id") or row.active_tab_id or "")
        await db.commit()
        return {
            "session_id": row.id,
            "active_tab_id": row.active_tab_id,
            "tabs": data.get("tabs") or [],
            "status": "succeeded",
            "needs_snapshot": True,
        }


async def tool_screenshot(ctx: Any, params: dict) -> dict:
    async with AsyncSessionLocal() as db:
        row = await _require_run_session(db, ctx)
        await ensure_remote_alive(db, row)
        data = await browser_client.screenshot(
            row.id,
            tab_id=str(params.get("tab_id") or row.active_tab_id or ""),
            full_page=bool(params.get("full_page")),
        )
        saved = save_screenshot(int(ctx.scope.user_id), ctx.run_id, data)
        row.last_active_at = _utcnow()
        await db.commit()
        return {
            "session_id": row.id,
            "path": saved["path"],
            "name": saved["name"],
            "size": saved["size"],
            "sha256": saved["sha256"],
            "mime": saved["mime"],
            "note": "截图已保存为交付物；图片内容不会直接放入模型上下文",
        }


async def tool_wait(ctx: Any, params: dict) -> dict:
    async with AsyncSessionLocal() as db:
        row = await _require_run_session(db, ctx)
        await ensure_remote_alive(db, row)
        request = {
            "action_id": str(params.get("action_id") or f"w-{uuid.uuid4().hex[:16]}"),
            "action": "wait",
            "tab_id": str(params.get("tab_id") or row.active_tab_id or ""),
            "snapshot_id": str(params.get("snapshot_id") or ""),
            "element_id": str(params.get("element_id") or ""),
            "value": str(params.get("text") or ""),
            "amount": int(params.get("timeout_seconds") or 0),
            "timeout_ms": int(params.get("timeout_ms") or 0),
            "expected_lease_version": 0,
        }
        result = await browser_client.action(row.id, request)
        return _result_payload(result)


async def tool_batch(ctx: Any, params: dict) -> dict:
    """批量安全操作：最多 5 个，逐项检查，遇到失败立即停止。"""
    actions = params.get("actions") or []
    if not isinstance(actions, list) or not actions:
        raise BrowserSessionError("browser_batch 需要非空 actions 数组")
    if len(actions) > _MAX_BATCH_ACTIONS:
        raise BrowserSessionError(f"browser_batch 最多 {_MAX_BATCH_ACTIONS} 个动作")
    for index, item in enumerate(actions):
        action = str((item or {}).get("action") or "").strip().lower()
        if not action:
            raise BrowserSessionError(f"第 {index + 1} 个批量动作缺少 action")
        if action in _BATCH_BLOCKED_ACTIONS:
            raise BrowserSessionError(
                f"批量操作不允许包含 {action}（高风险或跨页面动作），请单独调用"
            )
        text = " ".join(str((item or {}).get(key) or "") for key in ("value", "option"))
        if text and is_dangerous_action_text(text):
            raise BrowserSessionError(
                f"第 {index + 1} 个批量动作包含高风险语义，请改用 browser_confirm_action"
            )
    results: list[dict] = []
    stopped = False
    for index, item in enumerate(actions):
        try:
            payload = {**(item or {}), "action_id":
                       str((item or {}).get("action_id") or f"b{index}-{uuid.uuid4().hex[:12]}")}
            result = await tool_action(ctx, payload)
            results.append(result)
            if result.get("status") != "succeeded":
                stopped = True
                break
            if result.get("risk", {}).get("dangerous"):
                stopped = True
                break
        except BrowserSessionError as exc:
            results.append({"status": "failed", "message": str(exc), "action": (item or {}).get("action")})
            stopped = True
            break
    return {
        "status": "stopped" if stopped else "succeeded",
        "executed": len(results),
        "stopped": stopped,
        "results": results,
        "needs_snapshot": True,
    }


async def tool_upload(ctx: Any, params: dict) -> dict:
    """上传授权工作区文件（HITL 审批后执行）。"""
    element_id = str(params.get("element_id") or "")
    if not element_id:
        raise BrowserSessionError("browser_upload 需要 element_id")
    relative = str(params.get("path") or "").strip()
    if not relative:
        raise BrowserSessionError("browser_upload 需要 path（会话工作区相对路径）")
    async with AsyncSessionLocal() as db:
        row = await _require_run_session(db, ctx)
        upload_payload: dict[str, Any]
        if settings.COMPUTER_RUNTIME_ENABLED and row.project_id:
            # 浏览器与文件在同一 Computer：只传 Workspace 内相对路径，
            # 由容器内浏览器服务直接选择文件，避免 Backend Base64 搬运。
            from .artifacts import resolve_upload_path

            _kind, normalized = resolve_upload_path(
                user_id=int(ctx.scope.user_id), agent_id=ctx.agent_id,
                chat_session_id=ctx.session_id, project_id=ctx.project_id,
                relative_path=relative,
            )
            filename = normalized.rsplit("/", 1)[-1]
            upload_payload = {
                "filename": filename,
                "workspace_path": f"/workspace/{normalized}",
            }
        else:
            data, filename = await read_upload_bytes(
                user_id=int(ctx.scope.user_id), agent_id=ctx.agent_id,
                chat_session_id=ctx.session_id, project_id=ctx.project_id,
                relative_path=relative,
            )
            import base64 as _b64

            upload_payload = {
                "filename": filename,
                "content_base64": _b64.b64encode(data).decode("ascii"),
            }
        await ensure_remote_alive(db, row)
        version = await _ensure_agent_lease(db, row, ctx)
        result = await _run_action(row, browser_client.upload, {
            "action_id": str(params.get("action_id") or f"up-{uuid.uuid4().hex[:12]}"),
            "tab_id": str(params.get("tab_id") or row.active_tab_id or ""),
            "snapshot_id": str(params.get("snapshot_id") or ""),
            "element_id": element_id,
            **upload_payload,
            "expected_lease_version": version,
        })
        row.last_active_at = _utcnow()
        await db.commit()
        payload = _result_payload(result)
        state = result.get("element_state") or {}
        payload["uploaded"] = {
            "filename": filename,
            "size": int(state.get("size") or 0),
        }
        return payload


async def tool_download(ctx: Any, params: dict) -> dict:
    """获取真实下载记录并写入平台交付物（不自动执行文件）。"""
    async with AsyncSessionLocal() as db:
        row = await _require_run_session(db, ctx)
        await ensure_remote_alive(db, row)
        data = await browser_client.downloads(row.id)
        records = list(data.get("downloads") or [])
        saved: list[dict] = []
        for record in records[-5:]:
            download_id = str(record.get("download_id") or "")
            if not download_id:
                continue
            existing = (await db.execute(
                select(BrowserDownload).where(
                    BrowserDownload.session_id == row.id,
                    BrowserDownload.sha256 == str(record.get("sha256") or ""),
                    BrowserDownload.filename == safe_filename(str(record.get("filename") or "")),
                ).limit(1)
            )).scalar_one_or_none()
            if existing is not None:
                saved.append({
                    "id": existing.id, "filename": existing.filename,
                    "size": existing.size, "mime": existing.mime,
                    "sha256": existing.sha256, "path": existing.storage_path,
                    "download_url": f"/api/v2/browser/sessions/{row.id}/downloads/{existing.id}",
                })
                continue
            # Computer 模式：下载文件已由容器内浏览器直接写入 /workspace，
            # 这里只登记交付物路径，不再把字节搬回 Backend（任务书 §7.2）。
            workspace_path = str(record.get("workspace_path") or "")
            if (
                workspace_path and row.project_id and settings.COMPUTER_RUNTIME_ENABLED
                and record.get("sha256") and int(record.get("size") or 0) > 0
                and not record.get("error")
            ):
                name = safe_filename(str(record.get("filename") or "download.bin"))
                download_row = BrowserDownload(
                    session_id=row.id,
                    user_id=int(ctx.scope.user_id),
                    run_id=ctx.run_id,
                    filename=name,
                    mime=str(record.get("mime") or "application/octet-stream"),
                    size=int(record.get("size") or 0),
                    sha256=str(record.get("sha256") or ""),
                    storage_path=workspace_path,
                )
                db.add(download_row)
                await db.commit()
                await db.refresh(download_row)
                saved.append({
                    "id": download_row.id, "filename": name,
                    "size": download_row.size, "mime": download_row.mime,
                    "sha256": download_row.sha256, "path": workspace_path,
                    "download_url": (
                        f"/api/v2/browser/sessions/{row.id}/downloads/{download_row.id}"
                    ),
                })
                continue
            content, meta = await browser_client.download_bytes(row.id, download_id)
            try:
                saved.append(await save_download(
                    db,
                    session_id=row.id,
                    user_id=int(ctx.scope.user_id),
                    run_id=ctx.run_id,
                    agent_id=ctx.agent_id,
                    chat_session_id=ctx.session_id,
                    project_id=ctx.project_id,
                    filename=str(record.get("filename") or meta.get("filename") or "download.bin"),
                    mime=str(record.get("mime") or meta.get("mime") or ""),
                    data=content,
                ))
            except BrowserArtifactError as exc:
                saved.append({"filename": record.get("filename"), "error": str(exc)})
        return {
            "session_id": row.id,
            "downloads": saved,
            "count": len(saved),
            "note": "下载文件已写入会话工作区 browser-downloads/，可在文件面板查看/下载",
        }


async def tool_dialog_response(ctx: Any, params: dict) -> dict:
    """browser_dialog_response：预置下一次原生 dialog 的响应。

    原生 confirm/prompt 默认自动接受；需要输入 prompt 文本或取消时，
    先调用本工具再触发弹窗动作。响应只生效一次，导航后清空。
    """
    action = str(params.get("action") or "accept").lower()
    if action not in ("accept", "dismiss"):
        raise BrowserSessionError("dialog action 只能是 accept / dismiss")
    async with AsyncSessionLocal() as db:
        row = await _require_run_session(db, ctx)
        await ensure_remote_alive(db, row)
        result = await browser_client.dialog_response(
            row.browser_service_session_id,
            action=action,
            prompt_text=str(params.get("prompt_text") or ""),
        )
        row.last_active_at = _utcnow()
        await db.commit()
        return {
            "session_id": row.id,
            "action": result.get("action") or action,
            "queued": result.get("queued"),
            "prompt_text": result.get("prompt_text") or "",
            "error": result.get("error") or "",
            "note": "响应只对下一次原生弹窗生效；随后触发弹窗动作并重新 Snapshot 验证页面变化",
        }


async def tool_confirm(ctx: Any, params: dict) -> dict:
    """执行经 HITL 审批的高风险动作（browser_confirm_action）。"""
    async with AsyncSessionLocal() as db:
        row = await _require_run_session(db, ctx)
        await ensure_remote_alive(db, row)
        checkpoint = dict(row.checkpoint_json or {})
        pending = checkpoint.get("pending_action") or {}
        pending_id = str(params.get("pending_action_id") or "")
        if not pending or (pending_id and pending_id != str(pending.get("payload", {}).get("action_id"))):
            raise BrowserSessionError(
                "没有待确认的高风险动作（或 pending_action_id 不匹配）。"
                "请先重新执行原动作获取确认请求"
            )
        version = await _ensure_agent_lease(db, row, ctx)
        payload = {**pending.get("payload", {}), "allow_dangerous": True,
                   "expected_lease_version": version}
        result = await _run_action(row, browser_client.action, payload)
        out = _result_payload(result)
        checkpoint.pop("pending_action", None)
        row.checkpoint_json = checkpoint
        row.current_url = str(out.get("url_after") or row.current_url or "")
        row.current_title = str(out.get("title_after") or row.current_title or "")
        row.last_active_at = _utcnow()
        await db.commit()
        out["risk"] = pending.get("risk") or {}
        return out
