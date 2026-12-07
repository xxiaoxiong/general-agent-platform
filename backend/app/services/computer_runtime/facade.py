"""Computer Runtime Facade（任务书 §6）：统一 Computer 查询与操作入口。

Agent 工具与 API 只依赖本 Facade，不直接依赖 AIO API 细节。
"""
from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.sandbox import (
    SandboxInstance, SandboxRuntimeTemplate, Workspace,
)
from app.services.sandbox import runtime as sandbox_runtime
from app.services.sandbox import templates as sandbox_templates
from app.services.sandbox.common import SandboxError

from . import (
    aio_client, browser_adapter, capabilities, desktop_adapter,
    session_manager, workspace_adapter,
)
from .exceptions import (
    ComputerDisabled, ComputerNotFound, ComputerNotReady,
)
from .models import CommandResult, ComputerSnapshot

logger = logging.getLogger("ai_plat.computer.facade")

FACADE_VERSION = "1.0"


class ComputerRuntimeFacade:
    """Computer 统一门面（只读查询 + 受控操作）。"""

    # ── 查询 ────────────────────────────────────────────────────────────
    async def latest_sandbox(
        self, db: AsyncSession, workspace_id: int,
    ) -> Optional[SandboxInstance]:
        return await sandbox_runtime.latest_sandbox(db, workspace_id)

    async def template_for(
        self, db: AsyncSession, sandbox: Optional[SandboxInstance],
    ) -> Optional[SandboxRuntimeTemplate]:
        if sandbox is not None and sandbox.runtime_template_id:
            row = await db.get(SandboxRuntimeTemplate, int(sandbox.runtime_template_id))
            if row is not None:
                return row
        return await sandbox_templates.select_template(db)

    def _declared(self, template: Optional[SandboxRuntimeTemplate]) -> dict:
        return sandbox_templates.declared_capabilities(template)

    async def snapshot(
        self, db: AsyncSession, workspace_id: int,
    ) -> ComputerSnapshot:
        workspace = await db.get(Workspace, int(workspace_id))
        if workspace is None or workspace.deleted_at is not None:
            raise ComputerNotFound("Workspace 不存在或已删除")
        sandbox = await self.latest_sandbox(db, workspace.id)
        template = await self.template_for(db, sandbox)
        snapshot = ComputerSnapshot(
            workspace_id=int(workspace.id),
            sandbox_id=int(sandbox.id) if sandbox else None,
            sandbox_generation=int(sandbox.generation) if sandbox else None,
            template_name=(template.name if template else ""),
            template_version=(int(template.version) if template else None),
            image=(template.image if template else ""),
            image_digest=(sandbox.image_digest if sandbox else "") or "",
            observed_state=(sandbox.observed_state if sandbox else "missing"),
            runtime_health=(sandbox.runtime_health_status if sandbox else "unknown"),
            capabilities=dict(
                (sandbox.capabilities_json if sandbox else None)
                or {"declared": self._declared(template), "available": {}, "healthy": {}}
            ),
            last_probe_at=(
                sandbox.last_capability_probe_at.isoformat()
                if sandbox is not None and sandbox.last_capability_probe_at else None
            ),
            container_ready=bool(
                sandbox is not None
                and sandbox.observed_state == "ready"
                and sandbox.desired_state == "running"
            ),
        )
        return snapshot

    async def probe(
        self, db: AsyncSession, workspace_id: int, *, persist: bool = True,
    ) -> dict:
        """探测能力并写入能力快照（declared / available / healthy）。"""
        workspace = await db.get(Workspace, int(workspace_id))
        if workspace is None or workspace.deleted_at is not None:
            raise ComputerNotFound("Workspace 不存在或已删除")
        sandbox = await self.latest_sandbox(db, workspace.id)
        if sandbox is None or sandbox.observed_state != "ready":
            raise ComputerNotReady("Computer 尚未就绪，无法探测能力")
        template = await self.template_for(db, sandbox)
        declared = self._declared(template)
        snapshot = await capabilities.probe(sandbox, declared)
        if persist:
            await sandbox_runtime.record_capabilities(
                db, sandbox, snapshot, health_status=str(snapshot.get("health")),
            )
        return snapshot

    async def ensure_ready(
        self, db: AsyncSession, workspace_id: int, *,
        capability: Optional[str] = None,
    ) -> SandboxInstance:
        if not settings.COMPUTER_RUNTIME_ENABLED:
            raise ComputerDisabled("Computer Runtime 未启用")
        sandbox = await self.latest_sandbox(db, workspace_id)
        if sandbox is None:
            raise ComputerNotFound("Workspace 尚未创建 Sandbox")
        if sandbox.observed_state != "ready" or sandbox.desired_state != "running":
            raise ComputerNotReady("Computer 尚未就绪")
        if capability:
            snapshot = sandbox.capabilities_json or {}
            if not (snapshot.get("healthy") or {}):
                # 首次调用 / 对账尚未探测：现场探测一次，避免能力快照缺失导致误判
                snapshot = await self.probe(db, workspace_id, persist=True)
            if not capabilities.capability_enabled(snapshot, capability):
                raise ComputerNotReady(
                    f"Computer 能力 {capability} 当前不可用；"
                    "请先重新探测能力或检查模板配置"
                )
        return sandbox

    async def wake(
        self, db: AsyncSession, workspace_id: int, *, user_id: Optional[int] = None,
    ) -> dict:
        """唤醒空闲停止的 Computer：复用 Volume 启动并失效运行时浏览器会话。

        - 停止只释放计算资源，Workspace / Browser Profile Volume 保留；
        - 唤醒后旧 PTY / CDP / Browser Tab 不可恢复，因此同 Generation 的活动
          BrowserSession 必须标记 ``runtime_lost``；
        - 具体容器启动由现有 Sandbox lifecycle 负责（provision_workspace）。
        """
        if not settings.COMPUTER_RUNTIME_ENABLED:
            raise ComputerDisabled("Computer Runtime 未启用")
        workspace = await db.get(Workspace, int(workspace_id))
        if workspace is None or workspace.deleted_at is not None:
            raise ComputerNotFound("Workspace 不存在或已删除")
        sandbox = await self.latest_sandbox(db, workspace.id)
        if sandbox is None:
            raise ComputerNotFound("Workspace 尚未创建 Sandbox")
        if (sandbox.desired_state == "running"
                and sandbox.observed_state not in ("stopped", "failed")):
            return {
                "woken": False,
                "invalidated_sessions": [],
                "snapshot": (await self.snapshot(db, workspace_id)).to_dict(),
            }
        try:
            sandbox = await sandbox_runtime.provision_workspace(
                db, workspace, requested_by=user_id,
            )
        except SandboxError as exc:
            raise ComputerRuntimeError(str(exc)) from exc
        invalidated = await session_manager.invalidate_runtime_sessions(
            db, workspace_id, sandbox,
        )
        await db.flush()
        return {
            "woken": True,
            "invalidated_sessions": invalidated,
            "snapshot": (await self.snapshot(db, workspace_id)).to_dict(),
        }

    # ── Workspace 操作（命令 / 文件）────────────────────────────────────
    async def run_command(
        self, db: AsyncSession, workspace_id: int, command: str, *,
        working_directory: str = "/workspace", timeout_seconds: int = 600,
        wait_seconds: float = 30.0,
    ) -> CommandResult:
        sandbox = await self.ensure_ready(db, workspace_id, capability="shell")
        return await workspace_adapter.run_command(
            int(sandbox.id), command, working_directory=working_directory,
            timeout_seconds=timeout_seconds, wait_seconds=wait_seconds,
        )

    async def read_file(
        self, db: AsyncSession, workspace_id: int, path: str, *,
        offset: int = 0, limit: int = 2000,
    ) -> dict:
        sandbox = await self.ensure_ready(db, workspace_id, capability="files")
        return await workspace_adapter.read_file(
            int(sandbox.id), path, offset=offset, limit=limit,
        )

    async def write_file(
        self, db: AsyncSession, workspace_id: int, path: str, content: str,
        *, encoding: str = "utf-8",
    ) -> dict:
        sandbox = await self.ensure_ready(db, workspace_id, capability="files")
        return await workspace_adapter.write_file(
            int(sandbox.id), path, content, encoding=encoding,
        )

    async def edit_file(
        self, db: AsyncSession, workspace_id: int, path: str,
        old_string: str, new_string: str, replace_all: bool = False,
    ) -> dict:
        sandbox = await self.ensure_ready(db, workspace_id, capability="files")
        return await workspace_adapter.edit_file(
            int(sandbox.id), path, old_string, new_string, replace_all,
        )

    async def delete_path(
        self, db: AsyncSession, workspace_id: int, path: str,
    ) -> dict:
        sandbox = await self.ensure_ready(db, workspace_id, capability="files")
        return await workspace_adapter.delete_path(int(sandbox.id), path)

    async def operation_status(
        self, db: AsyncSession, workspace_id: int, operation_id: str,
    ) -> dict:
        sandbox = await self.ensure_ready(db, workspace_id, capability="shell")
        return await workspace_adapter.operation_status(int(sandbox.id), operation_id)

    async def cancel_operation(
        self, db: AsyncSession, workspace_id: int, operation_id: str,
    ) -> dict:
        sandbox = await self.ensure_ready(db, workspace_id, capability="shell")
        return await workspace_adapter.cancel_operation(int(sandbox.id), operation_id)

    async def list_dir(
        self, db: AsyncSession, workspace_id: int, path: str = "/workspace",
    ) -> dict:
        sandbox = await self.ensure_ready(db, workspace_id, capability="files")
        return await workspace_adapter.list_dir(int(sandbox.id), path)

    # ── Browser / Desktop ───────────────────────────────────────────────
    async def browser_status(self, db: AsyncSession, workspace_id: int) -> dict:
        sandbox = await self.ensure_ready(db, workspace_id, capability="browser")
        data = await browser_adapter.info(int(sandbox.id))
        data.update({
            "sandbox_id": int(sandbox.id),
            "sandbox_generation": int(sandbox.generation),
            "downloads_dir": browser_adapter.download_dir(),
            "uploads_dir": browser_adapter.upload_dir(),
        })
        return data

    async def browser_screenshot(self, db: AsyncSession, workspace_id: int) -> dict:
        sandbox = await self.ensure_ready(db, workspace_id, capability="browser")
        return await browser_adapter.screenshot(int(sandbox.id))

    async def desktop_status(self, db: AsyncSession, workspace_id: int) -> dict:
        sandbox = await self.ensure_ready(db, workspace_id, capability="desktop")
        data = await desktop_adapter.status(int(sandbox.id))
        data.update({
            "sandbox_id": int(sandbox.id),
            "sandbox_generation": int(sandbox.generation),
            "ws_path": desktop_adapter.desktop_ws_path(),
        })
        return data

    async def desktop_screenshot(self, db: AsyncSession, workspace_id: int) -> dict:
        sandbox = await self.ensure_ready(db, workspace_id, capability="desktop")
        return await desktop_adapter.screenshot(int(sandbox.id))

    async def desktop_action(
        self, db: AsyncSession, workspace_id: int, action: str, **params,
    ) -> dict:
        sandbox = await self.ensure_ready(db, workspace_id, capability="desktop")
        from app.services.computer_gateway import control_lease

        await control_lease.ensure_agent_input_allowed(db, workspace_id)
        return await desktop_adapter.action(int(sandbox.id), action, **params)

    async def terminal_session(self, db: AsyncSession, workspace_id: int) -> dict:
        """创建终端会话；实际页面与 WebSocket 经 Computer Gateway 票据访问。"""
        sandbox = await self.ensure_ready(db, workspace_id, capability="shell")
        data = await workspace_adapter.terminal_session(int(sandbox.id))
        data.update({
            "sandbox_id": int(sandbox.id),
            "sandbox_generation": int(sandbox.generation),
            "gateway_purpose": "terminal",
        })
        return data

    # ── 访问票据 / 控制权（委托 computer_gateway）───────────────────────
    async def issue_ticket(
        self, db: AsyncSession, workspace_id: int, user_id: int, purpose: str,
        *, ttl_seconds: int = 0,
    ) -> dict:
        from app.services.computer_gateway import access_ticket

        sandbox = await self.ensure_ready(db, workspace_id)
        return await access_ticket.issue(
            db, workspace_id=workspace_id, sandbox=sandbox,
            user_id=user_id, purpose=purpose, ttl_seconds=ttl_seconds,
        )

    async def takeover(
        self, db: AsyncSession, workspace_id: int, *, user_id: int,
        ttl_seconds: int = 0,
    ) -> dict:
        from app.services.computer_gateway import control_lease

        sandbox = await self.ensure_ready(db, workspace_id)
        return await control_lease.takeover(
            db, workspace_id=workspace_id, sandbox=sandbox,
            controller_id=f"user:{user_id}", ttl_seconds=ttl_seconds,
        )

    async def release(
        self, db: AsyncSession, workspace_id: int, *, user_id: int,
        lease_token: int,
    ) -> dict:
        from app.services.computer_gateway import control_lease

        return await control_lease.release(
            db, workspace_id=workspace_id, controller_type="user",
            controller_id=f"user:{user_id}", lease_token=lease_token,
        )

    # ── Run 绑定 ────────────────────────────────────────────────────────
    async def bind_run(
        self, db: AsyncSession, run_id: str, workspace_id: int,
    ) -> dict:
        sandbox = await self.latest_sandbox(db, workspace_id)
        template = await self.template_for(db, sandbox)
        binding = await session_manager.ensure_run_binding(
            db, run_id, workspace_id=workspace_id, sandbox=sandbox,
            template=template,
            capability_snapshot=(sandbox.capabilities_json if sandbox else None),
        )
        return {
            "run_id": binding.run_id,
            "workspace_id": binding.workspace_id,
            "sandbox_id": binding.sandbox_id,
            "sandbox_generation": binding.sandbox_generation,
            "runtime_template_version": binding.runtime_template_version,
            "image_digest": binding.image_digest,
        }

    async def check_generation(
        self, db: AsyncSession, run_id: str, workspace_id: int,
    ) -> dict:
        sandbox = await self.latest_sandbox(db, workspace_id)
        if sandbox is None:
            raise ComputerNotFound("Workspace 尚未创建 Sandbox")
        binding = await session_manager.check_run_generation(db, run_id, sandbox)
        return {
            "stale": False,
            "sandbox_id": int(sandbox.id),
            "sandbox_generation": int(sandbox.generation),
            "previous_generation": binding.sandbox_generation if binding else None,
        }


_facade: Optional[ComputerRuntimeFacade] = None


def get_computer_facade() -> ComputerRuntimeFacade:
    global _facade
    if _facade is None:
        _facade = ComputerRuntimeFacade()
    return _facade
