"""平台 Trace Adapter：把 AgentRunEvent / Tool Ledger / WorkPlan / 验收证据

转换为统一 Trace 结构（任务书 §5.2 / §5.3 / §5.4 路径 B）。

选择路径 B 作为主路径的原因：
- Campaign Worker 是异步持久化流程，一个 Trial 可包含多个 AgentRun；
- DeepEval ``evals_iterator()`` 要求同步/顺序执行，嵌入 Worker 会破坏恢复语义；
- 平台事件账本是工具真实执行状态与业务事实的权威来源，可离线重评分。

原生 DeepEval Callback（路径 A）作为可选增强，默认关闭；两条路径不重复计分。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.agent import AgentRun, AgentRunEvent, AgentToolExecution
from app.models.evaluation import EvalTrace
from app.services.agent_runtime.events import (
    PLAN_UPDATED, RUN_COMPLETED, RUN_FAILED, SUBAGENT_COMPLETED,
    SUBAGENT_STARTED, TEAM_MEMBER_UPDATED, TEAM_UPDATED,
    TOOL_COMPLETED, TOOL_FAILED, TOOL_STARTED, WORK_PLAN_CREATED,
    WORK_PLAN_UPDATED, redact_secrets,
)

TRACE_SCHEMA_VERSION = "1"
_MAX_STRING = 2000
_MAX_ITEMS = 100


def _truncate(value: Any, *, max_string: int = _MAX_STRING,
              max_items: int = _MAX_ITEMS) -> Any:
    if isinstance(value, dict):
        return {
            str(k): _truncate(v, max_string=max_string, max_items=max_items)
            for k, v in list(value.items())[:max_items]
        }
    if isinstance(value, (list, tuple)):
        return [
            _truncate(v, max_string=max_string, max_items=max_items)
            for v in list(value)[:max_items]
        ]
    if isinstance(value, str):
        return value[:max_string] + (
            f"...[truncated {len(value) - max_string} chars]"
            if len(value) > max_string else "")
    return value


def sanitize_payload(value: Any) -> Any:
    """Trace 持久化前的脱敏与限额（密钥打码、长文本截断、总大小上限）。"""
    cleaned = _truncate(redact_secrets(value))
    max_bytes = max(16 * 1024, int(getattr(
        settings, "EVALUATION_TRACE_MAX_BYTES", 524288) or 524288))
    raw = json.dumps(cleaned, ensure_ascii=False, default=str)
    if len(raw.encode("utf-8")) <= max_bytes:
        return cleaned
    # 超限：进一步压缩事件/工具输出，保留结构与关键摘要
    compact = _truncate(cleaned, max_string=400, max_items=30)
    raw = json.dumps(compact, ensure_ascii=False, default=str)
    if len(raw.encode("utf-8")) <= max_bytes:
        compact["_truncated"] = True
        return compact
    return {
        "schema_version": TRACE_SCHEMA_VERSION,
        "_truncated": True,
        "preview": raw[: max(1024, max_bytes // 2)],
    }


def _digest(payload: Dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value is not None else None


def _safe_json(value: str) -> Any:
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return None


def _extract_plan(events: List[Dict[str, Any]],
                  summary: Dict[str, Any]) -> List[Dict[str, Any]]:
    plan: List[Dict[str, Any]] = []
    for event in events:
        if event.get("event_type") not in (
                WORK_PLAN_CREATED, WORK_PLAN_UPDATED, PLAN_UPDATED):
            continue
        payload = event.get("payload") or {}
        steps = payload.get("steps") if isinstance(payload, dict) else None
        if not isinstance(steps, list) and isinstance(payload, dict):
            plan_payload = payload.get("plan")
            if isinstance(plan_payload, dict):
                steps = plan_payload.get("steps")
        if isinstance(steps, list) and steps:
            plan = [dict(step) for step in steps if isinstance(step, dict)]
    if not plan:
        # deepagents 的 write_todos 不落 WorkPlan 事件，从工具输入提取显式计划
        for event in events:
            if event.get("event_type") != TOOL_STARTED:
                continue
            payload = event.get("payload") or {}
            tool_name = str(payload.get("tool") or "")
            if tool_name not in ("write_todos", "todos", "update_todos"):
                continue
            tool_input = payload.get("input")
            todos = None
            if isinstance(tool_input, dict):
                todos = tool_input.get("todos")
            elif isinstance(tool_input, str):
                parsed = _safe_json(tool_input)
                if isinstance(parsed, dict):
                    todos = parsed.get("todos")
            if isinstance(todos, list) and todos:
                plan = [dict(step) if isinstance(step, dict) else {"title": str(step)}
                        for step in todos]
                break
    if not plan:
        work = summary.get("work_plan") if isinstance(summary, dict) else None
        steps = (work or {}).get("steps") if isinstance(work, dict) else None
        if isinstance(steps, list):
            plan = [dict(step) for step in steps if isinstance(step, dict)]
    return plan


def _extract_team(events: List[Dict[str, Any]],
                  summary: Dict[str, Any]) -> Dict[str, Any]:
    team: Dict[str, Any] = {}
    board = summary.get("team") if isinstance(summary, dict) else None
    if isinstance(board, dict):
        team.update(board)
    for event in events:
        if event.get("event_type") not in (TEAM_UPDATED, TEAM_MEMBER_UPDATED):
            continue
        payload = event.get("payload") or {}
        if isinstance(payload, dict):
            for key in ("team", "board"):
                if isinstance(payload.get(key), dict):
                    team.update(payload[key])
            if "tasks" in payload:
                team["tasks"] = payload.get("tasks")
    return team


def _span(name: str, span_type: str, *, input_value: Any = None,
          output_value: Any = None, children: Optional[List[Dict[str, Any]]] = None,
          status: str = "SUCCESS", error: Optional[str] = None) -> Dict[str, Any]:
    span: Dict[str, Any] = {
        "name": name,
        "type": span_type,
        "status": status,
        "children": children or [],
    }
    if input_value is not None:
        span["input"] = input_value
    if output_value is not None:
        span["output"] = output_value
    if error:
        span["error"] = error
    return span


def build_deepeval_trace(
    *,
    run_id: str,
    input_text: str,
    output_text: str,
    plan: List[Dict[str, Any]],
    tool_chain: List[Dict[str, Any]],
    team: Optional[Dict[str, Any]] = None,
    events: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """构造 DeepEval Trajectory 指标可消费的嵌套 Trace 字典。

    仅包含显式计划、工具执行、子 Agent 与团队事实，不包含隐藏思维链。
    """
    children: List[Dict[str, Any]] = []
    if plan:
        plan_text = []
        for index, step in enumerate(plan, start=1):
            title = step.get("title") or step.get("description") or step.get("id")
            status = step.get("status") or step.get("state") or ""
            plan_text.append(f"{index}. {title} [{status}]".strip())
        children.append(_span(
            "plan", "base", input_value="\n".join(plan_text),
            output_value=f"{len(plan)} steps"))
    for call in tool_chain:
        name = str(call.get("tool_name") or call.get("tool") or "tool")
        status = str(call.get("status") or "")
        ok = status == "succeeded"
        children.append(_span(
            f"tool:{name}", "tool",
            input_value=call.get("args"),
            output_value=call.get("result"),
            status="SUCCESS" if ok else "ERRORED",
            error=call.get("error") if not ok else None,
        ))
    for event in events or []:
        if event.get("event_type") not in (SUBAGENT_STARTED, SUBAGENT_COMPLETED):
            continue
        payload = event.get("payload") or {}
        children.append(_span(
            f"subagent:{payload.get('name') or 'agent'}", "agent",
            input_value=payload.get("task") or payload.get("input"),
            output_value=payload.get("result") or payload.get("output"),
            status="SUCCESS" if event.get("event_type") == SUBAGENT_COMPLETED
            else "IN_PROGRESS",
        ))
    if team:
        tasks = team.get("tasks") or []
        children.append(_span(
            "team", "agent", input_value=f"{len(tasks)} tasks",
            output_value={
                "phase": team.get("phase"),
                "completed": sum(
                    1 for task in tasks
                    if isinstance(task, dict)
                    and task.get("status") == "completed"),
                "total": len(tasks),
            }))
    root = _span("agent_run", "agent", input_value=input_text,
                 output_value=output_text, children=children)
    root["run_id"] = run_id
    return root


async def collect_run_trace(db: AsyncSession, run_id: str) -> Dict[str, Any]:
    """读取单个 Run 的平台事件账本，返回标准化（未脱敏前）Trace。"""
    run = (await db.execute(
        select(AgentRun).where(AgentRun.id == run_id))).scalar_one_or_none()
    if run is None:
        return {"run_id": run_id, "missing": True}
    event_rows = (await db.execute(
        select(AgentRunEvent.sequence, AgentRunEvent.event_type,
               AgentRunEvent.payload, AgentRunEvent.created_at)
        .where(AgentRunEvent.run_id == run_id)
        .order_by(AgentRunEvent.sequence)
    )).all()
    events = [
        {
            "sequence": int(row.sequence or 0),
            "event_type": row.event_type,
            "payload": (row.payload if isinstance(row.payload, dict) else {}),
            "created_at": _iso(row.created_at),
        }
        for row in event_rows
    ]
    tool_rows = (await db.execute(
        select(AgentToolExecution).where(AgentToolExecution.run_id == run_id)
    )).scalars().all()
    tool_rows = sorted(
        tool_rows, key=lambda row: row.started_at or row.created_at or datetime.min)
    tool_chain = [
        {
            "tool_name": row.tool_name,
            "status": row.status,
            "attempt_count": int(row.attempt_count or 0),
            "tool_call_id": row.tool_call_id,
            "args": row.args_snapshot,
            "result": row.result_payload,
            "error": row.error,
            "started_at": _iso(row.started_at),
            "finished_at": _iso(row.finished_at),
        }
        for row in tool_rows
    ]
    # 内部工具（write_file / write_todos 等）不经账本，由事件补齐
    seen = {str(item.get("tool_call_id") or "") for item in tool_chain
            if item.get("tool_call_id")}
    for event in events:
        if event["event_type"] not in (TOOL_STARTED, TOOL_COMPLETED, TOOL_FAILED):
            continue
        payload = event.get("payload") or {}
        if not isinstance(payload, dict):
            continue
        call_id = str(payload.get("tool_call_id") or "")
        if call_id and call_id in seen:
            continue
        tool_chain.append({
            "tool_name": payload.get("tool") or "?",
            "status": ("succeeded" if event["event_type"] == TOOL_COMPLETED
                       else "failed" if event["event_type"] == TOOL_FAILED
                       else "unknown"),
            "attempt_count": 1,
            "tool_call_id": call_id,
            "args": payload.get("input"),
            "result": payload.get("output"),
            "error": payload.get("error"),
            "internal": True,
            "started_at": event.get("created_at"),
            "finished_at": event.get("created_at"),
        })
        if call_id:
            seen.add(call_id)
    summary = dict(run.summary or {})
    plan = _extract_plan(events, summary)
    team = _extract_team(events, summary)
    return {
        "run_id": run_id,
        "run_status": run.status,
        "final_text": run.final_text or "",
        "error": run.error,
        "started_at": _iso(run.started_at),
        "finished_at": _iso(run.finished_at),
        "summary": summary,
        "events": events,
        "tool_chain": tool_chain,
        "plan": plan,
        "team": team,
        "budget": {
            "steps": int(run.budget_steps or 0),
            "model_calls": int(run.budget_model_calls or 0),
            "tool_calls": int(run.budget_tool_calls or 0),
            "tokens": int(run.budget_tokens or 0),
        },
    }


async def collect_trial_traces(
    db: AsyncSession, *, run_ids: Iterable[str],
    input_text: str, output_text: str,
) -> List[Dict[str, Any]]:
    traces: List[Dict[str, Any]] = []
    for run_id in run_ids:
        run_trace = await collect_run_trace(db, run_id)
        if run_trace.get("missing"):
            continue
        run_trace["deepeval_trace"] = build_deepeval_trace(
            run_id=run_id,
            input_text=input_text,
            output_text=run_trace.get("final_text") or output_text,
            plan=run_trace.get("plan") or [],
            tool_chain=run_trace.get("tool_chain") or [],
            team=run_trace.get("team") or {},
            events=run_trace.get("events") or [],
        )
        traces.append(run_trace)
    return traces


async def persist_trial_traces(
    db: AsyncSession,
    *,
    item_id: int,
    trial_traces: List[Dict[str, Any]],
) -> List[EvalTrace]:
    """持久化 Trial 的 Run Trace（幂等：同 item/run/scope 同 digest 不重复写）。"""
    rows: List[EvalTrace] = []
    existing = (await db.execute(
        select(EvalTrace).where(EvalTrace.eval_run_item_id == item_id)
    )).scalars().all()
    known = {(str(row.run_id or ""), row.scope): row.trace_digest for row in existing}
    for turn_index, trace in enumerate(trial_traces):
        payload = sanitize_payload(trace)
        digest = _digest(payload)
        run_id = str(trace.get("run_id") or "")
        if known.get((run_id, "run")) == digest:
            continue
        row = EvalTrace(
            eval_run_item_id=item_id,
            run_id=run_id or None,
            turn_index=turn_index,
            scope="run",
            source="platform_event_adapter",
            trace_schema_version=TRACE_SCHEMA_VERSION,
            trace_payload=payload,
            trace_digest=digest,
            redaction_status="redacted",
            trace_metadata={
                "run_status": trace.get("run_status"),
                "model_calls": (trace.get("budget") or {}).get("model_calls"),
                "tool_calls": (trace.get("budget") or {}).get("tool_calls"),
            },
        )
        db.add(row)
        rows.append(row)
    if trial_traces:
        aggregate = sanitize_payload({
            "schema_version": TRACE_SCHEMA_VERSION,
            "input": trial_traces[0].get("deepeval_trace", {}).get("input"),
            "output": trial_traces[-1].get("final_text"),
            "runs": [
                {
                    "run_id": trace.get("run_id"),
                    "status": trace.get("run_status"),
                    "plan": trace.get("plan") or [],
                    "tools": [
                        {"tool_name": call.get("tool_name"),
                         "status": call.get("status")}
                        for call in (trace.get("tool_chain") or [])[:100]
                    ],
                }
                for trace in trial_traces
            ],
        })
        digest = _digest(aggregate)
        if known.get(("", "trial")) != digest:
            row = EvalTrace(
                eval_run_item_id=item_id,
                run_id=None,
                turn_index=0,
                scope="trial",
                source="platform_event_adapter",
                trace_schema_version=TRACE_SCHEMA_VERSION,
                trace_payload=aggregate,
                trace_digest=digest,
                redaction_status="redacted",
                trace_metadata={"runs": len(trial_traces)},
            )
            db.add(row)
            rows.append(row)
    await db.flush()
    return rows


def latest_trial_trace(traces: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """选择用于 DeepEval 指标的 Trace（多轮优先 Trial 级聚合，单轮取 Run）。"""
    if not traces:
        return None
    if len(traces) == 1:
        return traces[0].get("deepeval_trace")
    root = _span(
        "trial", "agent",
        input_value=traces[0].get("deepeval_trace", {}).get("input"),
        output_value=traces[-1].get("final_text"),
        children=[trace.get("deepeval_trace") for trace in traces
                  if trace.get("deepeval_trace")],
    )
    return root
