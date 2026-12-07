"""Backend → 浏览器数据面客户端。

- 按 BrowserSession 的 sandbox_id 经 Runner Gateway 访问容器内 browser_service；
- 不存在全局 browser-service 回落；Computer 未启用时直接不可用；
- 地址与令牌不暴露给模型与前端；所有返回都按真实状态解析，网络错误不伪装成功。
"""
from __future__ import annotations

import logging
import re
from typing import Any, Optional

import httpx

from app.core.config import settings

logger = logging.getLogger("ai_plat.browser.client")


class BrowserServiceError(Exception):
    """Browser Service 返回业务错误。"""

    def __init__(self, message: str, *, status_code: int = 502, code: str = ""):
        super().__init__(message)
        self.status_code = status_code
        self.code = code or "browser_service_error"


class BrowserServiceUnavailable(BrowserServiceError):
    code = "browser_unavailable"

    def __init__(self, message: str):
        super().__init__(message, status_code=503)


def browser_available() -> bool:
    """浏览器数据面是否可用。

    唯一路径：目标 Sandbox 内 browser_service，经 Runner Gateway 访问。
    不存在全局 browser-service 回落；Computer 未启用时直接不可用。
    """
    return bool(settings.COMPUTER_RUNTIME_ENABLED) and bool(
        (settings.SANDBOX_RUNNER_CONTROL_URL or "").strip()
    ) and bool((settings.SANDBOX_RUNNER_TOKEN or "").strip())


async def _sandbox_id_for_session(session_id: str) -> int:
    """浏览器会话所属 Sandbox；Computer 模式下缺失即拒绝，禁止隐式回落。"""
    from app.core.database import AsyncSessionLocal
    from app.models.browser import BrowserSession

    async with AsyncSessionLocal() as db:
        row = await db.get(BrowserSession, session_id)
    if row is None or not row.sandbox_id:
        return 0
    return int(row.sandbox_id)


async def _endpoint(
    path: str, *, session_id: str = "", sandbox_id: int = 0,
) -> tuple[str, dict]:
    if not settings.COMPUTER_RUNTIME_ENABLED:
        raise BrowserServiceUnavailable(
            "Computer Runtime 未启用：浏览器只能在项目 Computer 内运行，"
            "不再回落到全局 browser-service"
        )
    if not browser_available():
        raise BrowserServiceUnavailable("Computer Runtime 未配置 Runner Gateway")
    runner = (settings.SANDBOX_RUNNER_CONTROL_URL or "").strip().rstrip("/")
    token = (settings.SANDBOX_RUNNER_TOKEN or "").strip()
    if not runner or not token:
        raise BrowserServiceUnavailable("Computer Runtime 未配置 Runner Gateway")
    target = int(sandbox_id or 0)
    if not target and session_id:
        target = await _sandbox_id_for_session(session_id)
    if not target:
        raise BrowserServiceUnavailable(
            "浏览器会话未绑定 Computer（Sandbox 未就绪或项目会话缺失），"
            "请确认项目工作空间已启动后重试"
        )
    return f"{runner}/gateway/sandboxes/{target}/browser{path}", {
        "X-Runner-Token": token,
    }


def _error(response: httpx.Response) -> BrowserServiceError:
    message = f"Browser Service 返回 HTTP {response.status_code}"
    try:
        data = response.json()
    except ValueError:
        data = None
    if isinstance(data, dict):
        for key in ("detail", "message"):
            value = data.get(key)
            if isinstance(value, str) and value:
                message = value
                break
    code = ""
    if isinstance(data, dict) and str(data.get("code") or "").strip():
        code = str(data["code"]).strip()
    elif response.status_code == 404:
        code = "browser_session_not_found"
    elif response.status_code == 409:
        code = "browser_control_conflict"
    elif response.status_code == 429:
        code = "browser_capacity_exceeded"
    return BrowserServiceError(message, status_code=response.status_code, code=code)


_SESSION_PATH_RE = re.compile(r"^/sessions/([^/?#]+)")


def _session_from_path(path: str) -> str:
    match = _SESSION_PATH_RE.match(path or "")
    return match.group(1) if match else ""


async def _request_json(
    method: str, path: str, *, json: Optional[dict] = None,
    timeout: float = 30.0, session_id: str = "",
) -> dict:
    url, headers = await _endpoint(
        path, session_id=session_id or _session_from_path(path),
    )
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(connect=10.0, read=timeout,
                                                           write=timeout, pool=10.0)) as client:
            response = await client.request(method, url, json=json, headers=headers)
    except httpx.HTTPError as exc:
        raise BrowserServiceUnavailable(
            "浏览器数据面暂不可达，请确认项目 Computer 与 Runner 正常"
        ) from exc
    if response.status_code >= 400:
        raise _error(response)
    try:
        data = response.json()
    except ValueError:
        raise BrowserServiceError("Browser Service 返回非 JSON 响应") from None
    return data if isinstance(data, dict) else {"data": data}


async def dialog_response(session_id: str, *, action: str = "accept",
                          prompt_text: str = "") -> dict:
    """预置下一次原生 dialog 的响应（accept/dismiss，prompt 可带文本）。"""
    return await _request_json(
        "POST", f"/sessions/{session_id}/dialog-response",
        json={"action": action, "prompt_text": prompt_text},
    )


