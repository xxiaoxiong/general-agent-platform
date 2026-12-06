"""AIO Daemon 客户端（Backend -> Runner Gateway -> aiod）。

安全边界（任务书 §9.1）：
- Backend 不直接解析 Sandbox 容器 IP，也不持有 aiod 端口；
- API Key 只由 Runner Gateway 注入，客户端只持有 Runner 内部令牌；
- 错误信息不回显 API Key / 内部地址。
"""
from __future__ import annotations

import logging
from typing import Any, Optional

import httpx

from app.core.config import settings

from .exceptions import (
    ComputerCapabilityUnavailable, ComputerNotReady, ComputerRuntimeError,
)

logger = logging.getLogger("ai_plat.computer.aio")

# AIO 官方 API 路径（v1）；实现集中在 APPLY 常量，便于 Daemon 升级时适配
PATH_SANDBOX = "v1/sandbox"
PATH_CONTEXT = "v1/sandbox/context"
PATH_SHELL_EXEC = "v1/bash/exec"
PATH_FILE_READ = "v1/file/read"
PATH_FILE_WRITE = "v1/file/write"
PATH_FILE_LIST = "v1/file/list"
PATH_BROWSER_INFO = "v1/browser/info"
PATH_BROWSER_SCREENSHOT = "v1/browser/screenshot"
PATH_BROWSER_NAVIGATE = "v1/browser/page/navigate"
PATH_SHELL_TERMINAL_URL = "v1/shell/terminal-url"
PATH_VNC_INDEX = "vnc/index.html"


def base_url() -> str:
    return (settings.SANDBOX_RUNNER_CONTROL_URL or "").rstrip("/")


def aio_path(sandbox_id: int, suffix: str) -> str:
    return f"/gateway/sandboxes/{int(sandbox_id)}/aio/{suffix.lstrip('/')}"


def _headers() -> dict:
    return {"X-Runner-Token": settings.SANDBOX_RUNNER_TOKEN}


def unwrap(data: Any) -> Any:
    """兼容 AIO 统一响应包 ``{"success": bool, "data": ...}``。"""
    if isinstance(data, dict) and "data" in data and (
        "success" in data or "message" in data or "code" in data
    ):
        return data.get("data")
    return data


async def _request(
    sandbox_id: int,
    method: str,
    suffix: str,
    *,
    json: Optional[dict] = None,
    params: Optional[dict] = None,
    timeout: float = 60.0,
    raw: bool = False,
) -> Any:
    url = f"{base_url()}{aio_path(sandbox_id, suffix)}"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.request(
                method, url, json=json, params=params, headers=_headers(),
            )
    except httpx.HTTPError as exc:
        raise ComputerRuntimeError(f"AIO Daemon 不可达：{exc}") from exc
    if response.status_code == 404:
        raise ComputerCapabilityUnavailable(
            f"AIO Daemon 不支持该能力（{suffix}）"
        )
    if response.status_code == 409:
        raise ComputerNotReady("Computer 尚未就绪")
    if response.status_code >= 400:
        raise ComputerRuntimeError(
            f"AIO 操作失败（HTTP {response.status_code}）：{response.text[:300]}"
        )
    if raw:
        return response.text
    try:
        return unwrap(response.json())
    except Exception as exc:  # noqa: BLE001
        raise ComputerRuntimeError(f"AIO 返回非 JSON 响应：{exc}") from exc


async def _request_bytes(
    sandbox_id: int, method: str, suffix: str, *,
    params: Optional[dict] = None, timeout: float = 60.0,
) -> bytes:
    """二进制响应（截图等）：不能按文本解码。"""
    url = f"{base_url()}{aio_path(sandbox_id, suffix)}"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.request(
                method, url, params=params, headers=_headers(),
            )
    except httpx.HTTPError as exc:
        raise ComputerRuntimeError(f"AIO Daemon 不可达：{exc}") from exc
    if response.status_code == 404:
        raise ComputerCapabilityUnavailable(f"AIO Daemon 不支持该能力（{suffix}）")
    if response.status_code >= 400:
        raise ComputerRuntimeError(
            f"AIO 操作失败（HTTP {response.status_code}）：{response.text[:200]}"
        )
    return response.content


async def health(sandbox_id: int) -> dict:
    data = await _request(sandbox_id, "GET", PATH_SANDBOX, timeout=15)
    return data if isinstance(data, dict) else {"raw": data}


async def context(sandbox_id: int) -> dict:
    data = await _request(sandbox_id, "GET", PATH_CONTEXT, timeout=15)
    return data if isinstance(data, dict) else {}


async def exec_command(
    sandbox_id: int, command: str, *, cwd: str = "/workspace", timeout: float = 120.0,
) -> dict:
    data = await _request(
        sandbox_id, "POST", PATH_SHELL_EXEC,
        json={"command": command, "exec_dir": cwd, "async_mode": False,
              "timeout": timeout},
        timeout=timeout + 15.0,
    )
    return data if isinstance(data, dict) else {"output": str(data)}


async def read_file(sandbox_id: int, path: str) -> dict:
    data = await _request(
        sandbox_id, "POST", PATH_FILE_READ, json={"file": path}, timeout=60,
    )
    return data if isinstance(data, dict) else {"content": str(data)}


async def write_file(sandbox_id: int, path: str, content: str) -> dict:
    data = await _request(
        sandbox_id, "POST", PATH_FILE_WRITE,
        json={"file": path, "content": content}, timeout=120,
    )
    return data if isinstance(data, dict) else {}


async def list_dir(sandbox_id: int, path: str) -> dict:
    data = await _request(
        sandbox_id, "POST", PATH_FILE_LIST, json={"path": path}, timeout=60,
    )
    return data if isinstance(data, dict) else {}


async def browser_info(sandbox_id: int) -> dict:
    data = await _request(sandbox_id, "GET", PATH_BROWSER_INFO, timeout=30)
    return data if isinstance(data, dict) else {}


async def browser_screenshot(sandbox_id: int) -> bytes:
    return await _request_bytes(
        sandbox_id, "GET", PATH_BROWSER_SCREENSHOT, timeout=60,
    )


async def browser_navigate(sandbox_id: int, url: str) -> dict:
    data = await _request(
        sandbox_id, "POST", PATH_BROWSER_NAVIGATE,
        json={"url": url}, timeout=60,
    )
    return data if isinstance(data, dict) else {}


async def shell_terminal_url(sandbox_id: int) -> str:
    """创建终端会话并返回 AIO 终端页 URL（仅内部使用，需脱敏后返回前端）。"""
    data = await _request(
        sandbox_id, "GET", PATH_SHELL_TERMINAL_URL, timeout=30,
    )
    return data if isinstance(data, str) else str((data or {}).get("url") or "")


async def vnc_index(sandbox_id: int) -> str:
    """探测 noVNC 页面（返回 HTML；401/403 视为需要票据但服务存在）。"""
    return await _request(sandbox_id, "GET", PATH_VNC_INDEX, timeout=20, raw=True)
