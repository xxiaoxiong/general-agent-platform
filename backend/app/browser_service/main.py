"""browser-service HTTP / WebSocket 入口（仅内部网络，不映射宿主机端口）。

Runner Gateway → 容器内 API（全部要求 ``Authorization: Bearer <按 Sandbox 派生的内部令牌>``）：
- POST   /sessions                      创建 Preview / Agent 会话
- GET    /sessions/{id}                 查询会话（Tab / URL / 控制权）
- DELETE /sessions/{id}                 关闭会话
- POST   /sessions/{id}/snapshot        获取 DOM / Accessibility Snapshot
- POST   /sessions/{id}/control         同步控制权（用户接管 / 交还 / Run 结束释放）
- POST   /sessions/{id}/actions         执行语义化动作（含结果验证）
- GET    /sessions/{id}/tabs            获取 Tab 列表
- POST   /sessions/{id}/tabs            新建 / 切换 / 关闭 Tab
- POST   /sessions/{id}/screenshot      截图（PNG 字节）
- POST   /sessions/{id}/upload          上传授权文件
- GET    /sessions/{id}/downloads       下载记录
- GET    /sessions/{id}/downloads/{did} 下载文件字节
- WS     /sessions/{id}/stream          画面帧与用户输入
"""
from __future__ import annotations

import json
import logging
import re
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect

from .manager import (
    BrowserCapacityError, BrowserControlConflict, BrowserDisabledError, BrowserManager,
    BrowserNavigationError, BrowserPolicyBlocked, BrowserSessionClosedError,
    BrowserStaleRef,
)

logger = logging.getLogger("browser_service")
manager = BrowserManager()

_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await manager.start()
    try:
        yield
    finally:
        await manager.stop()


app = FastAPI(title="Built-in Browser Service", lifespan=lifespan)


def _credential(raw: str) -> str:
    value = (raw or "").strip()
    if value.lower().startswith("bearer "):
        return value[7:].strip()
    return value


def _authorized(raw: str) -> bool:
    """接受 ``Bearer <token>`` 头或裸 token（WebSocket 查询参数）。"""
    token = manager.token
    candidate = _credential(raw)
    return bool(token and candidate and secrets.compare_digest(candidate, token))


def _require_http_auth(request: Request) -> None:
    if not _authorized(request.headers.get("authorization") or ""):
        raise HTTPException(status_code=401, detail="内部服务令牌无效")


async def _json_body(request: Request) -> dict:
    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="请求体必须为 JSON") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求体必须为 JSON 对象")
    return payload


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, BrowserDisabledError):
        return HTTPException(status_code=503, detail=str(exc))
    if isinstance(exc, BrowserCapacityError):
        return HTTPException(status_code=429, detail=str(exc))
    if isinstance(exc, BrowserControlConflict):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, BrowserPolicyBlocked):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, BrowserStaleRef):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, BrowserSessionClosedError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, BrowserNavigationError):
        return HTTPException(status_code=502, detail=str(exc))
    return HTTPException(status_code=500, detail=f"浏览器服务内部错误：{exc}")


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "service": "browser-service",
        "enabled": bool(manager.token),
        **manager.stats(),
    }


@app.post("/sessions")
async def create_session(request: Request):
    _require_http_auth(request)
    payload = await _json_body(request)
    session_id = str(payload.get("session_id") or "").strip()
    url = str(payload.get("url") or "").strip()
    mode = str(payload.get("mode") or "preview").strip().lower()
    if not _SESSION_ID_RE.match(session_id):
        raise HTTPException(status_code=400, detail="session_id 不合法")
    if url and not url.lower().startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="url 必须为 HTTP(S) 地址")
    viewport = payload.get("viewport") or {}
    if not isinstance(viewport, dict):
        viewport = {}
    try:
        width = int(viewport.get("width") or 0)
        height = int(viewport.get("height") or 0)
    except (TypeError, ValueError):
        width, height = 0, 0
    try:
        session = await manager.create_session(
            session_id, url, width=width, height=height, mode=mode,
            allowed_origins=payload.get("allowed_origins") or [],
            persistent=bool(payload.get("persistent")),
            ttl_seconds=int(payload.get("ttl_seconds") or 0),
        )
    except (BrowserDisabledError, BrowserCapacityError, BrowserNavigationError,
            BrowserPolicyBlocked) as exc:
        raise _http_error(exc) from exc
    except Exception as exc:  # noqa: BLE001 未预期异常记录日志并返回可读错误
        logger.exception("创建浏览器会话失败 session=%s", session_id)
        raise HTTPException(status_code=500, detail=f"浏览器会话创建失败：{exc}") from exc
    active = session.tabs.get(session.active_tab_id)
    return {
        "id": session.id,
        "mode": session.mode,
        "url": active.url if active else session.url,
        "title": active.title if active else "",
        "tab_id": session.active_tab_id,
        "viewport": session.viewport,
    }