async def _request_bytes(
    method: str, path: str, *, json: Optional[dict] = None, timeout: float = 60.0,
    session_id: str = "",
) -> tuple[bytes, httpx.Headers]:
    url, headers = await _endpoint(
        path, session_id=session_id or _session_from_path(path),
    )
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(connect=10.0, read=timeout,
                                                           write=timeout, pool=10.0)) as client:
            response = await client.request(method, url, json=json, headers=headers)
    except httpx.HTTPError as exc:
        raise BrowserServiceUnavailable(
            "浏览器数据面暂不可达，请确认项目 Computer 与 Runner 正常"
        ) from exc
    if response.status_code >= 400:
        raise _error(response)
    return response.content, response.headers


async def create_session(
    session_id: str, *, mode: str, url: str, width: int, height: int,
    allowed_origins: Optional[list[str]] = None, persistent: bool = False,
    ttl_seconds: int = 0,
) -> dict:
    return await _request_json(
        "POST", "/sessions",
        json={
            "session_id": session_id,
            "mode": mode,
            "url": url,
            "viewport": {"width": int(width), "height": int(height)},
            "allowed_origins": allowed_origins or [],
            "persistent": bool(persistent),
            "ttl_seconds": int(ttl_seconds or 0),
        },
        timeout=max(60.0, float(settings.BROWSER_NAVIGATION_TIMEOUT_SECONDS) + 30.0),
        session_id=session_id,
    )


async def get_session(session_id: str) -> dict:
    return await _request_json("GET", f"/sessions/{session_id}")


async def delete_session(session_id: str) -> None:
    if not browser_available():
        return
    try:
        await _request_json("DELETE", f"/sessions/{session_id}", timeout=10.0)
    except (BrowserServiceError, BrowserServiceUnavailable):
        logger.info("关闭浏览器会话失败 session=%s", session_id)


async def set_control(session_id: str, *, control_owner: str, control_lease_version: int) -> dict:
    """同步控制权到 Browser Service（数据库租约是权威记录）。

    Browser Service 维护进程内控制状态；用户交还后必须显式同步，
    否则 Agent 动作会被永久拒绝。
    """
    return await _request_json(
        "POST", f"/sessions/{session_id}/control",
        json={
            "control_owner": control_owner,
            "control_lease_version": int(control_lease_version or 0),
        },
        timeout=10.0,
    )


async def snapshot(session_id: str, *, tab_id: str = "") -> dict:
    return await _request_json(
        "POST", f"/sessions/{session_id}/snapshot",
        json={"tab_id": tab_id},
        timeout=max(20.0, float(settings.BROWSER_ACTION_TIMEOUT_SECONDS) + 10.0),
    )


async def resize_session(session_id: str, *, width: int, height: int) -> dict:
    """调整会话视口（桌面/移动视口切换与响应式验收）。"""
    return await _request_json(
        "POST", f"/sessions/{session_id}/viewport",
        json={"width": int(width), "height": int(height)},
        timeout=max(15.0, float(settings.BROWSER_ACTION_TIMEOUT_SECONDS) + 5.0),
    )


async def console_entries(session_id: str, *, tab_id: str = "",
                          limit: int = 100) -> dict:
    """读取控制台消息与未捕获页面异常（只读诊断）。"""
    return await _request_json(
        "POST", f"/sessions/{session_id}/console",
        json={"tab_id": tab_id, "limit": int(limit)},
        timeout=10.0,
    )


async def search_results(session_id: str, *, tab_id: str = "", wait_ms: int = 6000) -> dict:
    return await _request_json(
        "POST", f"/sessions/{session_id}/search-results",
        json={"tab_id": tab_id, "wait_ms": int(wait_ms)},
        timeout=max(20.0, float(wait_ms) / 1000.0 + 10.0),
    )


async def action(session_id: str, payload: dict) -> dict:
    return await _request_json(
        "POST", f"/sessions/{session_id}/actions", json=payload,
        timeout=max(20.0, float(settings.BROWSER_ACTION_TIMEOUT_SECONDS) + 20.0),
    )


async def tabs(session_id: str) -> dict:
    return await _request_json("GET", f"/sessions/{session_id}/tabs")


async def tab_action(session_id: str, payload: dict) -> dict:
    return await _request_json("POST", f"/sessions/{session_id}/tabs", json=payload)


async def screenshot(session_id: str, *, tab_id: str = "", full_page: bool = False) -> bytes:
    data, _headers_out = await _request_bytes(
        "POST", f"/sessions/{session_id}/screenshot",
        json={"tab_id": tab_id, "full_page": bool(full_page)},
        timeout=max(30.0, float(settings.BROWSER_ACTION_TIMEOUT_SECONDS) + 20.0),
    )
    return data


async def upload(session_id: str, payload: dict) -> dict:
    return await _request_json(
        "POST", f"/sessions/{session_id}/upload", json=payload,
        timeout=max(60.0, float(settings.BROWSER_ACTION_TIMEOUT_SECONDS) + 40.0),
    )


async def downloads(session_id: str) -> dict:
    return await _request_json("GET", f"/sessions/{session_id}/downloads")


async def download_bytes(session_id: str, download_id: str) -> tuple[bytes, dict]:
    data, headers = await _request_bytes(
        "GET", f"/sessions/{session_id}/downloads/{download_id}", timeout=120.0,
    )
    meta = {
        "filename": headers.get("x-download-filename", ""),
        "mime": headers.get("content-type", ""),
    }
    return data, meta
