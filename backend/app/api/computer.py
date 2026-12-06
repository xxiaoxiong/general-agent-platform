"""Persistent Computer Runtime API（/api/v2/computer）。

用户侧只访问平台 API：Computer 状态、能力、命令、文件、浏览器/桌面状态、
访问票据、控制权和受控 Gateway；容器内部端口（CDP / aiod / VNC）不直接暴露。
"""
from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request, WebSocket
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import AsyncSessionLocal, get_db
from app.models.user import User
from app.services.computer_gateway import access_ticket, control_lease, policy, websocket_proxy
from app.services.computer_gateway.policy import (
    ComputerGatewayError, ComputerTicketInvalid,
)
from app.services.computer_runtime import get_computer_facade
from app.services.computer_runtime.exceptions import ComputerRuntimeError
from app.services.sandbox import acl

logger = logging.getLogger("ai_plat.api.computer")

router = APIRouter(prefix="/computer", tags=["computer-runtime-v2"])
facade = get_computer_facade


# ── 统一错误响应 ─────────────────────────────────────────────────────────
def _error_response(exc: Exception):
    from fastapi.responses import JSONResponse

    status = int(getattr(exc, "status_code", 400) or 400)
    code = str(getattr(exc, "code", "computer_error"))
    return JSONResponse(status_code=status, content={"code": code, "message": str(exc)})


# ── 请求体 ───────────────────────────────────────────────────────────────
class CommandRequest(BaseModel):
    command: str = Field(min_length=1, max_length=20000)
    working_directory: str = Field(default="/workspace", max_length=512)
    timeout_seconds: int = Field(default=600, ge=1, le=3600)
    wait_seconds: float = Field(default=30.0, ge=0, le=300)


class FileReadRequest(BaseModel):
    path: str = Field(min_length=1, max_length=1024)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=2000, ge=1, le=20000)


class FileWriteRequest(BaseModel):
    path: str = Field(min_length=1, max_length=1024)
    content: str = ""
    encoding: str = Field(default="utf-8", max_length=32)


class FileListRequest(BaseModel):
    path: str = Field(default="/workspace", max_length=1024)


class TicketRequest(BaseModel):
    purpose: str = Field(default="desktop", max_length=24)
    ttl_seconds: int = Field(default=0, ge=0, le=600)


class ControlRequest(BaseModel):
    lease_token: int = Field(default=0, ge=0)
    ttl_seconds: int = Field(default=0, ge=0, le=3600)


class DesktopActionRequest(BaseModel):
    action: str = Field(pattern="^(click|double_click|move|type|key|scroll)$")
    x: int | None = Field(default=None, ge=0, le=10000)
    y: int | None = Field(default=None, ge=0, le=10000)
    button: int = Field(default=1, ge=1, le=3)
    text: str = Field(default="", max_length=2000)
    key: str = Field(default="", max_length=40)
    amount: int = Field(default=3, ge=1, le=20)
    direction: str = Field(default="down", pattern="^(up|down)$")