@app.get("/sessions/{session_id}")
async def get_session(session_id: str, request: Request):
    _require_http_auth(request)
    session = manager.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="浏览器会话不存在或已结束")
    return manager.session_info(session)


@app.delete("/sessions/{session_id}")
async def delete_session(session_id: str, request: Request):
    _require_http_auth(request)
    await manager.close_session(session_id)
    return {"status": "closed", "id": session_id}


@app.post("/sessions/{session_id}/control")
async def sync_control(session_id: str, request: Request):
    """同步控制权：Backend 的数据库租约是权威记录。

    用户点击“交还”后必须显式通知本服务，否则进程内状态会一直停留在
    user，Agent 的所有动作都会以“用户正在接管浏览器”被拒绝。
    """
    _require_http_auth(request)
    session = manager.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="浏览器会话不存在或已结束")
    payload = await _json_body(request)
    try:
        version = int(payload.get("control_lease_version") or 0)
    except (TypeError, ValueError):
        version = 0
    try:
        return manager.set_control(
            session,
            owner=str(payload.get("control_owner") or "none"),
            version=version,
        )
    except Exception as exc:  # noqa: BLE001
        raise _http_error(exc) from exc


@app.post("/sessions/{session_id}/viewport")
async def resize_viewport(session_id: str, request: Request):
    """调整会话视口：browser_open 复用会话时用于切换桌面/移动视口。"""
    _require_http_auth(request)
    session = manager.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="浏览器会话不存在或已结束")
    payload = await _json_body(request)
    try:
        width = int(payload.get("width") or 0)
        height = int(payload.get("height") or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="width / height 必须为整数") from None
    if width <= 0 or height <= 0:
        raise HTTPException(status_code=400, detail="width / height 必须大于 0")
    try:
        return await manager.resize(session, width, height)
    except Exception as exc:  # noqa: BLE001
        raise _http_error(exc) from exc


@app.post("/sessions/{session_id}/console")
async def console_entries(session_id: str, request: Request):
    """读取控制台消息与未捕获异常（只读）：诊断“点击无反应/脚本未生效”。"""
    _require_http_auth(request)
    session = manager.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="浏览器会话不存在或已结束")
    payload = await _json_body(request)
    return manager.console(
        session,
        tab_id=str(payload.get("tab_id") or ""),
        limit=int(payload.get("limit") or 100),
    )


@app.post("/sessions/{session_id}/dialog-response")
async def queue_dialog_response(session_id: str, request: Request):
    """预置下一次原生 dialog 的响应（prompt 输入文本 / 取消确认）。"""
    _require_http_auth(request)
    session = manager.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="浏览器会话不存在或已结束")
    payload = await _json_body(request)
    action = str(payload.get("action") or "accept").lower()
    if action not in ("accept", "dismiss"):
        raise HTTPException(status_code=400, detail="action 只能是 accept / dismiss")
    return manager.queue_dialog_response(
        session, action=action, prompt_text=str(payload.get("prompt_text") or ""),
    )


@app.post("/sessions/{session_id}/snapshot")
async def snapshot(session_id: str, request: Request):
    _require_http_auth(request)
    session = manager.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="浏览器会话不存在或已结束")
    payload = await _json_body(request)
    try:
        return await manager.snapshot(session, str(payload.get("tab_id") or ""))
    except Exception as exc:  # noqa: BLE001
        raise _http_error(exc) from exc


