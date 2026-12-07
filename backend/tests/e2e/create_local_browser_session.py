"""在 backend 容器内创建 local 模式 BrowserSession，供验收脚本复用。

local 模式用于 Computer 内项目服务页面，用户输入不需要额外接管租约，
与工作台“服务预览”路径一致。脚本只打印真实创建的 session_id。

用法（宿主）：
    docker cp backend/tests/e2e/create_local_browser_session.py \
        ai_plat_backend:/tmp/create_session.py
    docker exec -w /app -e PYTHONPATH=/app ai_plat_backend \
        python /tmp/create_session.py --conversation 506 --workspace 70 \
        --project 72 --url http://127.0.0.1:18081/dynamic.html \
        --origin http://127.0.0.1:18081 --ttl-seconds 86400
"""
from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.user import User
from app.services.browser import session_service


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--username", default="admin")
    parser.add_argument("--conversation", type=int, required=True)
    parser.add_argument("--workspace", type=int, required=True)
    parser.add_argument("--project", type=int, required=True)
    parser.add_argument("--url", default="")
    parser.add_argument("--origin", default="")
    parser.add_argument("--ttl-seconds", type=int, default=86400)
    args = parser.parse_args()

    async with AsyncSessionLocal() as db:
        user = (await db.execute(
            select(User).where(User.username == args.username)
        )).scalar_one_or_none()
        if user is None:
            raise SystemExit(f"用户不存在：{args.username}")
        row = await session_service.create_session(
            db,
            user_id=user.id,
            chat_session_id=args.conversation,
            project_id=args.project,
            workspace_id=args.workspace,
            mode="local",
            url=args.url,
            ttl_seconds=args.ttl_seconds,
            keep_open=True,
            check_quota=False,
            url_checked=True,
            allowed_origins=[args.origin] if args.origin else None,
        )
        print(row.id)


if __name__ == "__main__":
    asyncio.run(main())
