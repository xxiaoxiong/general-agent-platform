"""Working Context 快照：构建、版本、CAS 持久化与恢复核验（任务书 §5.2.3）。

- ``AgentRun.summary.working_context`` 保留最新快照（快速读取）；
- ``agent_run_context_snapshots`` 保存版本历史（可追溯、可回滚）；
- 写入使用 ``(run_id, version)`` 唯一约束做 CAS，避免并发覆盖新快照；
- 恢复时先读最新快照，再核对来源水位；过期/缺失时从权威记录增量重建。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
import time
from typing import Any, Dict, Mapping, Optional

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.agent import AgentRun
from app.models.context_snapshot import AgentRunContextSnapshot

from ..context import RuntimeContext
from ..working_context import SCHEMA_VERSION, build_context, digest_of
from .adapters import (
    collect_acceptance_state,
    collect_document_state,
    collect_goal_state,
    collect_ledger_state,
    collect_research_facts,
    collect_team_state,
    collect_work_plan_state,
    read_task_board_todos,
    source_watermarks,
)

logger = logging.getLogger("ai_plat.context_manager")

# 这些原因视为关键里程碑，必须立即落盘（不受节流限制）
MILESTONE_REASONS = frozenset({
    "plan_changed", "decision", "fact_verified", "artifact", "tool_failure",
    "side_effect_unknown", "milestone", "compaction", "pause", "interrupt",
    "resume", "final",
})


def enabled() -> bool:
    return bool(getattr(settings, "CONTEXT_MANAGER_ENABLED", True))


def run_id_of(run: Any) -> str:
    """兼容 RunHandle（run_id）与 AgentRun ORM（id）。"""
    return str(getattr(run, "run_id", None) or getattr(run, "id", "") or "")


def _workspace_relative(path: str) -> Optional[str]:
    """把工作区虚拟路径规范化为相对路径；非工作区路径不做本地核验。"""
    raw = str(path or "").strip().replace("\\", "/")
    if not raw:
        return None
    if raw.startswith("/workspace/"):
        raw = raw[len("/workspace/"):]
    elif raw.startswith("/"):
        return None
    raw = raw.lstrip("/")
    parts = raw.split("/")
    if not raw or any(part in {"", ".", ".."} for part in parts):
        return None
    return raw


async def _session_project_id(db: AsyncSession, session_id: Any) -> int:
    if not session_id:
        return 0
    try:
        from app.models.agent import AgentSession

        session = await db.get(AgentSession, int(session_id))
        return int(getattr(session, "project_id", 0) or 0) if session else 0
    except Exception:  # noqa: BLE001 表缺失/会话不存在不阻断恢复
        return 0


async def _project_sandbox(db: AsyncSession, session_id: Any):
    """会话所属项目的 Sandbox（没有项目会话则返回 None）。"""
    project_id = await _session_project_id(db, session_id)
    if not project_id:
        return None
    try:
        from app.models.sandbox import SandboxInstance, Workspace

        return (await db.execute(
            select(SandboxInstance)
            .join(Workspace, SandboxInstance.workspace_id == Workspace.id)
            .where(
                Workspace.project_id == project_id,
                Workspace.deleted_at.is_(None),
            )
            .order_by(SandboxInstance.id.desc())
            .limit(1)
        )).scalar_one_or_none()
    except Exception:  # noqa: BLE001 沙箱表缺失/异常不阻断恢复
        logger.warning("读取会话 Sandbox 失败（忽略）", exc_info=True)
        return None


async def _session_sandbox_generation(db: AsyncSession, session_id: Any) -> str:
    """记录 Sandbox generation 水位：容器重建后旧快照必须视为过期。"""
    sandbox = await _project_sandbox(db, session_id)
    if sandbox is None:
        return ""
    return f"generation:{int(sandbox.generation or 0)}"


async def _read_artifact_bytes(
    run: Any,
    path: str,
    *,
    project_id: int = 0,
    sandbox: Any = None,
) -> tuple[str, Optional[bytes]]:
    """读取产物内容用于 SHA256 复核。

    返回 ``(status, data)``：``ok`` / ``missing`` / ``unverifiable``。
    非项目会话读取宿主机工作区；项目会话通过 Sandbox Agent 读取。
    """
    relative = _workspace_relative(path)
    if relative is None:
        return "unverifiable", None
    if project_id:
        if not bool(getattr(settings, "SANDBOX_ENABLED", False)):
            return "unverifiable", None
        if sandbox is None:
            return "unverifiable", None
        try:
            from app.services.sandbox import agent_client

            async with asyncio.timeout(3):
                payload = await agent_client.read_raw(
                    int(sandbox.id), f"/workspace/{relative}",
                )
            return "ok", base64.b64decode(payload.get("content_b64") or "")
        except Exception as exc:  # noqa: BLE001 沙箱不可用时不伪造结论
            message = str(exc)
            if "404" in message or "不存在" in message or "not found" in message.lower():
                return "missing", None
            logger.info("Sandbox 产物核验失败 run=%s path=%s", run_id_of(run), path)
            return "unverifiable", None

    from ..backends import workspace_root

    root = os.path.abspath(workspace_root(
        int(getattr(run, "user_id", 0) or 0),
        int(getattr(run, "agent_id", 0) or 0),
        getattr(run, "session_id", None),
    ))
    absolute = os.path.abspath(os.path.join(root, relative))
    try:
        if os.path.commonpath([root, absolute]) != root:
            return "unverifiable", None
    except ValueError:
        return "unverifiable", None
    if not os.path.isfile(absolute):
        return "missing", None
    try:
        with open(absolute, "rb") as handle:
            return "ok", handle.read(8 * 1024 * 1024)
    except OSError:
        return "unverifiable", None


async def _verify_artifacts(
    db: AsyncSession, run: Any, snapshot: Mapping[str, Any],
) -> Dict[str, Any]:
    """恢复前复核带 SHA256 的冻结产物是否存在且未变化（任务书 §5.2.3）。"""
    checked = 0
    missing: list[str] = []
    changed: list[str] = []
    unverifiable: list[str] = []
    project_id = await _session_project_id(db, getattr(run, "session_id", None))
    sandbox = (
        await _project_sandbox(db, getattr(run, "session_id", None))
        if project_id else None
    )
    for item in list(snapshot.get("artifacts") or [])[:32]:
        if not isinstance(item, Mapping):
            continue
        digest = str(item.get("sha256") or "").strip().lower()
        path = str(item.get("path") or "").strip()
        if len(digest) != 64 or not path:
            # 无冻结哈希的中间文件由 Tool Ledger 水位负责，不做内容复核
            continue
        status, data = await _read_artifact_bytes(
            run, path, project_id=project_id, sandbox=sandbox,
        )
        if status == "missing":
            missing.append(path[:240])
            continue
        if status != "ok" or data is None:
            unverifiable.append(path[:240])
            continue
        checked += 1
        if hashlib.sha256(data).hexdigest() != digest:
            changed.append(path[:240])
    return {
        "checked": checked,
        "missing": missing,
        "changed": changed,
        "unverifiable": unverifiable,
        "stale_sources": (
            [f"artifact_missing:{path}" for path in missing]
            + [f"artifact_changed:{path}" for path in changed]
        ),
    }



async def build_snapshot(
    run: Any,
    *,
    ctx: Optional[RuntimeContext] = None,
    verification: Optional[Mapping[str, Any]] = None,
    usage: Optional[Mapping[str, Any]] = None,
    db: Optional[AsyncSession] = None,
) -> Optional[Dict[str, Any]]:
    """从权威记录重建结构化 Working Context（不复制完整会话）。"""
    if db is not None:
        return await _build_snapshot_with_db(db, run, ctx=ctx, verification=verification, usage=usage)
    try:
        async with AsyncSessionLocal() as session:
            return await _build_snapshot_with_db(
                session, run, ctx=ctx, verification=verification, usage=usage,
            )
    except Exception:  # noqa: BLE001 快照失败不阻断收尾
        logger.warning("run %s Working Context 构建失败", run_id_of(run) or "?", exc_info=True)
        return None


async def _build_snapshot_with_db(
    db: AsyncSession,
    run: Any,
    *,
    ctx: Optional[RuntimeContext],
    verification: Optional[Mapping[str, Any]],
    usage: Optional[Mapping[str, Any]],
) -> Dict[str, Any]:
    summary = getattr(run, "summary", None) or {}
    verification = verification if isinstance(verification, Mapping) else {}
    goal_contract = getattr(ctx, "goal_contract", None) or {}
    task_contract = getattr(ctx, "task_contract", None)
    goal = str(
        goal_contract.get("objective")
        or (getattr(task_contract, "goal", "") if task_contract is not None else "")
        or _request_from_input(run)
        or ""
    )
    constraints = [
        str(item)[:300] for item in (
            goal_contract.get("constraints")
            or getattr(task_contract, "constraints", None)
            or []
        )
    ][:8]
    acceptance = [
        str(item)[:300] for item in (
            goal_contract.get("acceptance_criteria")
            or getattr(task_contract, "acceptance_criteria", None)
            or getattr(task_contract, "completion_checks", None)
            or []
        )
    ][:10]

    progress: Dict[str, Any] = {
        key: usage.get(key)
        for key in (
            "tool_calls", "model_calls", "tokens_generated", "input_tokens",
            "steps", "elapsed_seconds",
        )
        if isinstance(usage, Mapping) and usage.get(key) is not None
    }

    run_id = run_id_of(run)
    task_board = await read_task_board_todos(
        db, str(getattr(run, "thread_id", "")), run_id,
        int(getattr(run, "user_id", 0) or 0),
    )
    ledger = await collect_ledger_state(db, run_id)
    research = await collect_research_facts(
        db, run_id, getattr(run, "session_id", None),
    )
    goal_state = await collect_goal_state(
        db, str(goal_contract.get("goal_id") or "")
    )
    work_state = collect_work_plan_state(run)
    document_state = collect_document_state(run)
    team_state = collect_team_state(run)
    acceptance_state = collect_acceptance_state(verification)

    # 计划优先使用 WorkPlan / Team / Document 的权威步骤；否则回退 Task Board
    plan = work_state["plan"] or team_state["plan"] or document_state["plan"] or [
        {"content": item["content"], "status": item["status"]}
        for item in task_board
    ]
    completed = [
        str(item["content"])[:200] for item in task_board
        if item.get("status") == "completed"
    ][:8]
    running = [
        str(item["content"])[:200] for item in task_board
        if item.get("status") != "completed"
    ][:8]
    if completed:
        progress["completed"] = completed
    if running:
        progress["running"] = running
    if ledger.get("files"):
        progress["files"] = list(ledger["files"])
    if ledger.get("commands"):
        progress["commands"] = list(ledger["commands"])
    if ledger.get("tool_calls") is not None:
        progress.setdefault("tool_calls", ledger["tool_calls"])

    next_actions = [str(item)[:300] for item in (verification.get("missing_items") or [])][:8]
    for item in task_board:
        if item.get("status") != "completed":
            action = str(item.get("content") or "")[:200]
            if action and action not in next_actions:
                next_actions.append(action)
    for item in plan:
        if str(item.get("status") or "") not in {"completed", "done"}:
            action = str(item.get("content") or "")[:200]
            if action and action not in next_actions:
                next_actions.append(action)

    failures = list(acceptance_state["failures"]) + list(ledger["failures"])
    side_effects = list(ledger["pending_side_effects"])
    blockers = list(acceptance_state["blockers"])

    artifacts: list[Dict[str, Any]] = []
    verified_paths = set()
    for item in acceptance_state["artifacts"]:
        entry = dict(item)
        entry["verified"] = "true"
        artifacts.append(entry)
        verified_paths.add(str(item.get("path") or ""))
    for path in ledger.get("files") or []:
        if path and path not in verified_paths:
            artifacts.append({
                "path": path,
                "verified": "tool_receipt",
                "evidence_refs": [f"ledger:max_id:{ledger.get('watermark')}"],
            })

    marks = source_watermarks(
        task_board=task_board,
        ledger=ledger,
        research=research,
        goal=goal_state,
        work=work_state,
        document=document_state,
        team=team_state,
        session_id=getattr(run, "session_id", None),
        extra={
            "verification": acceptance_state["watermark"],
            # 项目会话的 Sandbox generation：容器重建后旧快照必须重建
            "sandbox": await _session_sandbox_generation(
                db, getattr(run, "session_id", None),
            ),
        },
    )

    previous = summary.get("working_context") if isinstance(summary, Mapping) else None
    if not (isinstance(previous, Mapping) and previous.get("goal")):
        # 恢复场景：进程内 RunHandle 可能没有 summary（新 Worker 从 DB 恢复），
        # 但快照版本历史仍以 DB 为权威。读取最新版本，保持 version / digest /
        # diff 连续，避免从 version=1 重新开始导致 CAS 连续冲突。
        try:
            latest = (await db.execute(
                select(AgentRunContextSnapshot.snapshot)
                .where(AgentRunContextSnapshot.run_id == run_id)
                .order_by(AgentRunContextSnapshot.version.desc())
                .limit(1)
            )).scalar_one_or_none()
            if isinstance(latest, Mapping) and latest.get("goal"):
                previous = dict(latest)
        except Exception:  # noqa: BLE001 读取历史失败时按首次生成处理
            logger.warning("run %s 读取最新快照失败（按首次生成处理）", run_id,
                           exc_info=True)
    return build_context(
        goal=goal,
        constraints=constraints,
        acceptance_criteria=acceptance,
        plan=plan,
        verified_facts=research.get("facts") or [],
        decisions=goal_state.get("decisions") or [],
        progress=progress,
        failures=failures,
        blockers=blockers,
        pending_side_effects=side_effects,
        next_actions=next_actions,
        artifacts=artifacts,
        source_watermarks=marks,
        previous=previous if isinstance(previous, dict) else None,
    )


def _request_from_input(run: Any) -> str:
    payload = getattr(run, "input_payload", None) or {}
    for item in reversed(payload.get("messages") or []):
        if isinstance(item, Mapping) and item.get("role") == "user":
            return str(item.get("content") or "")[:600]
    return ""


async def persist_snapshot(
    db: AsyncSession,
    run_id: str,
    snapshot: Dict[str, Any],
    *,
    reason: str = "milestone",
    worker_id: Optional[str] = None,
    lease_version: Optional[int] = None,
    max_retries: int = 3,
) -> Optional[Dict[str, Any]]:
    """CAS 写入快照版本历史，并更新 Run.summary 的最新快照入口。

    内容 digest 与最新版本一致时不新增版本（幂等：收尾重复调用不膨胀历史）。
    """
    digest = str(snapshot.get("digest") or digest_of(snapshot))
    latest = (await db.execute(
        select(AgentRunContextSnapshot.version, AgentRunContextSnapshot.digest)
        .where(AgentRunContextSnapshot.run_id == str(run_id))
        .order_by(AgentRunContextSnapshot.version.desc())
        .limit(1)
    )).first()
    if latest is not None and str(latest[1] or "") == digest:
        snapshot["version"] = int(latest[0])
        await _update_run_summary(
            db, run_id, snapshot, worker_id=worker_id, lease_version=lease_version,
        )
        return snapshot
    latest_version = int(latest[0]) if latest is not None else 0
    for attempt in range(max(1, max_retries)):
        # 版本以 DB 历史为权威：即使内存中的 snapshot.version 已过期
        # （例如恢复后 RunHandle.summary 为空），也从最新版本继续递增。
        version = max(int(snapshot.get("version") or 1), latest_version + 1) + attempt
        row = AgentRunContextSnapshot(
            run_id=str(run_id),
            version=version,
            digest=str(snapshot.get("digest") or digest_of(snapshot)),
            reason=str(reason or "milestone")[:64],
            snapshot=snapshot,
            source_watermarks=dict(snapshot.get("source_watermarks") or {}),
            summary="；".join(str(item) for item in (snapshot.get("changes") or []))[:2000],
        )
        try:
            async with db.begin_nested():
                db.add(row)
                await db.flush()
        except IntegrityError:
            try:
                db.expunge(row)
            except Exception:  # noqa: BLE001
                pass
            logger.info(
                "run %s 快照版本 %s 已被并发写入，重新读取最新版本", run_id, version,
            )
            continue
        snapshot["version"] = version
        await _update_run_summary(
            db, run_id, snapshot,
            worker_id=worker_id, lease_version=lease_version,
        )
        try:
            from app.observability import metrics

            metrics.inc_context_snapshot(reason)
        except Exception:  # noqa: BLE001
            pass
        return snapshot
    logger.warning("run %s 快照 CAS 连续冲突，放弃本次增量写入", run_id)
    return None


async def _update_run_summary(
    db: AsyncSession,
    run_id: str,
    snapshot: Dict[str, Any],
    *,
    worker_id: Optional[str],
    lease_version: Optional[int],
) -> bool:
    conditions = [AgentRun.id == run_id]
    if worker_id is not None:
        conditions.append(AgentRun.worker_id == worker_id)
    if lease_version is not None:
        conditions.append(AgentRun.lease_version == int(lease_version))
    row = (await db.execute(
        select(AgentRun.summary).where(*conditions).with_for_update()
    )).first()
    if row is None:
        logger.info("run %s 快照跳过：执行权已易主（fencing）", run_id)
        return False
    summary = dict(row[0] or {})
    summary["working_context"] = snapshot
    await db.execute(
        update(AgentRun)
        .where(*conditions)
        .values(summary=summary),
        execution_options={"synchronize_session": False},
    )
    return True


async def maybe_save_snapshot(
    run: Any,
    ctx: Optional[RuntimeContext],
    *,
    reason: str = "periodic",
    verification: Optional[Mapping[str, Any]] = None,
    usage: Optional[Mapping[str, Any]] = None,
    force: bool = False,
) -> Optional[Dict[str, Any]]:
    """关键事件触发 + 合并刷盘：不每个 Token / 普通消息写库。"""
    if not enabled():
        return None
    now = time.monotonic()
    stats = getattr(ctx, "context_stats", None) if ctx is not None else None
    if not isinstance(stats, dict):
        stats = {}
        if ctx is not None:
            ctx.context_stats = stats
    last_at = float(stats.get("_snapshot_saved_at") or 0.0)
    last_steps = int(stats.get("_snapshot_saved_steps") or 0)
    interval = max(0.0, float(getattr(
        settings, "CONTEXT_SNAPSHOT_MIN_INTERVAL_SECONDS", 20.0) or 0.0))
    max_interval = max(interval, float(getattr(
        settings, "CONTEXT_SNAPSHOT_MAX_INTERVAL_SECONDS", 120.0) or 120.0))
    every_steps = max(1, int(getattr(
        settings, "CONTEXT_SNAPSHOT_EVERY_STEPS", 12) or 12))
    steps = int(getattr(ctx, "steps", 0) or 0) if ctx is not None else 0
    milestone = reason in MILESTONE_REASONS
    if not force and not milestone:
        if now - last_at < interval:
            return None
        if steps - last_steps < every_steps and now - last_at < max_interval:
            return None

    snapshot = await build_snapshot(
        run, ctx=ctx, verification=verification, usage=usage,
    )
    if not snapshot:
        return None
    try:
        async with AsyncSessionLocal() as db:
            saved = await persist_snapshot(
                db, run_id_of(run), snapshot, reason=reason,
                worker_id=(
                    str(getattr(run, "worker_id"))
                    if getattr(run, "worker_id", None) else None
                ),
                lease_version=getattr(run, "lease_version", None),
            )
            await db.commit()
        if saved is not None:
            stats["_snapshot_saved_at"] = now
            stats["_snapshot_saved_steps"] = steps
            stats["working_context_version"] = int(saved.get("version") or 0)
            stats["working_context_reason"] = reason
            if isinstance(getattr(run, "summary", None), dict):
                run.summary = {**run.summary, "working_context": saved}
            # 终态后不再追加事件：Run 失败后的最后一个事件必须是 run_failed，
            # 文档重试等流程按 last_event_seq == run_failed 校验续跑资格。
            from ..lifecycle import TERMINAL_STATUSES

            if getattr(run, "status", None) not in TERMINAL_STATUSES:
                await _emit_snapshot_event(ctx, saved, reason)
        return saved
    except Exception:  # noqa: BLE001 增量快照失败不阻断执行
        logger.warning("run %s 增量 Working Context 落盘失败（忽略）",
                       run_id_of(run) or "?", exc_info=True)
        return None


async def _emit_snapshot_event(
    ctx: Optional[RuntimeContext], snapshot: Mapping[str, Any], reason: str,
) -> None:
    bus = getattr(ctx, "event_bus", None) if ctx is not None else None
    if bus is None:
        return
    try:
        from ..events import RuntimeEvent

        await bus.publish(RuntimeEvent(
            type="context.snapshot_saved",
            run_id=str(getattr(ctx, "run_id", "")),
            data={
                "version": int(snapshot.get("version") or 0),
                "digest": str(snapshot.get("digest") or "")[:32],
                "reason": reason,
                "changes": list(snapshot.get("changes") or [])[:8],
                "source_watermarks": snapshot.get("source_watermarks") or {},
            },
        ))
    except Exception:  # noqa: BLE001 事件失败不影响执行
        logger.warning("context.snapshot_saved 事件发布失败", exc_info=True)


async def verify_snapshot(
    db: AsyncSession,
    run: Any,
    snapshot: Mapping[str, Any] | None,
) -> Dict[str, Any]:
    """恢复前核验快照来源水位；过期/缺失返回 stale_sources 供增量重建。"""
    if not isinstance(snapshot, Mapping) or not snapshot.get("goal"):
        return {"valid": False, "stale_sources": ["missing_snapshot"]}
    if int(snapshot.get("schema_version") or 0) > SCHEMA_VERSION:
        return {"valid": False, "stale_sources": ["schema_too_new"]}
    if str(snapshot.get("digest") or "") and snapshot.get("digest") != digest_of(dict(snapshot)):
        return {"valid": False, "stale_sources": ["digest_mismatch"]}

    marks = snapshot.get("source_watermarks") or {}
    stale: list[str] = []
    ledger = await collect_ledger_state(db, run_id_of(run))
    recorded_ledger = str(marks.get("tool_ledger") or "")
    current_ledger = f"max_id:{int(ledger.get('watermark') or 0)}"
    if recorded_ledger and recorded_ledger != current_ledger:
        stale.append("tool_ledger")

    todos = await read_task_board_todos(
        db, str(getattr(run, "thread_id", "")), run_id_of(run),
        int(getattr(run, "user_id", 0) or 0),
    )
    recorded_board = str(marks.get("task_board") or "")
    completed = sum(1 for item in todos if item.get("status") == "completed")
    current_board = f"items:{len(todos)}:completed:{completed}"
    if recorded_board and recorded_board != current_board:
        stale.append("task_board")

    recorded_sandbox = str(marks.get("sandbox") or "")
    if recorded_sandbox:
        current_sandbox = await _session_sandbox_generation(
            db, getattr(run, "session_id", None),
        )
        if current_sandbox != recorded_sandbox:
            stale.append("sandbox")

    artifacts = await _verify_artifacts(db, run, snapshot)
    stale.extend(artifacts["stale_sources"])
    return {
        "valid": not stale,
        "stale_sources": stale,
        "artifacts_checked": artifacts["checked"],
        "artifacts_unverifiable": artifacts["unverifiable"][:8],
    }
