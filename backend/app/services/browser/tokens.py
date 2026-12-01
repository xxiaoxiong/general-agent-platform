"""Browser 前端 WebSocket 会话令牌。

- 短期 JWT，绑定 ``session_id + user_id``；
- 只用于控制台 ↔ Backend WebSocket 鉴权，不携带 Browser Service 内部令牌；
- 每次建立连接仍会重新校验会话 ACL 与状态。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from jose import JWTError, jwt

from app.core.config import settings

_TOKEN_TYPE = "browser_agent"


def create_stream_token(session_id: str, user_id: int, ttl_seconds: int = 1800) -> str:
    expire = datetime.now(timezone.utc) + timedelta(seconds=max(60, int(ttl_seconds or 1800)))
    return jwt.encode(
        {
            "exp": expire,
            "sub": str(int(user_id)),
            "sid": session_id,
            "type": _TOKEN_TYPE,
        },
        settings.SECRET_KEY,
        algorithm="HS256",
    )


def decode_stream_token(raw: str) -> Optional[dict]:
    if not raw:
        return None
    try:
        payload = jwt.decode(raw, settings.SECRET_KEY, algorithms=["HS256"])
    except JWTError:
        return None
    if payload.get("type") != _TOKEN_TYPE:
        return None
    return payload
