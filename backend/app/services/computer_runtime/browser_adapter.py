"""Browser 适配：项目内 Chromium / CDP / Browser UI 能力（任务书 §7.2）。

浏览器主链路由 Computer 内的 browser_service 承载（Backend / 前端经 Runner
Gateway 访问）；本适配器只暴露同一 Chromium 的状态与受控 CDP 信息，
不把 CDP 端口直接交给客户端。
"""
from __future__ import annotations

from typing import Optional
from urllib.parse import urlsplit

from . import aio_client
from .exceptions import ComputerCapabilityUnavailable, ComputerNotReady, ComputerRuntimeError


def _mask_cdp(url: str) -> str:
    """CDP 地址只回传内部代理标识，不回传容器 IP / 端口。"""
    if not url:
        return ""
    return "cdp://computer/{sandbox}/browser"


def _cdp_path(url: str) -> str:
    """只返回 CDP 的路径部分（供 Computer Gateway 拼接），不含 host / port。"""
    try:
        path = urlsplit(url).path or ""
    except ValueError:
        return ""
    return path if path.startswith("/cdp/") else ""


async def info(sandbox_id: int) -> dict:
    try:
        data = await aio_client.browser_info(sandbox_id)
    except ComputerCapabilityUnavailable:
        return {"available": False, "reason": "browser_capability_unavailable"}
    except ComputerNotReady:
        return {"available": False, "reason": "computer_not_ready"}
    except ComputerRuntimeError as exc:
        return {"available": False, "reason": str(exc)[:300]}
    cdp_url = str(
        (data or {}).get("cdp_url")
        or (data or {}).get("cdpUrl")
        or ((data or {}).get("data") or {}).get("cdp_url")
        or ""
    )
    return {
        "available": True,
        "cdp_url": _mask_cdp(cdp_url),
        # 仅路径：前端用票据 + Gateway 组成 ws(s)://<平台域名>/.../gateway/browser/<path>
        "cdp_path": _cdp_path(cdp_url),
        "cdp_available": bool(cdp_url),
        "version": str((data or {}).get("version") or ""),
        "current_url": str((data or {}).get("url") or ""),
        "title": str((data or {}).get("title") or ""),
        "viewport": (data or {}).get("viewport"),
        "page_viewport": (data or {}).get("page_viewport"),
    }


async def screenshot(sandbox_id: int) -> dict:
    try:
        image = await aio_client.browser_screenshot(sandbox_id)
    except (ComputerCapabilityUnavailable, ComputerNotReady) as exc:
        raise ComputerCapabilityUnavailable(f"项目浏览器截图不可用：{exc}") from exc
    import base64

    return {
        "mime": "image/png",
        "image_base64": base64.b64encode(image).decode("ascii"),
        "source": "computer_browser",
    }


def download_dir() -> str:
    """浏览器下载直接写入 Workspace（任务书 §7.2）。"""
    return "/workspace/browser-downloads"


def upload_dir() -> str:
    return "/workspace/uploads"


async def download_path(filename: str) -> Optional[str]:
    from .workspace_adapter import preview_path_for_download

    return preview_path_for_download(filename)
