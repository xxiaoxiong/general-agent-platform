"""Computer Session 管理：BrowserSession / Run 与 Sandbox Generation 绑定。

任务书 §7.1 / §8.2：
- Generation 变化后旧 BrowserSession 必须失效；
- Run 恢复先检查原 Generation，禁止静默连接新容器继续旧命令。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.browser import BrowserSession
from app.models.computer import ComputerRunBinding
from app.models.sandbox import SandboxInstance, SandboxRuntimeTemplate

logger = logging.getLogger("ai_plat.computer.session")

_ACTIVE_STATUSES = (
    "created", "starting", "ready", "agent_running", "user_takeover",
    "waiting_approval", "interrupted",
)


def _utcnow() -> datetime:
    return datetime.utcnow()


async def bind_browser_session(
    db: AsyncSession,
    session: BrowserSession,
    sandbox: SandboxInstance,
    *,
    browser_runtime_id: str = "",
    browser_profile_id: str = "",
) -> BrowserSession:
    """把浏览器会话绑定到确定的 Sandbox Generation。"""
    session.sandbox_id = int(sandbox.id)
    session.sandbox_generation = int(sandbox.generation)
    session.browser_runtime_id = (browser_runtime_id or f"aio-browser-{sandbox.id}")[:80]
    session.browser_profile_id = (browser_profile_id or "")[:80] or None
    session.connection_status = "connected"
    session.last_seen_at = _utcnow()
    await db.flush()
    return session


async def touch_session(db: AsyncSession, session_id: str) -> None:
    row = await db.get(BrowserSession, session_id)
    if row is None:
        return
    row.last_seen_at = _utcnow()
    row.connection_status = "connected"
    await db.flush()


async def invalidate_stale_sessions(
    db: AsyncSession, workspace_id: int, sandbox: SandboxInstance,
) -> list[str]:
    """Generation 变化：旧会话标记 interrupted，禁止连接旧容器。

    返回被失效的会话 ID；调用方负责在提交后通知 Browser Service 关闭远端会话。
    """
    rows = (await db.execute(
        select(BrowserSession).where(
            BrowserSession.workspace_id == int(workspace_id),
            BrowserSession.status.in_(_ACTIVE_STATUSES),
        )
    )).scalars().all()
    stale: list[str] = []
    for row in rows:
        if row.sandbox_id == int(sandbox.id) and row.sandbox_generation == int(sandbox.generation):
            continue
        row.status = "interrupted"
        row.connection_status = "generation_changed"
        row.control_owner = "none"
        row.control_lease_expires_at = None
        row.updated_at = _utcnow()
        stale.append(row.id)
    if stale:
        await db.flush()
        logger.info("Sandbox Generation 变化，失效浏览器会话 %d 个", len(stale))
    return stale


async def invalidate_runtime_sessions(
    db: AsyncSession, workspace_id: int, sandbox: SandboxInstance,
) -> list[str]:
    """容器停止后唤醒：运行时浏览器会话无法恢复，必须失效同 Generation 的会话。

    与 Generation 变化不同，这里 Sandbox 身份不变；旧 Tab / CDP Session 已随容器
    停止丢失，继续连接会得到不可预期的空白或错误页面。
    """
    rows = (await db.execute(
        select(BrowserSession).where(
            BrowserSession.workspace_id == int(workspace_id),
            BrowserSession.sandbox_id == int(sandbox.id),
            BrowserSession.sandbox_generation == int(sandbox.generation),
            BrowserSession.status.in_(_ACTIVE_STATUSES),
        )
    )).scalars().all()
    stale: list[str] = []
    for row in rows:
        row.status = "interrupted"
        row.connection_status = "runtime_lost"
        row.control_owner = "none"
        row.control_lease_expires_at = None
        row.updated_at = _utcnow()
        stale.append(row.id)
    if stale:
        await db.flush()
        logger.info("Sandbox 停止/唤醒，失效运行时浏览器会话 %d 个", len(stale))
    return stale


async def ensure_run_binding(
    db: AsyncSession,
    run_id: str,
    *,
    workspace_id: int,
    sandbox: Optional[SandboxInstance],
    template: Optional[SandboxRuntimeTemplate] = None,
    capability_snapshot: Optional[dict] = None,
) -> ComputerRunBinding:
    """写入 Run 与 Computer 的绑定快照（一个 Run 只保留最新绑定）。"""
    row = (await db.execute(
        select(ComputerRunBinding).where(ComputerRunBinding.run_id == str(run_id))
    )).scalar_one_or_none()
    if row is None:
        row = ComputerRunBinding(run_id=str(run_id), workspace_id=int(workspace_id))
        db.add(row)
    row.workspace_id = int(workspace_id)
    if sandbox is not None:
        row.sandbox_id = int(sandbox.id)
        row.sandbox_generation = int(sandbox.generation)
        row.image_digest = sandbox.image_digest
    if template is not None:
        row.runtime_template_id = int(template.id)
        row.runtime_template_version = int(template.version)
    if capability_snapshot is not None:
        row.capability_snapshot = capability_snapshot
    row.updated_at = _utcnow()
    await db.flush()
    return row


async def get_run_binding(db: AsyncSession, run_id: str) -> Optional[ComputerRunBinding]:
    return (await db.execute(
        select(ComputerRunBinding).where(ComputerRunBinding.run_id == str(run_id))
    )).scalar_one_or_none()


async def check_run_generation(
    db: AsyncSession, run_id: str, sandbox: SandboxInstance,
) -> Optional[ComputerRunBinding]:
    """Run 恢复前检查 Generation。

    返回绑定（无绑定视为可继续，由调用方记录新绑定）；若绑定存在且 Generation
    不一致，必须由 Agent 重新规划，不能静默继续。
    """
    binding = await get_run_binding(db, run_id)
    if binding is None or binding.sandbox_id is None:
        return None
    if int(binding.sandbox_id) != int(sandbox.id) or int(
        binding.sandbox_generation or 0
    ) != int(sandbox.generation):
        from .exceptions import ComputerGenerationStale

        raise ComputerGenerationStale(
            "Computer 已被重建（Sandbox Generation 变化），"
            "旧命令与浏览器会话不能继续执行，请重新检查环境后继续"
        )
    return binding
