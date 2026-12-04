"""Evaluation Orchestrator：Trial 证据 → 引擎执行 → Quality Gate → 结果落库。

职责边界（任务书 §4 / §9）：
- 不执行 Agent；只消费已完成的执行事实、Trace 与产物；
- 按 Metric Profile 顺序调用 Engine Registry；
- 指标失败只影响 Grade / Outcome 语义，不改变 AgentRun 状态；
- 结果同时写入 EvalRunItem 字段与独立 EvalGrade(kind=metric)。
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.evaluation import EvalGrade, EvalRun, EvalRunItem, EvalTrace

from .adapters.dataset_adapter import normalize_dataset_metadata
from .adapters.trace_adapter import collect_trial_traces, persist_trial_traces
from .engines.base import MetricExecutionContext, MetricResult
from .engines.registry import get_registry
from .profiles.schema import MetricProfileSnapshot, MetricSpec
from .quality_gate import evaluate_quality_gate
from .result_normalizer import metric_grade_rows, normalize_trial_result

logger = logging.getLogger(__name__)


def _turn_messages(turn_stats: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    messages: List[Dict[str, str]] = []
    for turn in turn_stats:
        text = str(turn.get("input") or "")
        output = str(turn.get("output") or "")
        if text:
            messages.append({"role": "user", "content": text})
        if output:
            messages.append({"role": "assistant", "content": output})
    return messages


def _merge_tool_calls(traces: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    calls: List[Dict[str, Any]] = []
    for trace in traces:
        run_id = str(trace.get("run_id") or "")
        for call in trace.get("tool_chain") or []:
            calls.append({**dict(call), "run_id": run_id})
    return calls


def _derive_retrieval_context(tool_calls: List[Dict[str, Any]]) -> List[str]:
    """无显式 retrieval_context 时，从检索类工具的成功结果推导真实证据。"""
    markers = ("search", "retriev", "knowledge", "rag", "query_doc",
               "web_search", "browse")
    contexts: List[str] = []
    for call in tool_calls:
        name = str(call.get("tool_name") or "").lower()
        if not any(marker in name for marker in markers):
            continue
        if str(call.get("status") or "") != "succeeded":
            continue
        result = call.get("result")
        text = (json.dumps(result, ensure_ascii=False, default=str)
                if isinstance(result, (dict, list)) else str(result or ""))
        if text.strip():
            contexts.append(text[:4000])
    return contexts[:20]


async def build_metric_context(
    db: AsyncSession,
    *,
    eval_run: EvalRun,
    item: EvalRunItem,
    profile_version_id: Optional[int],
) -> MetricExecutionContext:
    stats = dict(item.stats or {})
    turn_stats = [dict(turn) for turn in (stats.get("turns") or [])]
    run_ids: List[str] = []
    if item.run_id:
        run_ids.append(str(item.run_id))
    for turn in turn_stats:
        run_id = turn.get("run_id")
        if run_id and str(run_id) not in run_ids:
            run_ids.append(str(run_id))
    traces = await collect_trial_traces(
        db, run_ids=run_ids, input_text=item.snap_input or "",
        output_text=item.actual_output or "")
    metadata = normalize_dataset_metadata(dict(item.snap_meta or {}))
    plan: List[Dict[str, Any]] = []
    team: Dict[str, Any] = {}
    for trace in traces:
        if not plan and trace.get("plan"):
            plan = list(trace.get("plan") or [])
        if not team and trace.get("team"):
            team = dict(trace.get("team") or {})
    verification = (
        stats.get("verification")
        or next((trace.get("summary", {}).get("verification")
                 for trace in traces
                 if isinstance(trace.get("summary"), dict)
                 and trace["summary"].get("verification")), {})
    )
    tool_calls = _merge_tool_calls(traces)
    retrieval_context = list(metadata.get("retrieval_context") or [])
    if not retrieval_context:
        retrieval_context = _derive_retrieval_context(tool_calls)
    return MetricExecutionContext(
        eval_run_id=eval_run.id,
        trial_id=item.id,
        dataset_id=item.dataset_id or eval_run.dataset_id,
        dataset_item_id=item.dataset_item_id,
        agent_id=eval_run.agent_id,
        agent_version_id=eval_run.agent_version_id,
        suite_version_id=eval_run.suite_version_id,
        metric_profile_version_id=profile_version_id,
        run_ids=run_ids,
        input=item.snap_input or "",
        expected_output=item.snap_expected or "",
        criteria=item.snap_criteria or "",
        actual_output=item.actual_output or "",
        tool_calls=tool_calls,
        expected_tools=list(metadata.get("expected_tools") or []),
        available_tools=list(metadata.get("available_tools") or []),
        expected_tool_arguments=dict(metadata.get("expected_tool_arguments") or {}),
        retrieval_context=retrieval_context,
        artifacts=list(stats.get("artifacts") or []),
        platform_verification=dict(verification or {}),
        traces=traces,
        plan=plan,
        turns=_turn_messages(turn_stats),
        team=team,
        execution_status=item.execution_status or "succeeded",
        sensitive_data_policy={"redaction": "platform_default"},
        stats=stats,
        metadata={
            **metadata,
            "turn_count": len(turn_stats),
            "scoring_method": item.snap_scoring_method,
            "scoring_config": dict(item.snap_scoring_config or {}),
            "trial_index": item.trial_index,
            "trajectory_scope": ("trial" if len(turn_stats) > 1 else "run"),
        },
        workspace_text=str(stats.get("workspace_text") or ""),
    )


async def run_metrics(
    db: AsyncSession,
    *,
    context: MetricExecutionContext,
    profile: MetricProfileSnapshot,
    engine_mode: str,
) -> List[MetricResult]:
    registry = get_registry(db)
    results: List[MetricResult] = []
    for spec in profile.metrics:
        if not spec.enabled:
            continue
        engine = registry.get(spec.engine)
        if engine is None:
            results.append(MetricResult(
                metric_key=spec.key,
                metric_name=spec.metric or spec.key,
                engine=spec.engine,
                status="error",
                metric_version=spec.metric_version,
                threshold=spec.threshold,
                error=f"未注册的指标引擎: {spec.engine}",
            ))
            continue
        try:
            result = await engine.evaluate(context, spec)
        except Exception as exc:  # noqa: BLE001 引擎故障不得中断评测
            logger.exception("指标 %s 执行异常", spec.key)
            result = MetricResult(
                metric_key=spec.key,
                metric_name=spec.metric or spec.key,
                engine=spec.engine,
                status="error",
                metric_version=spec.metric_version,
                threshold=spec.threshold,
                error=f"指标执行异常: {str(exc)[:500]}",
            )
        result.profile_version_id = context.metric_profile_version_id
        results.append(result)
    return results


def _apply_legacy_llm_guard(
    results: List[MetricResult], profile: MetricProfileSnapshot,
    legacy_outcome: Optional[str],
) -> None:
    """Shadow 模式：旧确定性硬失败不允许被新 LLM 指标高分掩盖。"""
    if legacy_outcome != "fail":
        return
    platform_failed = any(
        result.engine == "platform" and result.passed is False
        for result in results
    )
    if platform_failed:
        return
    # 旧路径硬失败但新平台证据缺失时，追加一个硬失败指标，避免 Outcome 被翻转为 pass
    results.append(MetricResult(
        metric_key="legacy_hard_failure",
        metric_name="legacy_hard_failure",
        engine="platform",
        status="failed",
        score=0.0,
        passed=False,
        reason="旧评分路径判定为硬失败（Shadow 模式只采用旧结果）",
        detail={"shadow_guard": True},
    ))


async def evaluate_trial_with_profile(
    db: AsyncSession,
    *,
    eval_run: EvalRun,
    item: EvalRunItem,
    profile: MetricProfileSnapshot,
    profile_version_id: Optional[int],
    engine_mode: str,
    legacy_outcome: Optional[str] = None,
    legacy_detail: Optional[Dict[str, Any]] = None,
    persist_traces: bool = True,
) -> Dict[str, Any]:
    """执行新引擎评测并写入独立 Metric Grade；返回规范化结果。"""
    context = await build_metric_context(
        db, eval_run=eval_run, item=item, profile_version_id=profile_version_id)
    trace_rows = []
    if persist_traces and context.traces:
        try:
            trace_rows = await persist_trial_traces(
                db, item_id=item.id, trial_traces=context.traces)
        except Exception:  # noqa: BLE001 Trace 持久化失败不影响评分
            logger.warning("Trial Trace 持久化失败 item=%s", item.id, exc_info=True)
    results = await run_metrics(
        db, context=context, profile=profile, engine_mode=engine_mode)
    _apply_legacy_llm_guard(results, profile, legacy_outcome)
    gate = evaluate_quality_gate(
        execution_status=context.execution_status,
        metric_results=results,
        profile=profile,
        platform_verification=context.platform_verification,
    )
    normalized = normalize_trial_result(
        execution_status=context.execution_status,
        profile=profile,
        gate=gate,
        results=results,
        engine_mode=engine_mode,
        legacy_detail=legacy_detail,
    )
    trace_id = trace_rows[0].id if trace_rows else None
    if trace_id is None:
        # Runner 已提前采集 Trace（persist_traces=False）；复用 Trial 级 Trace 关联证据
        existing = (await db.execute(
            select(EvalTrace).where(EvalTrace.eval_run_item_id == item.id)
        )).scalars().all()
        if existing:
            trial_trace = next(
                (row for row in existing if row.scope == "trial"), existing[0])
            trace_id = trial_trace.id
    grade_rows = metric_grade_rows(
        trial_id=item.id, profile=profile,
        profile_version_id=profile_version_id,
        results=results, trace_id=trace_id,
    )
    for row in grade_rows:
        db.add(EvalGrade(**row))
    await db.flush()
    return {
        **normalized,
        "metric_results": results,
        "trace_rows": trace_rows,
        "context": context,
    }


def split_specs_by_engine(profile: MetricProfileSnapshot,
                          engine: str) -> List[MetricSpec]:
    return [spec for spec in profile.metrics
            if spec.enabled and spec.engine == engine]
