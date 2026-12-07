"""导出指定 Agent Run / BrowserSession 的机器可读轨迹（数据库事实源，脱敏）。

只读查询生产库（``DATABASE_SYNC_URL``），不修改任何数据；在 backend 容器内运行：

    docker cp backend/tests/e2e/export_run_trace.py ai_plat_backend:/tmp/export_run_trace.py
    docker exec -w /app -e PYTHONPATH=/app ai_plat_backend \
        python /tmp/export_run_trace.py --run-id <run_id> --output /tmp/run-trace.json

支持按 ``--run-id`` / ``--session-id`` / ``--prefix``（run_id 前缀）选择对象。
每个 Run 导出：Run 行、工具执行账本、Run 事件、Computer 绑定、浏览器会话与下载；
BrowserSession 导出：会话行与下载记录。长 payload 截断并标注 truncated。
"""
from __future__ import annotations

import argparse
import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

from app.core.config import settings

RUN_COLUMNS = (
    "id,status,agent_id,session_id,user_id,thread_id,source,attempt,lease_version,"
    "error,summary,started_at,finished_at,created_at"
)
TOOL_COLUMNS = (
    "tool_call_id,tool_name,status,attempt_count,args_hash,args_snapshot,"
    "result_payload,error,external_operation_id,work_step_id,reconcile_decision,"
    "started_at,finished_at"
)
EVENT_COLUMNS = "sequence,event_type,payload,created_at"
BINDING_COLUMNS = (
    "workspace_id,sandbox_id,sandbox_generation,runtime_template_version,"
    "image_digest,capability_snapshot,created_at,updated_at"
)
SESSION_COLUMNS = (
    "id,run_id,status,mode,project_id,workspace_id,sandbox_id,sandbox_generation,"
    "browser_runtime_id,current_url,current_title,control_owner,"
    "control_lease_version,created_at"
)
DOWNLOAD_COLUMNS = "session_id,filename,size,sha256,storage_path,created_at"


def clean(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, bytes):
        return f"<bytes:{len(value)}>"
    return value


def rows(result) -> list[dict[str, Any]]:
    return [
        {key: clean(value) for key, value in row._mapping.items()}
        for row in result
    ]


def truncated(value: Any, limit: int) -> Any:
    """把 JSON/文本字段裁剪到 limit 字符，保留可读性与 truncated 标记。"""
    if value is None:
        return None
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + "...<truncated>"
    text_value = json.dumps(value, ensure_ascii=False)
    if len(text_value) <= limit:
        return value
    return {"truncated": True, "json_prefix": text_value[:limit]}


def trim_payloads(row: dict[str, Any], limit: int,
                  fields: tuple[str, ...]) -> dict[str, Any]:
    for field in fields:
        if field in row:
            row[field] = truncated(row[field], limit)
    return row


def export_run(conn, run_id: str, limit: int) -> dict[str, Any]:
    run = rows(conn.execute(
        text(f"SELECT {RUN_COLUMNS} FROM agent_runs WHERE id=:r"), {"r": run_id},
    ))
    if not run:
        return {"run_id": run_id, "found": False}
    tools = [
        trim_payloads(row, limit, ("args_snapshot", "result_payload", "error"))
        for row in rows(conn.execute(
            text(f"SELECT {TOOL_COLUMNS} FROM agent_tool_executions "
                 "WHERE run_id=:r ORDER BY id"),
            {"r": run_id},
        ))
    ]
    events = [
        trim_payloads(row, limit, ("payload",))
        for row in rows(conn.execute(
            text(f"SELECT {EVENT_COLUMNS} FROM agent_run_events "
                 "WHERE run_id=:r ORDER BY sequence"),
            {"r": run_id},
        ))
    ]
    bindings = rows(conn.execute(
        text(f"SELECT {BINDING_COLUMNS} FROM computer_run_bindings WHERE run_id=:r"),
        {"r": run_id},
    ))
    sessions = rows(conn.execute(
        text(f"SELECT {SESSION_COLUMNS} FROM browser_sessions "
             "WHERE run_id=:r ORDER BY created_at"),
        {"r": run_id},
    ))
    downloads = export_downloads(
        conn, [row["id"] for row in sessions if row.get("id")],
    )
    item = trim_payloads(run[0], limit, ("summary", "error"))
    return {
        "run_id": run_id,
        "found": True,
        "run": item,
        "tool_executions": tools,
        "run_events": events,
        "computer_binding": bindings,
        "browser_sessions": sessions,
        "browser_downloads": downloads,
        "counts": {
            "tool_executions": len(tools),
            "run_events": len(events),
            "computer_bindings": len(bindings),
            "browser_sessions": len(sessions),
            "browser_downloads": len(downloads),
        },
    }


def export_downloads(conn, session_ids: list[str]) -> list[dict[str, Any]]:
    if not session_ids:
        return []
    placeholders = ", ".join(f":s{index}" for index in range(len(session_ids)))
    params = {f"s{index}": value for index, value in enumerate(session_ids)}
    return rows(conn.execute(
        text(f"SELECT {DOWNLOAD_COLUMNS} FROM browser_downloads "
             f"WHERE session_id IN ({placeholders}) ORDER BY id"),
        params,
    ))


def export_session(conn, session_id: str) -> dict[str, Any]:
    session = rows(conn.execute(
        text(f"SELECT {SESSION_COLUMNS} FROM browser_sessions WHERE id=:s"),
        {"s": session_id},
    ))
    if not session:
        return {"session_id": session_id, "found": False}
    downloads = export_downloads(conn, [session_id])
    return {
        "session_id": session_id,
        "found": True,
        "browser_session": session[0],
        "browser_downloads": downloads,
        "counts": {"browser_downloads": len(downloads)},
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", action="append", default=[])
    parser.add_argument("--prefix", action="append", default=[],
                        help="按 run_id 前缀解析（如 7d0c2f91）")
    parser.add_argument("--session-id", action="append", default=[])
    parser.add_argument("--max-field", type=int, default=2000,
                        help="单个 JSON/文本字段最大字符数")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    engine = create_engine(settings.DATABASE_SYNC_URL)
    run_ids = list(dict.fromkeys(args.run_id))
    resolved: list[dict[str, Any]] = []
    with engine.connect() as conn:
        for prefix in args.prefix:
            found = [row["id"] for row in rows(conn.execute(
                text("SELECT id FROM agent_runs WHERE id LIKE :p ORDER BY created_at"),
                {"p": f"{prefix}%"},
            ))]
            resolved.append({"prefix": prefix, "run_ids": found})
            run_ids.extend(item for item in found if item not in run_ids)
        runs = [export_run(conn, run_id, args.max_field) for run_id in run_ids]
        sessions = [export_session(conn, item) for item in args.session_id]

    result = {
        "source": "MySQL agent_runs / agent_tool_executions / agent_run_events / "
                  "computer_run_bindings / browser_sessions / browser_downloads",
        "read_only": True,
        "run_ids": run_ids,
        "prefix_resolution": resolved,
        "runs": runs,
        "sessions": sessions,
        "status": "PASS" if all(row.get("found") for row in runs + sessions)
        else "NOT_FOUND",
    }
    text_value = json.dumps(result, ensure_ascii=False, indent=2)
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text_value, encoding="utf-8")
    print(json.dumps({
        "status": result["status"],
        "run_ids": run_ids,
        "counts": [
            {"run_id": row.get("run_id"), **row.get("counts", {})}
            for row in runs
        ],
        "output": str(path),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
