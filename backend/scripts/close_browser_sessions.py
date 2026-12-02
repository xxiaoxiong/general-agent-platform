"""关闭指定用户的全部活动浏览器会话（E2E 验收前后的清理工具）。"""
from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.browser import BrowserSession
from app.services.browser import session_service


async def main(user_id: int) -> int:
    closed: list[str] = []
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(
            select(BrowserSession).where(
                BrowserSession.user_id == user_id,
                session_service._active_filter(),
            )
        )).scalars().all()
        for row in rows:
            try:
                await session_service.close_session(db, row)
                closed.append(row.id)
            except Exception as exc:  # noqa: BLE001
                print(f"[close-failed] {row.id}: {exc}")
    print(f"[closed] {len(closed)} sessions: {closed}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--user-id", type=int, default=2)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main(args.user_id)))
