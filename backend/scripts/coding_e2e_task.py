"""通过平台真实对话入口执行编码/浏览器 E2E 任务并保存证据。

用法（在 backend 容器内执行，或本机设置了 DATABASE_URL 时直接运行）：

    docker cp backend/scripts/coding_e2e_task.py ai_plat_backend:/tmp/
    docker exec -e PYTHONPATH=/app -w /app ai_plat_backend \
        python /tmp/coding_e2e_task.py --message "..." --project-name "L1-01 待办事项" \
        --browser --out /tmp/e2e-l1.json

脚本只做提交、轮询与证据收集，不替被测 Agent 写代码，也不修改验收标准。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
import uuid
from pathlib import Path

import httpx
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.core.security import create_access_token
from app.models.agent import AgentRun, AgentRunEvent, AgentToolExecution
from app.models.browser import BrowserSession


TERMINAL = {"completed", "failed", "cancelled", "limit_exceeded", "waiting_input"}


async def _list_files(client: httpx.AsyncClient, project_id: int, path: str = "/workspace",
                      depth: int = 2) -> list[str]:
    items: list[str] = []
    try:
        response = await client.get(
            f"/api/v2/projects/{project_id}/workspace/files", params={"path": path},
        )
    except httpx.HTTPError:
        return items
    if response.status_code != 200:
        return items
    for entry in response.json().get("entries") or []:
        name = str(entry.get("name") or "")
        kind = str(entry.get("type") or entry.get("kind") or "")
        if not name or name in {"node_modules", ".git", "__pycache__", ".venv"}:
            continue
        full = f"{path.rstrip('/')}/{name}"
        items.append(full + ("/" if kind == "directory" else ""))
        if depth > 1 and kind == "directory":
            items.extend(await _list_files(client, project_id, full, depth - 1))
    return items


async def _collect(run_id: str) -> dict:
    async with AsyncSessionLocal() as db:
        run = (await db.execute(select(AgentRun).where(AgentRun.id == run_id))).scalar_one_or_none()
        if run is None:
            return {}
        events = (await db.execute(
            select(AgentRunEvent.event_type, AgentRunEvent.sequence, AgentRunEvent.payload)
            .where(AgentRunEvent.run_id == run_id)
            .order_by(AgentRunEvent.sequence.desc())
            .limit(400)
        )).all()
        counts: dict[str, int] = {}
        samples: dict[str, str] = {}
        for event_type, _sequence, payload in events:
            counts[event_type] = counts.get(event_type, 0) + 1
            if event_type not in samples:
                samples[event_type] = json.dumps(payload, ensure_ascii=False)[:400]
        tools = (await db.execute(
            select(AgentToolExecution.tool_name, AgentToolExecution.status,
                   AgentToolExecution.error)
            .where(AgentToolExecution.run_id == run_id)
            .order_by(AgentToolExecution.id.desc())
            .limit(120)
        )).all()
        browsers = (await db.execute(
            select(BrowserSession.id, BrowserSession.mode, BrowserSession.status,
                   BrowserSession.current_url, BrowserSession.current_title)
            .where(BrowserSession.run_id == run_id)
        )).all()
        return {
            "status": run.status,
            "error": run.error,
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "final_text": (run.final_text or "")[:6000],
            "summary": run.summary,
            "event_counts": counts,
            "event_samples": samples,
            "tools": [
                {"name": row[0], "status": row[1], "error": (row[2] or "")[:300]}
                for row in tools
            ],
            "browser_sessions": [
                {"id": row[0], "mode": row[1], "status": row[2],
                 "url": row[3], "title": row[4]}
                for row in browsers
            ],
        }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--message", default="")
    parser.add_argument("--message-file", default="")
    parser.add_argument("--project-name", default="")
    parser.add_argument("--team-mode", action="store_true")
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--web", action="store_true")
    parser.add_argument("--timeout", type=int, default=2400)
    parser.add_argument("--task-mode", default="auto",
                        help="显式任务模式（chat 可跳过语义决策模型调用）")
    parser.add_argument("--no-history", action="store_true",
                        help="关闭历史会话检索规划（编码任务默认不需要）")
    parser.add_argument("--user-id", type=int, default=2)
    parser.add_argument("--project-id", type=int, default=0,
                        help="复用既有项目（可只给项目，新建会话继续）")
    parser.add_argument("--conversation-id", type=int, default=0,
                        help="复用既有会话（用于中断/预算暂停后的“继续”验证）")
    parser.add_argument("--out", default="/tmp/coding-e2e.json")
    args = parser.parse_args()
    if args.message_file:
        args.message = Path(args.message_file).read_text(encoding="utf-8").strip()
    if not args.message:
        parser.error("必须提供 --message 或 --message-file")
    if args.conversation_id and not args.project_id:
        parser.error("--conversation-id 必须同时提供 --project-id")

    token = create_access_token(args.user_id)
    headers = {"Authorization": f"Bearer {token}"}
    started = time.time()
    evidence: dict = {"message": args.message, "team_mode": args.team_mode,
                      "browser_enabled": args.browser, "started_at": started}
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", headers=headers,
                                 timeout=120) as client:
        name = args.project_name or f"E2E-{uuid.uuid4().hex[:8]}"
        if args.project_id:
            project_id = int(args.project_id)
            if args.conversation_id:
                conversation_id = int(args.conversation_id)
                evidence.update({"project_id": project_id, "project_name": name,
                                 "conversation_id": conversation_id, "reused": True})
                print(f"[reuse] project={project_id} conversation={conversation_id}")
            else:
                conversation_response = await client.post("/api/v2/conversations", json={
                    "title": name, "project_id": project_id,
                })
                if conversation_response.status_code >= 400:
                    print("[conversation] 创建失败", conversation_response.status_code,
                          conversation_response.text[:600])
                    return 2
                conversation_id = int(conversation_response.json()["id"])
                evidence.update({"project_id": project_id, "project_name": name,
                                 "conversation_id": conversation_id, "reused_project": True})
                print(f"[reuse] project={project_id} new conversation={conversation_id}")
        else:
            project_response = await client.post("/api/v2/projects", json={"name": name})
            if project_response.status_code >= 400:
                print("[project] 创建失败", project_response.status_code, project_response.text[:600])
                return 2
            project = project_response.json()
            project_id = int(project["id"])
            evidence.update({"project_id": project_id, "project_name": name})
            print(f"[project] id={project_id} name={name}")
            conversation_response = await client.post("/api/v2/conversations", json={
                "title": name, "project_id": project_id,
            })
            if conversation_response.status_code >= 400:
                print("[conversation] 创建失败", conversation_response.status_code,
                      conversation_response.text[:600])
                return 2
            conversation = conversation_response.json()
            conversation_id = int(conversation["id"])
            evidence["conversation_id"] = conversation_id
            print(f"[conversation] id={conversation_id}")
        payload = {
            "message": args.message,
            "conversation_id": conversation_id,
            "approval_mode": "auto",
            "browser_enabled": bool(args.browser),
            "web_enabled": bool(args.web),
        }
        if args.task_mode and args.task_mode != "auto":
            payload["task_mode"] = args.task_mode
        if args.no_history:
            payload["history_enabled"] = False
        if args.team_mode:
            payload["team_mode"] = True
        created = await client.post("/api/v2/runs", json=payload)
        if created.status_code >= 400:
            print("[run] 创建失败", created.status_code, created.text[:800])
            evidence["create_error"] = created.text[:2000]
            Path(args.out).write_text(json.dumps(evidence, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
            return 2
        run_id = created.json()["run_id"]
        evidence["run_id"] = run_id
        print(f"[run] id={run_id}")

        status = "pending"
        deadline = started + args.timeout
        while time.time() < deadline:
            await asyncio.sleep(5)
            detail = (await client.get(f"/api/v2/runs/{run_id}")).json()
            status = str(detail.get("status") or "")
            print(f"[run] {status} seq={detail.get('last_event_seq')} "
                  f"elapsed={int(time.time() - started)}s")
            evidence["last_status_payload"] = detail
            if status in TERMINAL:
                break
        evidence["duration_seconds"] = round(time.time() - started, 1)
        evidence["final_status"] = status
        collected = await _collect(run_id)
        evidence.update(collected or {})
        if status not in TERMINAL:
            evidence["timeout"] = True
        try:
            files = await _list_files(client, project_id)
            evidence["workspace_files"] = files
        except Exception as exc:  # noqa: BLE001 文件枚举失败不影响主结论
            evidence["workspace_files_error"] = str(exc)
        try:
            workspace = (await client.get(
                f"/api/v2/projects/{project_id}/workspace")).json()
            evidence["services"] = workspace.get("services")
            evidence["sandbox"] = (workspace.get("workspace") or {}).get("sandbox")
        except Exception as exc:  # noqa: BLE001
            evidence["workspace_error"] = str(exc)
    Path(args.out).write_text(json.dumps(evidence, ensure_ascii=False, indent=2, default=str),
                              encoding="utf-8")
    from app.core.database import engine

    await engine.dispose()
    print(f"[result] {evidence.get('final_status')} out={args.out} "
          f"files={len(evidence.get('workspace_files') or [])}")
    return 0 if evidence.get("final_status") == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