@app.post("/sessions/{session_id}/search-results")
async def search_results(session_id: str, request: Request):
    _require_http_auth(request)
    session = manager.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="浏览器会话不存在或已结束")
    payload = await _json_body(request)
    try:
        return await manager.search_results(
            session,
            tab_id=str(payload.get("tab_id") or ""),
            wait_ms=int(payload.get("wait_ms") or 6000),
        )
    except Exception as exc:  # noqa: BLE001
        raise _http_error(exc) from exc


@app.post("/sessions/{session_id}/actions")
async def perform_action(session_id: str, request: Request):
    _require_http_auth(request)
    session = manager.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="浏览器会话不存在或已结束")
    payload = await _json_body(request)
    action = str(payload.get("action") or "")
    if not action:
        raise HTTPException(status_code=400, detail="缺少 action")
    try:
        return await manager.perform_action(session, payload)
    except Exception as exc:  # noqa: BLE001
        raise _http_error(exc) from exc


@app.get("/sessions/{session_id}/tabs")
async def list_tabs(session_id: str, request: Request):
    _require_http_auth(request)
    session = manager.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="浏览器会话不存在或已结束")
    return manager.list_tabs(session)


@app.post("/sessions/{session_id}/tabs")
async def tab_action(session_id: str, request: Request):
    _require_http_auth(request)
    session = manager.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="浏览器会话不存在或已结束")
    payload = await _json_body(request)
    try:
        return await manager.tab_action(session, payload)
    except Exception as exc:  # noqa: BLE001
        raise _http_error(exc) from exc


@app.post("/sessions/{session_id}/screenshot")
async def screenshot(session_id: str, request: Request):
    _require_http_auth(request)
    session = manager.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="浏览器会话不存在或已结束")
    payload = await _json_body(request)
    try:
        data = await manager.screenshot(
            session, tab_id=str(payload.get("tab_id") or ""),
            full_page=bool(payload.get("full_page")),
        )
    except Exception as exc:  # noqa: BLE001
        raise _http_error(exc) from exc
    return Response(content=data, media_type="image/png")


@app.post("/sessions/{session_id}/upload")
async def upload(session_id: str, request: Request):
    _require_http_auth(request)
    session = manager.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="浏览器会话不存在或已结束")
    payload = await _json_body(request)
    try:
        return await manager.upload(session, payload)
    except Exception as exc:  # noqa: BLE001
        raise _http_error(exc) from exc


@app.get("/sessions/{session_id}/downloads")
async def downloads(session_id: str, request: Request):
    _require_http_auth(request)
    session = manager.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="浏览器会话不存在或已结束")
    return manager.list_downloads(session)


@app.get("/sessions/{session_id}/downloads/{download_id}")
async def download_file(session_id: str, download_id: str, request: Request):
    _require_http_auth(request)
    session = manager.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="浏览器会话不存在或已结束")
    try:
        data, meta = manager.read_download(session, download_id)
    except Exception as exc:  # noqa: BLE001
        raise _http_error(exc) from exc
    headers = {"X-Download-Filename": meta.get("filename") or "download.bin"}
    return Response(content=data, media_type=meta.get("mime") or "application/octet-stream",
                    headers=headers)


@app.websocket("/sessions/{session_id}/stream")
async def stream_session(websocket: WebSocket, session_id: str):
    raw_token = (
        websocket.query_params.get("token")
        or websocket.headers.get("authorization")
        or ""
    )
    if not _authorized(raw_token):
        await websocket.close(code=4403)
        return
    session = manager.get(session_id)
    if session is None:
        await websocket.close(code=4404)
        return
    await websocket.accept()
    await manager.attach(session, websocket)
    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                break
            text = message.get("text")
            if not text:
                continue
            try:
                payload = json.loads(text)
            except ValueError:
                continue
            if isinstance(payload, dict):
                await manager.handle_input(session, payload, websocket)
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001 连接异常仅记录，不阻塞其他会话
        logger.info("浏览器会话 WebSocket 异常 session=%s", session_id, exc_info=True)
    finally:
        await manager.detach(session, websocket)
