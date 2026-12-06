"""Computer Access Gateway 的传输层：HTTP / WebSocket 受控转发。"""
from __future__ import annotations

import logging
from typing import Optional
from urllib.parse import urlsplit

import httpx
import websockets
from fastapi import Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response, StreamingResponse

from app.core.config import settings

logger = logging.getLogger("ai_plat.computer.gateway")

_HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "host", "content-length",
    "x-runner-token", "x-aio-api-key", "authorization", "cookie",
}


def _runner_base() -> str:
    return (settings.SANDBOX_RUNNER_CONTROL_URL or "").rstrip("/")


def aio_http_url(sandbox_id: int, path: str) -> str:
    return (
        f"{_runner_base()}/gateway/sandboxes/{int(sandbox_id)}/aio/"
        f"{(path or '').lstrip('/')}"
    )


def aio_ws_url(sandbox_id: int, path: str) -> str:
    base = _runner_base().replace("http://", "ws://").replace("https://", "wss://")
    token = settings.SANDBOX_RUNNER_TOKEN or ""
    return (
        f"{base}/gateway/sandboxes/{int(sandbox_id)}/aio/ws/"
        f"{(path or '').lstrip('/')}?__token={token}"
    )


def _raw_query(scope: dict) -> str:
    raw = scope.get("query_string", b"").decode("latin-1")
    return "&".join(
        part for part in raw.split("&")
        if part and part.split("=", 1)[0] != "ticket"
    )


def _forward_headers(request: Request) -> dict:
    headers = {
        key: value for key, value in request.headers.items()
        if key.lower() not in _HOP_BY_HOP
    }
    headers["X-Runner-Token"] = settings.SANDBOX_RUNNER_TOKEN or ""
    return headers


async def proxy_http(
    request: Request, sandbox_id: int, path: str, *, timeout: float = 120.0,
    html_prefix: str = "",
) -> Response:
    """带票据校验后的 HTTP 转发（VNC 静态资源 / AIO API）。

    ``html_prefix`` 非空时对 HTML 中的 ``/vnc/`` 绝对路径做前缀重写，使 noVNC
    页面及其静态资源都经平台 Gateway 访问，而不是直连容器内部端口。
    """
    url = aio_http_url(sandbox_id, path)
    query = _raw_query(request.scope)
    if query:
        url = f"{url}?{query}"
    body = await request.body()
    client = httpx.AsyncClient(
        timeout=httpx.Timeout(connect=10.0, read=timeout, write=timeout, pool=10.0),
        follow_redirects=False,
    )
    try:
        upstream_request = client.build_request(
            request.method, url, headers=_forward_headers(request),
            content=body if body else None,
        )
        upstream = await client.send(upstream_request, stream=True)
    except httpx.HTTPError as exc:
        await client.aclose()
        raise RuntimeError(f"Computer Gateway 上游不可达：{exc}") from exc
    response_headers = {
        key: value for key, value in upstream.headers.items()
        if key.lower() not in _HOP_BY_HOP
    }
    media_type = upstream.headers.get("content-type") or ""
    if html_prefix and "text/html" in media_type.lower() and upstream.status_code < 400:
        raw = await upstream.aread()
        await upstream.aclose()
        await client.aclose()
        charset = "utf-8"
        if "charset=" in media_type.lower():
            charset = media_type.lower().split("charset=", 1)[1].split(";")[0].strip() or "utf-8"
        text = raw.decode(charset, errors="replace")
        for attr in ('="/vnc/', "='/vnc/"):
            quote = attr[0]
            text = text.replace(attr, f'{quote}{html_prefix}/vnc/')
        # httpx 已解压响应体，重写后必须去掉编码/长度头，交给 Response 重新计算
        for header in ("content-encoding", "content-length", "transfer-encoding"):
            response_headers.pop(header, None)
        return Response(
            content=text, status_code=upstream.status_code,
            headers=response_headers, media_type=media_type,
        )

    async def _body():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(
        _body(), status_code=upstream.status_code,
        headers=response_headers,
        media_type=upstream.headers.get("content-type"),
    )


async def bridge_ws(websocket: WebSocket, sandbox_id: int, path: str) -> None:
    """平台 WebSocket <-> Runner Gateway <-> AIO（VNC / Terminal）。"""
    try:
        upstream = await websockets.connect(
            aio_ws_url(sandbox_id, path),
            open_timeout=15,
            ping_interval=None,
            max_size=None,
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("Computer Gateway WebSocket 上游失败：%s", exc)
        await websocket.close(code=1011)
        return
    await websocket.accept()

    async def client_to_upstream() -> None:
        try:
            while True:
                message = await websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    break
                if message.get("text") is not None:
                    await upstream.send(message["text"])
                elif message.get("bytes") is not None:
                    await upstream.send(message["bytes"])
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            try:
                await upstream.close()
            except Exception:  # noqa: BLE001
                pass

    async def upstream_to_client() -> None:
        try:
            async for message in upstream:
                if isinstance(message, bytes):
                    await websocket.send_bytes(message)
                else:
                    await websocket.send_text(message)
        except Exception:  # noqa: BLE001
            pass
        finally:
            try:
                await websocket.close()
            except Exception:  # noqa: BLE001
                pass

    import asyncio

    await asyncio.gather(client_to_upstream(), upstream_to_client(),
                         return_exceptions=True)
