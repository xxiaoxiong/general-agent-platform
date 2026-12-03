"""权威状态适配器：Goal / Work / Team / Document（任务书 §5.2 / §5.5）。

原则：**权威状态与记忆索引分离**。适配器只从现有权威记录（Task Board /
Tool Ledger / Goal / WorkPlan / Research / Session / Workspace）提取只读事实，
不合并、不改写各自状态，也不复制完整会话。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Mapping, Optional, Sequence

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent import AgentRunEvent, AgentToolExecution

from ..persistence import CheckpointerFactory, make_run_config

logger = logging.getLogger("ai_plat.context_manager")

_TODO_STATUSES = {"pending", "in_progress", "completed"}
_FILE_TOOLS = frozenset({"write_file", "edit_file"})
_SANDBOX_ROOTS = frozenset({"tool_results", "tool-outputs"})


def continuation_todos(raw: Any) -> List[Dict[str, str]]:
    return [
        {"content": row["content"].strip()[:400], "status": row["status"]}
        for row in (raw[:64] if isinstance(raw, list) else ())
        if isinstance(row, dict)
        and isinstance(row.get("status"), str)
        and row["status"] in _TODO_STATUSES
        and isinstance(row.get("content"), str)
        and row["content"].strip()
    ]


async def read_task_board_todos(
    db: AsyncSession, thread_id: str, run_id: str, user_id: int,
) -> List[Dict[str, str]]:
    """读取当前 Run 的 Task Board（DeepAgents todos）快照。

    只接受归属于该 Run 且用户可读的 Checkpoint；否则回退到 Run Event 中
    最后一次 PLAN_UPDATED 载荷（旧快照/已清理场景）。
    """
    try:
        async with asyncio.timeout(2):
            saver = await CheckpointerFactory.get().get_checkpointer()
            record = await saver.aget_tuple(make_run_config(thread_id, run_id, user_id))
    except Exception:  # noqa: BLE001 Checkpoint 不可用不阻断快照
        record = None
    if record and record.metadata.get("run_id") == run_id and record.metadata.get("user_id") == user_id:
        todos = record.checkpoint.get("channel_values", {}).get("todos")
        for _, channel, value in record.pending_writes or []:
            if channel == "todos":
                todos = value
        return continuation_todos(todos)
    from ..events import PLAN_UPDATED

    event = await db.scalar(select(AgentRunEvent.payload).where(
        AgentRunEvent.run_id == run_id, AgentRunEvent.event_type == PLAN_UPDATED,
    ).order_by(AgentRunEvent.sequence.desc()).limit(1))
    return continuation_todos((event or {}).get("todos"))


def _workspace_path(value: Any) -> str:
    path = str(value or "").strip()
    if not path:
        return ""
    if path.startswith("/"):
        return path
    return f"/workspace/{path.lstrip('./')}"


async def collect_ledger_state(
    db: AsyncSession, run_id: str,
) -> Dict[str, Any]:
    """工具账本 → 计划证据 / 产物 / 失败 / 未决副作用 / 水位。"""
    rows = (await db.execute(
        select(
            AgentToolExecution.id, AgentToolExecution.tool_name,
            AgentToolExecution.status, AgentToolExecution.args_snapshot,
            AgentToolExecution.error, AgentToolExecution.work_step_id,
        ).where(AgentToolExecution.run_id == run_id).order_by(AgentToolExecution.id.asc())
    )).all()
    counts = {"succeeded": 0, "failed": 0, "unknown": 0, "needs_reconciliation": 0}
    files: List[str] = []
    commands: List[str] = []
    failures: List[str] = []
    side_effects: List[Dict[str, Any]] = []
    for row in rows:
        status = str(row.status or "")
        if status in counts:
            counts[status] += 1
        args = row.args_snapshot if isinstance(row.args_snapshot, dict) else {}
        if row.tool_name in _FILE_TOOLS and status == "succeeded":
            path = _workspace_path(args.get("file_path") or args.get("path"))
            if path and path not in files:
                files.append(path)
        if row.tool_name == "execute_command" and status == "succeeded":
            command = " ".join(str(args.get("command") or "").split())[:180]
            if command and command not in commands:
                commands.append(command)
        if status in {"failed", "unknown", "needs_reconciliation"}:
            text = f"工具 {row.tool_name}（{status}）：{str(row.error or '')[:200]}"
            if text not in failures:
                failures.append(text)
        if status in {"unknown", "needs_reconciliation"}:
            side_effects.append({
                "tool": str(row.tool_name),
                "action": str(
                    args.get("command") or args.get("url")
                    or args.get("path") or args.get("query") or ""
                )[:300],
                "status": status,
                "error": str(row.error or "")[:200],
                "evidence_refs": [f"tool_execution:{row.id}"],
            })
    return {
        "tool_calls": len(rows),
        "counts": counts,
        "files": files[-16:],
        "commands": commands[-8:],
        "failures": failures[-8:],
        "pending_side_effects": side_effects[-8:],
        "watermark": int(rows[-1].id) if rows else 0,
        "last_tool": str(rows[-1].tool_name) if rows else "",
    }


async def collect_research_facts(
    db: AsyncSession, run_id: str, session_id: Optional[int],
) -> Dict[str, Any]:
    """研究证据链 → 已验证事实（只读）。"""
    try:
        from app.models.research import ResearchClaim, ResearchPlan

        plan_row = (await db.execute(
            select(ResearchPlan).where(or_(
                ResearchPlan.run_id == run_id,
                ResearchPlan.session_id == session_id,
            )).order_by(ResearchPlan.id.desc()).limit(1)
        )).scalar_one_or_none()
        if plan_row is None:
            return {"facts": [], "watermark": ""}
        claims = (await db.execute(
            select(ResearchClaim).where(
                ResearchClaim.research_id == str(plan_row.research_id),
                ResearchClaim.status.in_(("supported", "verified", "conflicting")),
            ).order_by(ResearchClaim.id.asc()).limit(16)
        )).scalars().all()
        facts = [{
            "claim_id": str(claim.claim_id),
            "statement": str(claim.statement or "")[:400],
            "status": str(claim.status),
            "evidence_refs": list(claim.support_evidence or [])[:4],
        } for claim in claims]
        return {
            "facts": facts,
            "watermark": f"{plan_row.research_id}:{int(claims[-1].id) if claims else 0}",
        }
    except Exception:  # noqa: BLE001 研究表缺失不阻断快照
        logger.warning("读取研究事实失败（忽略）", exc_info=True)
        return {"facts": [], "watermark": ""}


async def collect_goal_state(
    db: AsyncSession, goal_id: str,
) -> Dict[str, Any]:
    """Goal Contract / Iteration → 决策与水位（只读）。"""
    if not goal_id:
        return {"decisions": [], "watermark": ""}
    try:
        from app.models.goal import GoalIteration

        iterations = (await db.execute(
            select(GoalIteration.iteration_no, GoalIteration.status, GoalIteration.result)
            .where(GoalIteration.goal_id == str(goal_id))
            .order_by(GoalIteration.iteration_no.desc()).limit(8)
        )).all()
        decisions = []
        for iteration_no, status, result in reversed(iterations):
            result = result if isinstance(result, dict) else {}
            decisions.append({
                "iteration": str(iteration_no),
                "status": str(status or ""),
                "reason": str(
                    result.get("reason") or result.get("stop_reason") or ""
                )[:300],
            })
        return {
            "decisions": decisions,
            "watermark": (
                f"{goal_id}:{iterations[0][0]}" if iterations else f"{goal_id}:0"
            ),
        }
    except Exception:  # noqa: BLE001 目标表缺失不阻断快照
        logger.warning("读取目标决策失败（忽略）", exc_info=True)
        return {"decisions": [], "watermark": ""}


def collect_work_plan_state(run: Any) -> Dict[str, Any]:
    """Work Orchestrator 计划（Run summary 中的权威结果）→ 计划项。"""
    summary = getattr(run, "summary", None) or {}
    work_plan = summary.get("work_plan") if isinstance(summary, dict) else None
    if not isinstance(work_plan, dict):
        return {"plan": [], "watermark": ""}
    steps = work_plan.get("steps") or []
    plan = []
    for step in steps:
        if not isinstance(step, Mapping):
            continue
        plan.append({
            "content": str(step.get("title") or step.get("description") or "")[:300],
            "status": str(step.get("status") or "pending")[:40],
            "evidence_refs": [
                str(item) for item in (step.get("evidence_refs") or [])[:4]
            ],
        })
    return {
        "plan": plan,
        "watermark": f"work_plan:{work_plan.get('plan_id') or ''}:{len(steps)}",
    }


def collect_document_state(run: Any) -> Dict[str, Any]:
    summary = getattr(run, "summary", None) or {}
    if not isinstance(summary, dict):
        return {"plan": [], "watermark": ""}
    stage = str(summary.get("last_document_stage") or "")
    if not stage:
        return {"plan": [], "watermark": ""}
    return {
        "plan": [{"content": f"文档阶段：{stage}", "status": "completed"}],
        "watermark": f"document:{stage}",
    }


def collect_team_state(run: Any) -> Dict[str, Any]:
    summary = getattr(run, "summary", None) or {}
    if not isinstance(summary, dict):
        return {"plan": [], "decisions": [], "watermark": ""}
    team = summary.get("team") if isinstance(summary.get("team"), dict) else {}
    tasks = team.get("tasks") if isinstance(team.get("tasks"), list) else []
    plan = [{
        "content": str(task.get("title") or task.get("task_id") or "")[:300],
        "status": str(task.get("status") or "pending")[:40],
        "evidence_refs": [
            f"team_artifact:{task.get('artifact_id')}"
        ] if task.get("artifact_id") else [],
    } for task in tasks if isinstance(task, Mapping)]
    return {
        "plan": plan,
        "decisions": [],
        "watermark": f"team:{team.get('team_run_id') or ''}:{len(tasks)}",
    }


def collect_acceptance_state(
    verification: Optional[Mapping[str, Any]],
) -> Dict[str, Any]:
    verification = verification if isinstance(verification, Mapping) else {}
    checks = [item for item in (verification.get("checks") or []) if isinstance(item, Mapping)]
    failures = [
        str(item.get("detail") or item.get("id") or "")[:300]
        for item in checks if item.get("passed") is False
    ]
    missing = [str(item)[:300] for item in (verification.get("missing_items") or [])]
    artifacts = [
        dict(item) for item in (verification.get("artifacts") or [])
        if isinstance(item, Mapping) and item.get("path")
    ]
    return {
        "failures": failures,
        "blockers": missing,
        "artifacts": artifacts,
        "watermark": str(verification.get("stop_reason") or verification.get("status") or ""),
    }


def source_watermarks(
    *,
    task_board: Sequence[Mapping[str, Any]],
    ledger: Mapping[str, Any],
    research: Mapping[str, Any],
    goal: Mapping[str, Any],
    work: Mapping[str, Any],
    document: Mapping[str, Any],
    team: Mapping[str, Any],
    session_id: Optional[int],
    extra: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    completed = sum(
        1 for item in task_board if str(item.get("status") or "") == "completed"
    )
    marks: Dict[str, Any] = {
        "task_board": f"items:{len(task_board)}:completed:{completed}",
        "tool_ledger": f"max_id:{int(ledger.get('watermark') or 0)}",
        "research": str(research.get("watermark") or ""),
        "goal": str(goal.get("watermark") or ""),
        "work_plan": str(work.get("watermark") or ""),
        "document": str(document.get("watermark") or ""),
        "team": str(team.get("watermark") or ""),
        "session": str(session_id or ""),
    }
    if extra:
        marks.update({str(key): value for key, value in extra.items()})
    return {key: value for key, value in marks.items() if value not in ("", None)}
