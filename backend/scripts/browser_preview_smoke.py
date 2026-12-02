"""Agent 项目预览与 Run 绑定会话持久性冒烟（P0 §3.1 / §3.8）。

不依赖模型，直接调用生产服务层：

1. 解析项目 Workspace 与已启动的预览服务（默认找 ``web``，可指定）；
2. 通过真实 Preview Grant 签发流程创建预览授权；
3. 调用 ``browser.session_service.tool_open``（即 ``browser_open`` 工具）打开预览，
   断言会话为 ``preview`` 模式且使用内部地址；
4. 等待超过 Browser Service 空闲阈值（默认 150s > 120s），再次查询远端与 DB，
   断言会话仍存活且状态 ``ready``（验证 Run 绑定会话不会被空闲回收）；
5. 关闭浏览器会话（保留项目服务），输出证据 JSON。

运行（backend 容器内）：
    docker cp backend/scripts/browser_preview_smoke.py ai_plat_backend:/tmp/
    docker exec -e PYTHONPATH=/app -w /app ai_plat_backend \
      python /tmp/browser_preview_smoke.py --project-id 32 --out /tmp/preview-smoke.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
import uuid
from pathlib import Path

import httpx

from app.core.database import AsyncSessionLocal
from app.core.security import create_access_token
from app.services.agent_runtime.context import RunScope, RuntimeContext
from app.services.browser import browser_client, session_service


async def run(project_id: int, service_name: str, wait_seconds: int) -> dict:
    token = create_access_token(2)
    headers = {"Authorization": f"Bearer {token}"}
    evidence: dict = {"steps": [], "wait_seconds": wait_seconds, "project_id": project_id}
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", headers=headers,
                                 timeout=120) as client:
        state = (await client.get(f"/api/v2/projects/{project_id}/workspace")).json()
        workspace = state.get("workspace") or {}
        sandbox = workspace.get("sandbox") or {}
        assert sandbox.get("observed_state") == "ready", sandbox
        workspace_id = int(workspace["id"])
        services = (await client.get(
            f"/api/v2/workspaces/{workspace_id}/services")).json().get("items") or []
        service = next((item for item in services if item.get("name") == service_name), None)
        assert service is not None, f"工作区缺少服务 {service_name}"
        if service.get("observed_state") != "healthy":
            await client.post(
                f"/api/v2/workspaces/{workspace_id}/services/{service['id']}/restart")
            for _ in range(60):
                await asyncio.sleep(2)
                service = (await client.get(
                    f"/api/v2/workspaces/{workspace_id}/services/{service['id']}")).json()
                if service.get("observed_state") == "healthy":
                    break
        assert service.get("observed_state") == "healthy", service

        grant = (await client.post(
            f"/api/v2/workspaces/{workspace_id}/services/{service['id']}/preview-grants",
            json={"ttl_seconds": max(600, wait_seconds + 300)},
        )).json()
        evidence.update({
            "workspace_id": workspace_id,
            "service_id": service["id"],
            "port": service["port"],
            "preview": {"url": grant.get("url"), "fallback_url": grant.get("fallback_url")},
        })

        run_id = f"preview-smoke-{uuid.uuid4().hex[:8]}"
        ctx = RuntimeContext(
            scope=RunScope(user_id=2), run_id=run_id, thread_id=f"thread-{run_id}",
            agent_id=1, session_id=None, project_id=project_id,
        )
        opened = None
        for attempt in range(4):
            try:
                opened = await session_service.tool_open(ctx, {"url": grant["url"]})
                break
            except Exception as exc:  # noqa: BLE001 上游刚重启时允许短暂失败
                print(f"browser_open attempt {attempt + 1} failed: {exc}")
                await asyncio.sleep(3)
        assert opened is not None, "浏览器打开项目预览失败"
        session_id = opened["session_id"]
        evidence["open"] = {"mode": opened.get("mode"), "session_id": session_id,
                            "url": opened.get("url"), "title": opened.get("title")}
        assert opened.get("mode") == "preview"
        assert "preview.internal" in str(opened.get("url"))
        evidence["steps"].append("browser_open_preview")

        started = time.monotonic()
        await asyncio.sleep(wait_seconds)
        evidence["elapsed_seconds"] = round(time.monotonic() - started, 1)
        remote = await browser_client.get_session(session_id)
        evidence["remote_alive"] = True
        evidence["remote_tabs"] = len(remote.get("tabs") or [])
        async with AsyncSessionLocal() as db:
            row = await session_service._load_run_session(db, ctx)
            evidence["db_status"] = row.status if row is not None else None
            assert row is not None and row.status == "ready", evidence["db_status"]
        evidence["steps"].append("wait_beyond_idle_timeout")
        evidence["result"] = "passed"

        async with AsyncSessionLocal() as db:
            row = await session_service._load_run_session(db, ctx)
            if row is not None:
                await session_service.close_session(db, row)
        evidence["steps"].append("close_browser_session_only")
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description="Agent 项目预览持久会话冒烟")
    parser.add_argument("--project-id", type=int, required=True)
    parser.add_argument("--service", default="web")
    parser.add_argument("--wait-seconds", type=int, default=150)
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    evidence = asyncio.run(run(args.project_id, args.service, args.wait_seconds))
    text = json.dumps(evidence, ensure_ascii=False, indent=2, default=str)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