# ── 状态与能力 ───────────────────────────────────────────────────────────
@router.get("/workspaces/{workspace_id}")
async def computer_snapshot(
    workspace_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await acl.require_workspace_access(db, workspace_id, current_user, "viewer")
    try:
        snapshot = await facade().snapshot(db, workspace_id)
        control = await control_lease.status(db, workspace_id)
        return {**snapshot.to_dict(), "control": control}
    except (ComputerRuntimeError, ComputerGatewayError) as exc:
        return _error_response(exc)


@router.post("/workspaces/{workspace_id}/probe")
async def probe_capabilities(
    workspace_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await acl.require_workspace_access(db, workspace_id, current_user, "operator")
    try:
        snapshot = await facade().probe(db, workspace_id)
        await db.commit()
        return snapshot
    except (ComputerRuntimeError, ComputerGatewayError) as exc:
        return _error_response(exc)


# ── 命令 / 文件（Facade 路由到当前 Workspace）────────────────────────────
async def _acquire_computer_write(
    db: AsyncSession, workspace_id: int, user_id: int, *, ttl_seconds: int = 0,
) -> int:
    """Computer API 的写操作遵守 Workspace 写租约（§9.2）。"""
    from app.services.sandbox.write_lease import acquire_write_lease

    token = await acquire_write_lease(
        db, workspace_id, f"computer-api:{int(user_id)}",
        ttl_seconds=max(120, int(ttl_seconds or 0)),
        user_id=int(user_id),
    )
    if token is None:
        raise ComputerRuntimeError(
            "Workspace 写租约被其他运行占用，请稍后重试或等待租约过期"
        )
    await db.commit()
    return int(token)


async def _audit(
    db: AsyncSession, event_type: str, workspace_id: int, user_id: int,
    payload: dict | None = None,
) -> None:
    """Computer 操作审计（§9.1 #10）；审计失败不改变业务结果。"""
    from app.services.sandbox.common import emit_event

    try:
        await emit_event(
            db, event_type, workspace_id=workspace_id, user_id=user_id,
            payload=payload or {},
        )
        await db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.info("Computer 审计事件写入失败（%s）：%s", event_type, exc)


async def _release_computer_write(
    workspace_id: int, user_id: int, token: int,
) -> None:
    """独立会话释放写租约；失败只记录，不覆盖业务响应。"""
    from app.services.sandbox.write_lease import release_write_lease

    try:
        async with AsyncSessionLocal() as session:
            await release_write_lease(
                session, workspace_id, f"computer-api:{int(user_id)}", token)
            await session.commit()
    except Exception as exc:  # noqa: BLE001
        logger.info("释放 Computer 写租约失败：%s", exc)


@router.post("/workspaces/{workspace_id}/commands")
async def run_command(
    workspace_id: int,
    body: CommandRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await acl.require_workspace_access(db, workspace_id, current_user, "operator")
    token = 0
    result = None
    try:
        token = await _acquire_computer_write(
            db, workspace_id, current_user.id,
            ttl_seconds=body.timeout_seconds + 60,
        )
        result = await facade().run_command(
            db, workspace_id, body.command,
            working_directory=body.working_directory,
            timeout_seconds=body.timeout_seconds,
            wait_seconds=body.wait_seconds,
        )
        from app.services.agent_runtime.events import redact_secrets

        await _audit(db, "computer.command.executed", workspace_id, current_user.id, {
            "command": str(redact_secrets(body.command))[:1000],
            "working_directory": body.working_directory,
            "status": result.status,
            "exit_code": result.exit_code,
        })
        return result.to_dict()
    except (ComputerRuntimeError, ComputerGatewayError) as exc:
        return _error_response(exc)
    finally:
        # 同步完成/失败立即释放；异步 running 保留租约，等待 TTL 或后续命令续租
        if token and (result is None or result.status != "running"):
            await _release_computer_write(
                workspace_id, current_user.id, token)


@router.post("/workspaces/{workspace_id}/files/read")
async def read_file(
    workspace_id: int,
    body: FileReadRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await acl.require_workspace_access(db, workspace_id, current_user, "viewer")
    try:
        data = await facade().read_file(
            db, workspace_id, body.path, offset=body.offset, limit=body.limit,
        )
        await _audit(db, "computer.file.read", workspace_id, current_user.id, {
            "path": body.path, "offset": body.offset, "limit": body.limit,
        })
        return data
    except (ComputerRuntimeError, ComputerGatewayError) as exc:
        return _error_response(exc)


@router.post("/workspaces/{workspace_id}/files/write")
async def write_file(
    workspace_id: int,
    body: FileWriteRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await acl.require_workspace_access(db, workspace_id, current_user, "operator")
    token = 0
    try:
        token = await _acquire_computer_write(db, workspace_id, current_user.id)
        data = await facade().write_file(
            db, workspace_id, body.path, body.content, encoding=body.encoding,
        )
        await _audit(db, "computer.file.write", workspace_id, current_user.id, {
            "path": body.path, "encoding": body.encoding,
            "content_bytes": len(body.content.encode(body.encoding, errors="replace")),
        })
        return data
    except (ComputerRuntimeError, ComputerGatewayError) as exc:
        return _error_response(exc)
    finally:
        if token:
            await _release_computer_write(
                workspace_id, current_user.id, token)


@router.post("/workspaces/{workspace_id}/files/list")
async def list_files(
    workspace_id: int,
    body: FileListRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await acl.require_workspace_access(db, workspace_id, current_user, "viewer")
    try:
        data = await facade().list_dir(db, workspace_id, body.path)
        await _audit(db, "computer.file.list", workspace_id, current_user.id, {
            "path": body.path,
            "count": len(data.get("entries") or data.get("items") or []),
        })
        return data
    except (ComputerRuntimeError, ComputerGatewayError) as exc:
        return _error_response(exc)


# ── Browser / Desktop ────────────────────────────────────────────────────
@router.get("/workspaces/{workspace_id}/browser")
async def browser_status(
    workspace_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await acl.require_workspace_access(db, workspace_id, current_user, "viewer")
    try:
        return await facade().browser_status(db, workspace_id)
    except (ComputerRuntimeError, ComputerGatewayError) as exc:
        return _error_response(exc)


@router.post("/workspaces/{workspace_id}/browser/screenshot")
async def browser_screenshot(
    workspace_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await acl.require_workspace_access(db, workspace_id, current_user, "operator")
    try:
        data = await facade().browser_screenshot(db, workspace_id)
        await _audit(db, "computer.browser.screenshot", workspace_id, current_user.id, {
            "mime": data.get("mime"),
            "base64_chars": len(str(data.get("image_base64") or "")),
        })
        return data
    except (ComputerRuntimeError, ComputerGatewayError) as exc:
        return _error_response(exc)


@router.get("/workspaces/{workspace_id}/desktop")
async def desktop_status(
    workspace_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await acl.require_workspace_access(db, workspace_id, current_user, "viewer")
    try:
        return await facade().desktop_status(db, workspace_id)
    except (ComputerRuntimeError, ComputerGatewayError) as exc:
        return _error_response(exc)


@router.post("/workspaces/{workspace_id}/desktop/screenshot")
async def desktop_screenshot(
    workspace_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await acl.require_workspace_access(db, workspace_id, current_user, "viewer")
    try:
        data = await facade().desktop_screenshot(db, workspace_id)
        await _audit(db, "computer.desktop.screenshot", workspace_id, current_user.id, {
            "mime": data.get("mime"), "bytes": data.get("bytes"),
        })
        return data
    except (ComputerRuntimeError, ComputerGatewayError) as exc:
        return _error_response(exc)


@router.post("/workspaces/{workspace_id}/desktop/actions")
async def desktop_action(
    workspace_id: int,
    body: DesktopActionRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await acl.require_workspace_access(db, workspace_id, current_user, "operator")
    try:
        data = await facade().desktop_action(
            db, workspace_id, body.action,
            x=body.x, y=body.y, button=body.button, text=body.text,
            key=body.key, amount=body.amount, direction=body.direction,
        )
        await _audit(db, "computer.desktop.action", workspace_id, current_user.id, {
            "action": body.action, "x": body.x, "y": body.y,
            "button": body.button, "key": body.key,
            "text_length": len(body.text), "amount": body.amount,
            "direction": body.direction,
        })
        return data
    except (ComputerRuntimeError, ComputerGatewayError) as exc:
        return _error_response(exc)


@router.get("/workspaces/{workspace_id}/terminal")
async def terminal_session(
    workspace_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await acl.require_workspace_access(db, workspace_id, current_user, "operator")
    try:
        data = await facade().terminal_session(db, workspace_id)
        await _audit(db, "computer.terminal.opened", workspace_id, current_user.id, {
            "session_id": data.get("session_id"),
            "sandbox_generation": data.get("sandbox_generation"),
        })
        return data
    except (ComputerRuntimeError, ComputerGatewayError) as exc:
        return _error_response(exc)


@router.post("/workspaces/{workspace_id}/wake")
async def wake_computer(
    workspace_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await acl.require_workspace_access(db, workspace_id, current_user, "operator")
    try:
        data = await facade().wake(
            db, workspace_id, user_id=current_user.id,
        )
        await db.commit()
        return data
    except (ComputerRuntimeError, ComputerGatewayError) as exc:
        return _error_response(exc)


# ── 访问票据 / 控制权 ────────────────────────────────────────────────────
@router.post("/workspaces/{workspace_id}/access-tickets")
async def issue_access_ticket(
    workspace_id: int,
    body: TicketRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await acl.require_workspace_access(db, workspace_id, current_user, "operator")
    try:
        data = await facade().issue_ticket(
            db, workspace_id, current_user.id, body.purpose,
            ttl_seconds=body.ttl_seconds,
        )
        await db.commit()
        purpose = data["purpose"]
        data["gateway_path"] = policy.ticket_query_path(workspace_id, purpose)
        data["ticket"] = data["ticket"]  # 只在此响应中出现一次
        await _audit(db, "computer.ticket.issued", workspace_id, current_user.id, {
            "purpose": purpose, "ticket_id": data.get("ticket_id"),
            "expires_at": data.get("expires_at"),
        })
        return data
    except (ComputerRuntimeError, ComputerGatewayError) as exc:
        return _error_response(exc)


@router.get("/workspaces/{workspace_id}/control")
async def control_status(
    workspace_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await acl.require_workspace_access(db, workspace_id, current_user, "viewer")
    return await control_lease.status(db, workspace_id)


@router.post("/workspaces/{workspace_id}/control/takeover")
async def takeover(
    workspace_id: int,
    body: ControlRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await acl.require_workspace_access(db, workspace_id, current_user, "operator")
    try:
        return await facade().takeover(
            db, workspace_id, user_id=current_user.id,
            ttl_seconds=body.ttl_seconds,
        )
    except (ComputerRuntimeError, ComputerGatewayError) as exc:
        return _error_response(exc)


@router.post("/workspaces/{workspace_id}/control/release")
async def release(
    workspace_id: int,
    body: ControlRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await acl.require_workspace_access(db, workspace_id, current_user, "operator")
    try:
        return await facade().release(
            db, workspace_id, user_id=current_user.id,
            lease_token=body.lease_token,
        )
    except (ComputerRuntimeError, ComputerGatewayError) as exc:
        return _error_response(exc)


# ── Computer Access Gateway（票据保护的 HTTP / WS）────────────────────────
async def _authorize_ticket(
    db: AsyncSession, ticket: str, workspace_id: int, purpose: str,
):
    row = await access_ticket.verify(db, ticket, purposes=(purpose,))
    if int(row.workspace_id) != int(workspace_id):
        raise ComputerTicketInvalid("访问票据与 Workspace 不匹配")
    return row


@router.api_route(
    "/workspaces/{workspace_id}/gateway/{purpose}/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
)
async def computer_gateway_http(
    request: Request,
    workspace_id: int,
    purpose: str,
    path: str,
    ticket: str = Query("", max_length=2048),
):
    try:
        policy.validate_purpose(purpose)
        path = policy.validate_path(purpose, path)
        supplied = ticket or request.cookies.get("computer_gateway_ticket", "")
        async with AsyncSessionLocal() as db:
            row = await _authorize_ticket(db, supplied, workspace_id, purpose)
            sandbox_id = int(row.sandbox_id or 0)
            expires_at = row.expires_at
            await db.commit()
        if not sandbox_id:
            raise ComputerTicketInvalid("访问票据未绑定 Sandbox")
        prefix = f"/api/v2/computer/workspaces/{workspace_id}/gateway/{purpose}"
        response = await websocket_proxy.proxy_http(
            request, sandbox_id, path,
            html_prefix=prefix if purpose == "desktop" else "",
        )
        if ticket:
            # noVNC 子资源不会携带查询参数：用同路径 HttpOnly Cookie 承接
            remaining = max(30, int((expires_at - datetime.utcnow())
                                    .total_seconds())) if expires_at else 90
            response.set_cookie(
                "computer_gateway_ticket", ticket, max_age=remaining,
                path=prefix, httponly=True, samesite="lax",
            )
        return response
    except (ComputerGatewayError, ComputerRuntimeError) as exc:
        return _error_response(exc)
    except RuntimeError as exc:
        return _error_response(ComputerTicketInvalid(str(exc)))


@router.websocket("/workspaces/{workspace_id}/gateway/{purpose}/{path:path}")
async def computer_gateway_ws_same_path(
    websocket: WebSocket, workspace_id: int, purpose: str, path: str,
):
    """noVNC 等页面内的 WebSocket 使用与 HTTP 相同的路径前缀。"""
    ticket = (
        websocket.query_params.get("ticket")
        or websocket.cookies.get("computer_gateway_ticket", "")
    )
    try:
        policy.validate_purpose(purpose)
        path = policy.validate_path(purpose, path)
        async with AsyncSessionLocal() as db:
            row = await _authorize_ticket(db, ticket, workspace_id, purpose)
            sandbox_id = int(row.sandbox_id or 0)
            await db.commit()
        if not sandbox_id:
            raise ComputerTicketInvalid("访问票据未绑定 Sandbox")
    except (ComputerGatewayError, ComputerRuntimeError):
        await websocket.close(code=4403)
        return
    await websocket_proxy.bridge_ws(websocket, sandbox_id, path)


@router.websocket("/workspaces/{workspace_id}/gateway/{purpose}/ws/{path:path}")
async def computer_gateway_ws(
    websocket: WebSocket, workspace_id: int, purpose: str, path: str,
):
    ticket = websocket.query_params.get("ticket") or ""
    try:
        policy.validate_purpose(purpose)
        path = policy.validate_path(purpose, path)
        async with AsyncSessionLocal() as db:
            row = await _authorize_ticket(db, ticket, workspace_id, purpose)
            sandbox_id = int(row.sandbox_id or 0)
            await db.commit()
        if not sandbox_id:
            raise ComputerTicketInvalid("访问票据未绑定 Sandbox")
    except (ComputerGatewayError, ComputerRuntimeError):
        await websocket.close(code=4403)
        return
    await websocket_proxy.bridge_ws(websocket, sandbox_id, path)
