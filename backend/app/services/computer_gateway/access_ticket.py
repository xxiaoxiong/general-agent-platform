"""Computer Access Gateway（任务书 §7.3 / §9.1）。

- 短时访问票据：绑定用户、Workspace、Sandbox Generation、用途与过期时间；
- 数据库只存 Token Hash，明文只在签发响应中出现一次；
- CDP / aiod / VNC 端口不直接暴露，客户端只能带票据走平台网关。
"""
from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.computer import ComputerAccessTicket
from app.models.sandbox import SandboxInstance

from .policy import COMPUTER_TICKET_PURPOSES, validate_purpose

DEFAULT_TICKET_TTL = 120


def _utcnow() -> datetime:
    return datetime.utcnow()


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def issue(
    db: AsyncSession,
    *,
    workspace_id: int,
    sandbox: SandboxInstance,
    user_id: int,
    purpose: str,
    ttl_seconds: int = 0,
) -> dict:
    validate_purpose(purpose)
    ttl = max(30, min(600, int(ttl_seconds or settings.COMPUTER_ACCESS_TICKET_TTL
                              or DEFAULT_TICKET_TTL)))
    token = secrets.token_urlsafe(32)
    row = ComputerAccessTicket(
        id=f"ct{uuid.uuid4().hex[:30]}",
        workspace_id=int(workspace_id),
        sandbox_id=int(sandbox.id),
        sandbox_generation=int(sandbox.generation),
        user_id=int(user_id),
        purpose=purpose,
        token_hash=_hash(token),
        expires_at=_utcnow() + timedelta(seconds=ttl),
    )
    db.add(row)
    await db.flush()
    return {
        "ticket": token,
        "ticket_id": row.id,
        "purpose": purpose,
        "expires_at": row.expires_at.isoformat(),
        "ttl_seconds": ttl,
        "sandbox_id": int(sandbox.id),
        "sandbox_generation": int(sandbox.generation),
    }


async def verify(
    db: AsyncSession, token: str, *, purposes: Optional[tuple[str, ...]] = None,
) -> ComputerAccessTicket:
    """校验票据（过期 / 撤销 / 用途 / Generation 仍有效）。"""
    from .policy import ComputerTicketInvalid

    if not token:
        raise ComputerTicketInvalid("缺少 Computer 访问票据")
    row = (await db.execute(
        select(ComputerAccessTicket).where(
            ComputerAccessTicket.token_hash == _hash(token)
        )
    )).scalar_one_or_none()
    if row is None:
        raise ComputerTicketInvalid("Computer 访问票据无效")
    if row.revoked_at is not None:
        raise ComputerTicketInvalid("Computer 访问票据已撤销")
    if row.expires_at is None or row.expires_at <= _utcnow():
        raise ComputerTicketInvalid("Computer 访问票据已过期")
    if purposes and row.purpose not in purposes:
        raise ComputerTicketInvalid("Computer 访问票据用途不匹配")
    if row.sandbox_id is not None:
        sandbox = await db.get(SandboxInstance, int(row.sandbox_id))
        if sandbox is None or int(sandbox.generation) != int(row.sandbox_generation or 0):
            raise ComputerTicketInvalid("Computer 已重建，访问票据失效")
    row.last_used_at = _utcnow()
    await db.flush()
    return row


async def revoke(db: AsyncSession, ticket_id: str) -> bool:
    row = await db.get(ComputerAccessTicket, ticket_id)
    if row is None:
        return False
    row.revoked_at = _utcnow()
    await db.flush()
    return True


async def revoke_for_generation(
    db: AsyncSession, workspace_id: int, sandbox_id: int, generation: int,
) -> int:
    """Generation 变化时撤销旧票据（防止旧容器/旧代际被继续访问）。"""
    rows = (await db.execute(
        select(ComputerAccessTicket).where(
            ComputerAccessTicket.workspace_id == int(workspace_id),
            ComputerAccessTicket.revoked_at.is_(None),
        )
    )).scalars().all()
    revoked = 0
    for row in rows:
        if int(row.sandbox_id or 0) == int(sandbox_id) and int(
            row.sandbox_generation or 0
        ) == int(generation):
            continue
        row.revoked_at = _utcnow()
        revoked += 1
    if revoked:
        await db.flush()
    return revoked


__all__ = ["issue", "verify", "revoke", "revoke_for_generation",
           "COMPUTER_TICKET_PURPOSES"]
