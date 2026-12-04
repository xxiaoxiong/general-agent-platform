"""DeepEval TestCase Adapter：把统一执行上下文映射为 DeepEval 测试用例。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..adapters import deepeval_compat as compat
from ..engines.base import MetricExecutionContext
from .trace_adapter import latest_trial_trace

# 单轮指标 → 必需的上下文证据（决定 skipped / not_applicable）
_PRECONDITION_CHECKS = {
    "plan_required": lambda ctx: bool(ctx.plan),
    "expected_tools_required": lambda ctx: bool(ctx.expected_tools),
    "tool_calls_required": lambda ctx: bool(ctx.tool_calls),
    "retrieval_context_required": lambda ctx: bool(ctx.retrieval_context),
    "expected_output_required": lambda ctx: bool(ctx.expected_output),
    "conversation_required": lambda ctx: ctx.is_multi_turn,
    "team_evidence_required": lambda ctx: bool(ctx.team),
    "tool_failure_required": lambda ctx: bool(ctx.failed_tool_calls),
}


def missing_precondition(
    context: MetricExecutionContext, preconditions: List[str],
) -> Optional[str]:
    for name in preconditions:
        check = _PRECONDITION_CHECKS.get(name)
        if check is not None and not check(context):
            return name
    return None


def build_tools_called(context: MetricExecutionContext) -> List[Any]:
    calls = []
    for call in context.tool_calls:
        name = str(call.get("tool_name") or call.get("tool") or "").strip()
        if not name:
            continue
        args = call.get("args")
        if isinstance(args, str):
            args = {"raw": args[:2000]}
        elif not isinstance(args, dict):
            args = {}
        calls.append(compat.build_tool_call(
            name, args, call.get("result")))
    return calls


def build_expected_tools(context: MetricExecutionContext) -> List[Any]:
    out = []
    for name in context.expected_tools:
        if not str(name).strip():
            continue
        args = context.expected_tool_arguments.get(str(name))
        out.append(compat.build_tool_call(
            str(name), args if isinstance(args, dict) else None))
    return out


def build_llm_test_case(
    context: MetricExecutionContext,
    spec: Dict[str, Any],
) -> Any:
    """构造单轮 LLMTestCase；Trajectory 指标由调用方附加 Trace。"""
    kwargs: Dict[str, Any] = {
        "input": context.input or "",
        "actual_output": context.actual_output or "",
    }
    if context.expected_output:
        kwargs["expected_output"] = context.expected_output
    if context.retrieval_context:
        kwargs["retrieval_context"] = list(context.retrieval_context)
    if context.tool_calls:
        kwargs["tools_called"] = build_tools_called(context)
    if context.expected_tools:
        kwargs["expected_tools"] = build_expected_tools(context)
    if context.metadata.get("context"):
        kwargs["context"] = list(context.metadata["context"])
    return compat.build_llm_test_case(**kwargs)


def attach_trace_if_needed(
    test_case: Any, context: MetricExecutionContext,
) -> Optional[str]:
    """为 Trajectory 指标附加平台 Trace；返回使用的 trace 名称（证据引用）。"""
    trace = latest_trial_trace(context.traces)
    if not trace:
        return None
    compat.attach_trace(test_case, trace)
    return "platform_trace"


def build_conversational_test_case(context: MetricExecutionContext) -> Any:
    """构造多轮对话用例（Trial 层统一构造完整对话）。"""
    turns = []
    for item in context.turns:
        role = str(item.get("role") or "user")
        content = str(item.get("content") or "")
        if not content:
            continue
        turns.append(compat.build_turn(role, content))
    if not turns:
        # 兼容旧数据：至少用 input/actual_output 构成一轮
        turns = [compat.build_turn("user", context.input or ""),
                 compat.build_turn("assistant", context.actual_output or "")]
    return compat.build_conversational_test_case(turns)


def build_dataset_metadata(context: MetricExecutionContext) -> Dict[str, Any]:
    """返回数据集元数据中的评测增强信息（不修改原快照）。"""
    meta = dict(context.metadata or {})
    return {
        "expected_tools": list(context.expected_tools),
        "available_tools": list(context.available_tools),
        "expected_tool_arguments": dict(context.expected_tool_arguments),
        "retrieval_context": list(context.retrieval_context),
        "requirements": list(
            meta.get("requirements") or meta.get("requirement_list") or []),
        "expected_memory_facts": list(meta.get("expected_memory_facts") or []),
        "expected_state": meta.get("expected_state") or {},
        "forbidden_actions": list(meta.get("forbidden_actions") or []),
    }
