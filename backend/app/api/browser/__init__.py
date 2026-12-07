"""Browser Automation API（/api/v2/browser）。

- 普通 Agent 对话无需 Project / Workspace 即可创建公网浏览器会话；
- 控制台通过 WebSocket 实时观看同一浏览器，并在需要登录 / MFA / CAPTCHA 时接管；
- viewer 只能观看，operator 才能接管与控制；
- 前端断开只断画面连接，不关闭会话、不释放 Agent 控制权。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime
from typing import Literal, Optional
from urllib.parse import quote

import websockets
from fastapi import APIRouter, Depends, HTTPException, Query, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.database import AsyncSessionLocal, get_db
from app.models.agent import AgentRun, AgentSession
from app.models.browser import BrowserDownload, BrowserSession
from app.models.user import User
from app.services.browser import browser_client, control_lease, session_service
from app.services.browser.tokens import create_stream_token, decode_stream_token

logger = logging.getLogger("ai_plat.browser.api")

router = APIRouter(prefix="/browser", tags=["browser-automation-v2"])


class BrowserSessionCreate(BaseModel):
    run_id: Optional[str] = None
    conversation_id: Optional[int] = None
    url: str = Field(default="", max_length=4096)
    viewport_width: int = Field(default=0, ge=0, le=4096)
    viewport_height: int = Field(default=0, ge=0, le=4096)
    ttl_seconds: int = Field(default=0, ge=0, le=86400)
    keep_open: bool = False


class BrowserControlIn(BaseModel):
    action: Literal["takeover", "release"]
    lease_version: int = Field(default=0, ge=0)


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, session_service.BrowserSessionError):
        return HTTPException(status_code=exc.status_code, detail=str(exc))
    if isinstance(exc, browser_client.BrowserServiceUnavailable):
        return HTTPException(status_code=503, detail=str(exc))
    if isinstance(exc, browser_client.BrowserServiceError):
        return HTTPException(status_code=exc.status_code, detail=str(exc))
    return HTTPException(status_code=500, detail=f"浏览器请求失败：{exc}")


async def _resolve_run_context(
    db: AsyncSession, user: User, body: BrowserSessionCreate,
) -> dict:
    """从 Run / 会话推导作用域（不接受前端指定 user/project）。"""
    agent_id = None
    thread_id = None
    run_id = body.run_id
    conversation_id = body.conversation_id
    project_id = None
    if run_id:
        # agent_runs 含大 JSON 列：只投影窄列，避免 sort buffer / 大字段加载
        row = (await db.execute(
            select(AgentRun.id, AgentRun.agent_id, AgentRun.session_id,
                   AgentRun.user_id, AgentRun.thread_id)
            .where(AgentRun.id == run_id)
        )).first()
        if row is None or int(row[3]) != int(user.id):
            raise HTTPException(status_code=404, detail="运行不存在")
        agent_id = int(row[1]) if row[1] else None
        conversation_id = int(row[2]) if row[2] else conversation_id
        thread_id = str(row[4] or "") or None
    if conversation_id:
        session_row = (await db.execute(
            select(AgentSession.id, AgentSession.project_id, AgentSession.user_id)
            .where(AgentSession.id == int(conversation_id))
        )).first()
        if session_row is None or int(session_row[2]) != int(user.id):
            raise HTTPException(status_code=404, detail="会话不存在")
        project_id = int(session_row[1]) if session_row[1] else None
    return {
        "run_id": run_id,
        "thread_id": thread_id,
        "agent_id": agent_id,
        "conversation_id": conversation_id,
        "project_id": project_id,
    }


@router.post("/sessions")
async def create_browser_session(
    body: BrowserSessionCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not settings.BROWSER_AGENT_ENABLED:
        raise HTTPException(status_code=403, detail="Agent 浏览器能力未启用（BROWSER_AGENT_ENABLED=false）")
    if not browser_client.browser_available():
        raise HTTPException(
            status_code=503,
            detail="Computer 浏览器不可用：请启动项目 Computer 并确认 Runner Gateway 正常",
        )
    scope = await _resolve_run_context(db, current_user, body)
    try:
        row = await session_service.create_session(
            db,
            user_id=current_user.id,
            agent_id=scope["agent_id"],
            run_id=scope["run_id"],
            thread_id=scope["thread_id"],
            chat_session_id=scope["conversation_id"],
            project_id=scope["project_id"],
            mode="agent",
            url=body.url,
            viewport={
                "width": body.viewport_width,
                "height": body.viewport_height,
            },
            ttl_seconds=body.ttl_seconds,
            keep_open=body.keep_open,
        )
        view = await session_service.session_view(db, row)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _http(exc) from exc
    token = create_stream_token(row.id, current_user.id, int(settings.BROWSER_SESSION_TTL))
    view["token"] = token
    view["ws_url"] = f"/api/v2/browser/sessions/{row.id}/stream?token={quote(token)}"
    return view


@router.get("/sessions")
async def list_browser_sessions(
    run_id: str = Query("", max_length=80),
    conversation_id: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return {"sessions": await session_service.list_user_sessions(
        db, current_user.id, run_id=run_id,
        chat_session_id=conversation_id or None,
    )}


@router.get("/sessions/{session_id}")
async def get_browser_session(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        row = await session_service.get_session(db, session_id)
        await session_service.authorize_user(db, row, current_user, min_role="viewer")
        return await session_service.session_view(db, row)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc) from exc


@router.delete("/sessions/{session_id}")
async def close_browser_session(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        row = await session_service.get_session(db, session_id)
        await session_service.authorize_user(db, row, current_user, min_role="operator")
        await session_service.close_session(db, row)
        return {"status": "closed", "session_id": session_id}
    except Exception as exc:  # noqa: BLE001
        raise _http(exc) from exc


@router.post("/sessions/{session_id}/stream-token")
async def create_stream_token_endpoint(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """为已存在会话签发短期 WebSocket 令牌（页面刷新 / 重新连接）。"""
    try:
        row = await session_service.get_session(db, session_id)
        await session_service.authorize_user(db, row, current_user, min_role="viewer")
    except Exception as exc:  # noqa: BLE001
        raise _http(exc) from exc
    if row.status in ("closed", "expired", "failed"):
        raise HTTPException(status_code=410, detail="浏览器会话已结束")
    token = create_stream_token(row.id, current_user.id, int(settings.BROWSER_SESSION_TTL))
    return {
        "session_id": row.id,
        "token": token,
        "ws_url": f"/api/v2/browser/sessions/{row.id}/stream?token={quote(token)}",
    }


@router.post("/sessions/{session_id}/control")
async def control_browser_session(
    session_id: str,
    body: BrowserControlIn,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        row = await session_service.get_session(db, session_id)
        if body.action == "takeover":
            return await session_service.user_takeover(db, row, current_user)
        return await session_service.user_release(
            db, row, current_user, lease_version=body.lease_version,
        )
    except Exception as exc:  # noqa: BLE001
        raise _http(exc) from exc


@router.post("/sessions/{session_id}/tabs/{tab_id}/activate")
async def activate_tab(
    session_id: str,
    tab_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        row = await session_service.get_session(db, session_id)
        await session_service.authorize_user(db, row, current_user, min_role="operator")
        if (row.control_owner or "none") != "user":
            raise HTTPException(status_code=409, detail="当前不是用户控制状态，请先接管浏览器")
        data = await browser_client.tab_action(row.id, {
            "action": "switch",
            "tab_id": tab_id,
            "expected_lease_version": int(row.control_lease_version or 0),
        })
        row.active_tab_id = str(data.get("active_tab_id") or row.active_tab_id or "")
        await db.commit()
        return {"active_tab_id": row.active_tab_id, "tabs": data.get("tabs") or []}
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _http(exc) from exc


@router.get("/sessions/{session_id}/downloads")
async def list_downloads(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        row = await session_service.get_session(db, session_id)
        await session_service.authorize_user(db, row, current_user, min_role="viewer")
    except Exception as exc:  # noqa: BLE001
        raise _http(exc) from exc
    rows = (await db.execute(
        select(BrowserDownload)
        .where(BrowserDownload.session_id == session_id)
        .order_by(BrowserDownload.created_at.desc())
        .limit(100)
    )).scalars().all()
    return {
        "downloads": [
            {
                "id": item.id, "filename": item.filename, "size": item.size,
                "mime": item.mime, "sha256": item.sha256, "path": item.storage_path,
                "download_url": f"/api/v2/browser/sessions/{session_id}/downloads/{item.id}",
                "created_at": item.created_at.isoformat() if item.created_at else None,
            }
            for item in rows
        ]
    }


@router.get("/sessions/{session_id}/downloads/{download_id}")
async def download_file(
    session_id: str,
    download_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        row = await session_service.get_session(db, session_id)
        await session_service.authorize_user(db, row, current_user, min_role="viewer")
    except Exception as exc:  # noqa: BLE001
        raise _http(exc) from exc
    item = await db.get(BrowserDownload, int(download_id))
    if item is None or item.session_id != session_id:
        raise HTTPException(status_code=404, detail="下载文件不存在")
    relative = item.storage_path or ""
    if not relative.startswith("browser-downloads/") or ".." in relative.split("/"):
        raise HTTPException(status_code=404, detail="下载文件不存在")
    data = b""
    if row.project_id and settings.SANDBOX_ENABLED:
        from app.services.sandbox import agent_client
        from app.services.tools.sandbox_tools import resolve_sandbox

        try:
            ref = await resolve_sandbox(
                int(row.project_id), user_id=current_user.id,
                min_role="viewer", wait_seconds=10.0,
            )
            payload = await agent_client.read_raw(ref.sandbox_id, f"/workspace/{relative}")
            import base64 as _b64

            data = _b64.b64decode(str(payload.get("content_b64") or ""))
        except Exception as exc:  # noqa: BLE001
            logger.info("读取 Sandbox 下载文件失败 session=%s: %s", session_id, exc)
            raise HTTPException(status_code=502, detail="读取下载文件失败") from exc
    else:
        from app.services.browser.artifacts import session_workspace_root

        root = session_workspace_root(
            int(row.user_id), row.agent_id, row.chat_session_id,
        )
        target = os.path.realpath(os.path.join(root, relative))
        if not target.startswith(os.path.realpath(root) + os.sep) or not os.path.isfile(target):
            raise HTTPException(status_code=404, detail="下载文件已清理")
        with open(target, "rb") as handle:
            data = handle.read(settings.BROWSER_MAX_DOWNLOAD_MB * 1024 * 1024 + 1)
    return Response(
        content=data,
        media_type=item.mime or "application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{item.filename}"'},
    )


# ── WebSocket：画面帧 / 用户输入（沿用平台鉴权 + 控制租约）──────────────────

class _ControlCache:
    """前端输入的控制权缓存：低频刷新，避免鼠标事件每条都查库。"""

    def __init__(self, session_id: str, role: str) -> None:
        self.session_id = session_id
        self.role = role
        self.owner = "none"
        self.version = 0
        self.status = "ready"
        self.checked_at = 0.0

    async def refresh(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self.checked_at < 1.5:
            return
        self.checked_at = now
        async with AsyncSessionLocal() as db:
            row = await db.get(BrowserSession, self.session_id)
            if row is None:
                self.status = "closed"
                return
            self.status = row.status
            if (row.connection_status or "") in ("generation_changed", "runtime_lost"):
                # Computer Generation 已变化 / 容器停止唤醒：旧画面不得继续接收输入
                self.status = "expired"
            self.owner = row.control_owner or "none"
            self.version = int(row.control_lease_version or 0)
            if self.owner == "user":
                # 用户持续操作时续期租约：否则 180 秒后 Agent 可按“过期可获取”
                # 抢回控制权，用户输入被拒绝并反复争夺控制权。
                expires = row.control_lease_expires_at
                if expires is None or (expires - datetime.utcnow()).total_seconds() < 60:
                    await control_lease.touch(db, self.session_id, owner="user")


@router.websocket("/sessions/{session_id}/stream")
async def stream_browser_session(websocket: WebSocket, session_id: str):
    token = websocket.query_params.get("token") or ""
    payload = decode_stream_token(token)
    if payload is None or str(payload.get("sid") or "") != session_id:
        await websocket.close(code=4403)
        return
    try:
        user_id = int(payload.get("sub") or 0)
    except (TypeError, ValueError):
        await websocket.close(code=4403)
        return
    role = ""
    async with AsyncSessionLocal() as db:
        user = await db.get(User, user_id)
        row = await db.get(BrowserSession, session_id)
        if user is None or not bool(user.is_active) or row is None:
            await websocket.close(code=4403)
            return
        try:
            role = await session_service.authorize_user(db, row, user, min_role="viewer")
        except Exception:  # noqa: BLE001 鉴权异常一律拒绝连接
            await websocket.close(code=4403)
            return
        if row.status in ("closed", "expired", "failed"):
            await websocket.close(code=4404)
            return
        if (row.connection_status or "") in ("generation_changed", "runtime_lost"):
            # Generation 变化 / 容器停止唤醒后旧 BrowserSession 必须失效（任务书 §7.1）
            await websocket.close(code=4409)
            return
    if not browser_client.browser_available():
        await websocket.close(code=1011)
        return
    sandbox_id = int(getattr(row, "sandbox_id", 0) or 0)
    if not sandbox_id:
        await websocket.close(code=4409)
        return
    upstream_base = (
        (settings.SANDBOX_RUNNER_CONTROL_URL or "").strip().rstrip("/")
        .replace("http://", "ws://").replace("https://", "wss://")
    )
    upstream_url = (
        f"{upstream_base}/gateway/sandboxes/{sandbox_id}/browser"
        f"/sessions/{session_id}/stream"
    )
    upstream_headers = {"X-Runner-Token": settings.SANDBOX_RUNNER_TOKEN}
    try:
        upstream = await websockets.connect(
            upstream_url,
            additional_headers=upstream_headers,
            open_timeout=15, ping_interval=20, max_size=None,
        )
    except Exception as exc:  # noqa: BLE001 浏览器服务不可达
        logger.info("浏览器上游连接失败 session=%s: %s", session_id, exc)
        await websocket.close(code=1011)
        return

    await websocket.accept()
    control = _ControlCache(session_id, role)
    # 画面下行合并：始终只保留最新一帧，慢链路/慢客户端不会让旧帧排队；
    # 所有下行文本与二进制帧共用一把发送锁，避免并发写同一 ASGI WebSocket。
    send_lock = asyncio.Lock()
    latest_frame = {"frame": None, "meta": None}
    latest_meta = {"text": None}
    frame_event = asyncio.Event()

    async def send_client_text(text: str) -> None:
        async with send_lock:
            await websocket.send_text(text)

    async def frame_sender() -> None:
        while True:
            await frame_event.wait()
            frame_event.clear()
            frame = latest_frame["frame"]
            meta = latest_frame["meta"]
            latest_frame["frame"] = None
            latest_frame["meta"] = None
            if frame is None:
                continue
            async with send_lock:
                if meta is not None:
                    await websocket.send_text(meta)
                try:
                    await asyncio.wait_for(websocket.send_bytes(frame), timeout=5.0)
                except asyncio.TimeoutError:
                    # 单帧 5s 仍未发出：链路已不可用，主动断开由前端重连
                    await websocket.close(code=1013)
                    return

    async def client_to_upstream() -> None:
        try:
            while True:
                message = await websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    break
                if message.get("bytes") is not None:
                    # 用户只发送控制指令（JSON 文本），二进制帧不允许上行
                    continue
                text = message.get("text")
                if not text:
                    continue
                try:
                    data = json.loads(text)
                except ValueError:
                    continue
                if not isinstance(data, dict):
                    continue
                kind = str(data.get("type") or "")
                # resize 与观看质量上报不属于用户操作，不触发控制权变更
                if kind and kind not in ("resize", "stream_stats"):
                    await control.refresh(force=(kind != "mouse"))
                    if control.status in ("closed", "expired", "failed"):
                        await send_client_text(json.dumps({
                            "type": "error", "message": "浏览器会话已结束",
                        }, ensure_ascii=False))
                        break
                    if control.role == "viewer":
                        await send_client_text(json.dumps({
                            "type": "error",
                            "message": "当前为观看模式，接管浏览器后才能操作",
                        }, ensure_ascii=False))
                        continue
                    if control.owner != "user":
                        # 用户主动点击 / 滚轮 / 键盘输入视为接管意图：直接切换控制权，
                        # 不再要求先点工具栏按钮。单纯鼠标移动不触发接管。
                        intentional = (
                            kind != "mouse"
                            or str(data.get("action") or "") in ("down", "wheel")
                        )
                        if not intentional:
                            continue
                        try:
                            async with AsyncSessionLocal() as db:
                                current_user = await db.get(User, user_id)
                                current_row = await db.get(BrowserSession, session_id)
                                if current_user is None or current_row is None:
                                    raise session_service.BrowserSessionError("浏览器会话不存在")
                                await session_service.user_takeover(
                                    db, current_row, current_user,
                                )
                        except Exception as exc:  # noqa: BLE001 接管失败必须告知用户
                            await send_client_text(json.dumps({
                                "type": "error",
                                "message": str(exc) or "接管浏览器失败",
                            }, ensure_ascii=False))
                            continue
                        await control.refresh(force=True)
                        await send_client_text(json.dumps({
                            "type": "control", "control_owner": "user",
                            "lease_version": control.version,
                            "reason": "auto_takeover",
                        }, ensure_ascii=False))
                    data["control_owner"] = "user"
                    data["lease_version"] = control.version
                await upstream.send(json.dumps(data, ensure_ascii=False))
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            try:
                await upstream.close()
            except Exception:  # noqa: BLE001 上游可能已关闭
                pass

    async def upstream_to_client() -> None:
        sender = asyncio.create_task(frame_sender())
        try:
            async for message in upstream:
                if isinstance(message, bytes):
                    # 只保留最新一帧；读循环不被慢客户端阻塞，旧帧直接丢弃
                    latest_frame["frame"] = message
                    latest_frame["meta"] = latest_meta["text"]
                    latest_meta["text"] = None
                    frame_event.set()
                    continue
                try:
                    parsed = json.loads(message)
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict) and parsed.get("type") == "frame":
                    # 与最新二进制帧配对；被丢弃帧的旧元数据不会累积成假帧龄
                    latest_meta["text"] = message
                else:
                    await send_client_text(message)
        except Exception:  # noqa: BLE001 连接关闭属正常路径
            pass
        finally:
            sender.cancel()
            try:
                await sender
            except BaseException:  # noqa: BLE001 发送任务可能已因断连失败
                pass
            try:
                await websocket.close()
            except Exception:  # noqa: BLE001 客户端可能已断开
                pass

    await asyncio.gather(client_to_upstream(), upstream_to_client(),
                         return_exceptions=True)
