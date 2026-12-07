"""Workspace 能力适配：命令 / 文件（第一阶段继续使用 workspace-agent）。"""
from __future__ import annotations

import posixpath
from typing import Optional
from urllib.parse import parse_qs, urlsplit

from app.services.sandbox import agent_client
from app.services.sandbox.common import SandboxError

from . import aio_client
from .exceptions import ComputerAccessDenied, ComputerRuntimeError
from .models import CommandResult

WORKSPACE_ROOT = "/workspace"


def safe_workspace_path(path: str) -> str:
    """限制文件操作在授权 Workspace 内（任务书 §9.1-5）。"""
    raw = (path or "").strip() or WORKSPACE_ROOT
    if not raw.startswith("/"):
        raw = posixpath.join(WORKSPACE_ROOT, raw)
    normalized = posixpath.normpath(raw)
    if normalized == WORKSPACE_ROOT:
        return normalized
    if not normalized.startswith(WORKSPACE_ROOT + "/"):
        raise ComputerAccessDenied(f"文件路径超出 Workspace 授权范围：{path}")
    return normalized


async def terminal_session(sandbox_id: int) -> dict:
    """创建 AIO 终端会话，只返回受控路径与会话 ID（不含容器地址）。"""
    url = await aio_client.shell_terminal_url(sandbox_id)
    parsed = urlsplit(url or "")
    session_id = (parse_qs(parsed.query).get("session_id") or [""])[0]
    if parsed.path != "/terminal" or not session_id:
        raise ComputerRuntimeError("AIO 终端地址格式异常，拒绝转发")
    return {
        "session_id": session_id,
        "terminal_path": f"/terminal?session_id={session_id}",
    }


async def run_command(
    sandbox_id: int, command: str, *, working_directory: str = WORKSPACE_ROOT,
    timeout_seconds: int = 600, wait_seconds: float = 30.0,
) -> CommandResult:
    cwd = safe_workspace_path(working_directory)
    try:
        data = await agent_client.exec_command(
            sandbox_id, command, working_directory=cwd,
            timeout_seconds=timeout_seconds, wait_seconds=wait_seconds,
        )
    except SandboxError as exc:
        raise ComputerRuntimeError(str(exc)) from exc
    return CommandResult(
        operation_id=str(data.get("operation_id") or ""),
        status=str(data.get("status") or "succeeded"),
        exit_code=data.get("exit_code"),
        stdout=str(data.get("stdout") or data.get("output") or ""),
        stderr=str(data.get("stderr") or ""),
        truncated=bool(data.get("truncated")),
        duration_ms=int(data.get("duration_ms") or 0),
    )


async def read_file(sandbox_id: int, path: str, *, offset: int = 0, limit: int = 2000) -> dict:
    return await agent_client.read_file(
        sandbox_id, safe_workspace_path(path), offset=offset, limit=limit,
    )


async def write_file(
    sandbox_id: int, path: str, content: str, *, encoding: str = "utf-8",
) -> dict:
    return await agent_client.write_file(
        sandbox_id, safe_workspace_path(path), content, encoding=encoding,
    )


async def list_dir(sandbox_id: int, path: str = WORKSPACE_ROOT) -> dict:
    return await agent_client.list_dir(sandbox_id, safe_workspace_path(path))


async def edit_file(
    sandbox_id: int, path: str, old_string: str, new_string: str,
    replace_all: bool = False,
) -> dict:
    return await agent_client.edit_file(
        sandbox_id, safe_workspace_path(path), old_string, new_string, replace_all,
    )


async def delete_path(sandbox_id: int, path: str) -> dict:
    return await agent_client.delete_path(sandbox_id, safe_workspace_path(path))


async def operation_status(sandbox_id: int, operation_id: str) -> dict:
    return await agent_client.operation_status(sandbox_id, operation_id)


async def cancel_operation(sandbox_id: int, operation_id: str) -> dict:
    return await agent_client.cancel_operation(sandbox_id, operation_id)


def preview_path_for_download(filename: str) -> Optional[str]:
    """浏览器下载落点（与 Workspace Agent 约定一致）。"""
    name = posixpath.basename(filename or "")
    if not name:
        return None
    return posixpath.join(WORKSPACE_ROOT, "browser-downloads", name)
