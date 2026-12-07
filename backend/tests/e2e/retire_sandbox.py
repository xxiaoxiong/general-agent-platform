"""将指定 Sandbox Generation 标记删除（保留 Workspace 卷），用于换镜像换代。

在 backend 容器内执行：
    python /tmp/retire_sandbox.py --sandbox-id 163 --user-id 2

调用 runtime.request_lifecycle(delete, purge_volume=False)：
- Runner 停止并删除旧容器、断开并删除旧网络；
- 项目 Workspace Volume 保留，供下一代 Computer 复用；
- 旧票据/会话由 provision 流程按 generation 失效。
"""
from __future__ import annotations

import argparse
import asyncio

from app.core.database import AsyncSessionLocal
from app.models.sandbox import SandboxInstance, Workspace
from app.services.sandbox import runtime


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sandbox-id", type=int, required=True)
    parser.add_argument("--user-id", type=int, default=0)
    args = parser.parse_args()

    async with AsyncSessionLocal() as db:
        sandbox = await db.get(SandboxInstance, args.sandbox_id)
        if sandbox is None:
            raise SystemExit(f"Sandbox 不存在：{args.sandbox_id}")
        workspace = await db.get(Workspace, sandbox.workspace_id)
        if workspace is None:
            raise SystemExit(f"Workspace 不存在：{sandbox.workspace_id}")
        job = await runtime.request_lifecycle(
            db, workspace, sandbox, "delete", args.user_id or None,
        )
        await db.commit()
        print(f"sandbox={sandbox.id} generation={sandbox.generation} "
              f"desired={sandbox.desired_state} job={job.id}")


if __name__ == "__main__":
    asyncio.run(main())
