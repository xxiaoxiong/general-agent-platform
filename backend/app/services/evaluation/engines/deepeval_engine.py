"""DeepEval Engine：Agent / Trajectory / Component / RAG / 多轮指标。

关键约束（任务书 §3 / §6）：
- 每个 Metric 使用独立实例，禁止共享 score/reason/success 状态；
- 主评分链路使用 ``a_measure()``，不在运行中的 Event Loop 内调用阻塞 ``measure()``；
- 缺计划时 PlanAdherence / PlanQuality 记为 not_applicable，不采用官方默认 1 分；
- DeepEval 分数 0~1 原样保存；未配置 threshold 时 passed=None（仅采集，不作门禁）；
- 指标失败/超时/限流记录结构化 error，不改变 Agent 执行状态。
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional, Type

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings

from ..adapters import deepeval_compat as compat
from ..adapters.deepeval_llm import DeepEvalLLMError, build_platform_llm
from ..adapters.test_case_adapter import (
    build_conversational_test_case, build_llm_test_case, missing_precondition,
)
from ..engines.base import MetricExecutionContext, MetricResult
from ..scoring import ScoringError, _pick_judge_model

logger = logging.getLogger(__name__)


def _deepeval_metric_classes() -> Dict[str, Type[Any]]:
    from deepeval.metrics import (
        AnswerRelevancyMetric, ArgumentCorrectnessMetric,
        ContextualPrecisionMetric, ContextualRecallMetric,
        ContextualRelevancyMetric, ConversationCompletenessMetric,
        FaithfulnessMetric, KnowledgeRetentionMetric, PlanAdherenceMetric,
        PlanQualityMetric, RoleAdherenceMetric, StepEfficiencyMetric,
        TaskCompletionMetric, ToolCorrectnessMetric, TurnRelevancyMetric,
    )

    return {
        "TaskCompletionMetric": TaskCompletionMetric,
        "StepEfficiencyMetric": StepEfficiencyMetric,
        "PlanQualityMetric": PlanQualityMetric,
        "PlanAdherenceMetric": PlanAdherenceMetric,
        "ToolCorrectnessMetric": ToolCorrectnessMetric,
        "ArgumentCorrectnessMetric": ArgumentCorrectnessMetric,
        "FaithfulnessMetric": FaithfulnessMetric,
        "AnswerRelevancyMetric": AnswerRelevancyMetric,
        "ContextualRelevancyMetric": ContextualRelevancyMetric,
        "ContextualPrecisionMetric": ContextualPrecisionMetric,
        "ContextualRecallMetric": ContextualRecallMetric,
        "ConversationCompletenessMetric": ConversationCompletenessMetric,
        "TurnRelevancyMetric": TurnRelevancyMetric,
        "KnowledgeRetentionMetric": KnowledgeRetentionMetric,
        "RoleAdherenceMetric": RoleAdherenceMetric,
    }


CONVERSATIONAL_METRICS = {
    "ConversationCompletenessMetric", "TurnRelevancyMetric",
    "KnowledgeRetentionMetric", "RoleAdherenceMetric",
}

TRACE_METRICS = {
    "TaskCompletionMetric", "StepEfficiencyMetric", "PlanQualityMetric",
    "PlanAdherenceMetric",
}

# 指标所需的其他参数（构造函数公共参数之外的参数）
_EXTRA_PARAMS = {
    "TaskCompletionMetric": ("task",),
    "FaithfulnessMetric": ("penalize_ambiguous_claims",),
    "ToolCorrectnessMetric": ("should_exact_match", "should_consider_ordering"),
    "RoleAdherenceMetric": ("role",),
    "TurnRelevancyMetric": ("window_size",),
}

_COMMON_PARAMS = (
    "threshold", "strict_mode", "verbose_mode", "include_reason", "async_mode",
)


class DeepEvalEngine:
    key = "deepeval"

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self._semaphore: Optional[asyncio.Semaphore] = None
        self._judge = None

    @property
    def concurrency(self) -> int:
        return max(1, int(getattr(
            settings, "EVALUATION_JUDGE_CONCURRENCY", 2) or 2))

    @property
    def timeout_s(self) -> float:
        return max(5.0, float(getattr(
            settings, "EVALUATION_METRIC_TIMEOUT_S", 180) or 180))

    @property
    def retry_max(self) -> int:
        return max(0, int(getattr(
            settings, "EVALUATION_METRIC_RETRY_MAX", 1) or 0))

    def _get_semaphore(self) -> asyncio.Semaphore:
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(self.concurrency)
        return self._semaphore

    async def _get_judge(self, spec: Any):
        params = dict(getattr(spec, "params", {}) or {})
        override_id = int(params.get("judge_model_config_id") or 0)
        if override_id:
            if (self._judge is not None
                    and getattr(self._judge, "model_config_id", None) == override_id):
                return self._judge
            if self.db is None:
                raise DeepEvalLLMError(
                    "DeepEval 引擎未绑定数据库会话，无法解析 Judge 模型",
                    kind="provider")
            from app.models.model_provider import ModelConfig, ModelProvider
            from sqlalchemy import select

            model_config = (await self.db.execute(
                select(ModelConfig).where(ModelConfig.id == override_id)
            )).scalar_one_or_none()
            if model_config is None:
                raise DeepEvalLLMError(
                    f"Judge ModelConfig 不存在: {override_id}", kind="provider")
            provider = (await self.db.execute(
                select(ModelProvider).where(
                    ModelProvider.id == model_config.provider_id)
            )).scalar_one_or_none()
            if provider is None:
                raise DeepEvalLLMError(
                    f"Judge ModelProvider 不存在: {model_config.provider_id}",
                    kind="provider")
            self._judge = build_platform_llm(
                provider, model_config,
                temperature=float(params.get("judge_temperature", 0.0) or 0.0),
                max_tokens=int(params.get("judge_max_tokens", 2048) or 2048),
                timeout_s=self.timeout_s,
            )
            return self._judge
        if self._judge is not None:
            return self._judge
        if self.db is None:
            raise DeepEvalLLMError(
                "DeepEval 引擎未绑定数据库会话，无法解析 Judge 模型",
                kind="provider")
        try:
            provider, model_config, model_config_id = await _pick_judge_model(self.db)
        except ScoringError as exc:
            raise DeepEvalLLMError(str(exc), kind="provider") from exc
        params = dict(getattr(spec, "params", {}) or {})
        self._judge = build_platform_llm(
            provider, model_config,
            temperature=float(params.get("judge_temperature", 0.0) or 0.0),
            max_tokens=int(params.get("judge_max_tokens", 2048) or 2048),
            timeout_s=self.timeout_s,
        )
        return self._judge

    def _metric_kwargs(self, spec: Any, metric_class: Type[Any],
                       judge: Any, context: MetricExecutionContext) -> Dict[str, Any]:
        params = dict(getattr(spec, "params", {}) or {})
        kwargs: Dict[str, Any] = {
            "model": judge,
            "async_mode": True,
            "include_reason": True,
            "verbose_mode": False,
            "strict_mode": False,
        }
        threshold = getattr(spec, "threshold", None)
        # 不采用 DeepEval 默认 0.5 作为生产门禁；未配置阈值时用 0 避免伪失败
        kwargs["threshold"] = float(threshold) if threshold is not None else 0.0
        metric_name = metric_class.__name__
        if metric_name == "ToolCorrectnessMetric" and context.available_tools:
            kwargs["available_tools"] = [
                compat.build_tool_call(name) for name in context.available_tools
            ]
        for key in _EXTRA_PARAMS.get(metric_name, ()):
            if key in params and params[key] is not None:
                kwargs[key] = params[key]
        if metric_name == "TaskCompletionMetric" and "task" not in kwargs:
            kwargs["task"] = context.input or None
        return kwargs

    def _result(
        self, spec: Any, *, status: str, score: Optional[float] = None,
        passed: Optional[bool] = None, reason: str = "",
        evidence_refs: Optional[List[str]] = None,
        latency_ms: Optional[int] = None,
        usage: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
        detail: Optional[Dict[str, Any]] = None,
        model_config_id: Optional[int] = None,
    ) -> MetricResult:
        return MetricResult(
            metric_key=spec.key,
            metric_name=getattr(spec, "metric", "") or spec.key,
            engine="deepeval",
            engine_version=compat.deepeval_version(),
            metric_version=getattr(spec, "metric_version", "1"),
            status=status,
            score=score,
            threshold=getattr(spec, "threshold", None),
            passed=passed,
            reason=reason,
            evidence_refs=evidence_refs or [],
            model_config_id=model_config_id,
            latency_ms=latency_ms,
            usage=usage or {},
            error=error,
            detail=detail or {},
        )

    async def evaluate(self, context: MetricExecutionContext,
                       spec: Any) -> MetricResult:
        if not compat.is_available():
            return self._result(
                spec, status="error",
                error=f"DeepEval 不可用: {compat.import_error() or '未安装'}")
        metric_name = str(getattr(spec, "metric", "") or spec.key)
        classes = _deepeval_metric_classes()
        metric_class = classes.get(metric_name)
        if metric_class is None:
            return self._result(spec, status="error",
                                error=f"未知 DeepEval 指标: {metric_name}")

        reason = missing_precondition(
            context, list(getattr(spec, "preconditions", []) or []))
        if reason:
            return self._result(
                spec, status="not_applicable",
                reason=f"缺少前置证据: {reason}",
                detail={"missing_precondition": reason})
        if metric_name in TRACE_METRICS and not context.traces:
            return self._result(spec, status="not_applicable",
                                reason="缺少可用的 Agent Trace",
                                detail={"missing_precondition": "trace_required"})
        if metric_name in CONVERSATIONAL_METRICS and not context.is_multi_turn:
            return self._result(spec, status="not_applicable",
                                reason="非多轮 Trial，不适用的 Conversation 指标")

        try:
            judge = await self._get_judge(spec)
        except DeepEvalLLMError as exc:
            return self._result(spec, status="error", error=str(exc)[:1000],
                                detail={"error_kind": exc.kind})
        judge.reset_call_metrics()

        started = time.perf_counter()
        last_error: Optional[Exception] = None
        metric_obj: Any = None
        for attempt in range(self.retry_max + 1):
            try:
                kwargs = self._metric_kwargs(spec, metric_class, judge, context)
                metric_obj = metric_class(**kwargs)
                test_case = self._build_test_case(
                    context, spec, metric_name, metric_obj)
                async with self._get_semaphore():
                    score = await asyncio.wait_for(
                        metric_obj.a_measure(test_case, _show_indicator=False),
                        timeout=self.timeout_s,
                    )
                if getattr(metric_obj, "error", None):
                    raise DeepEvalLLMError(
                        str(metric_obj.error)[:1000], kind="metric")
                latency_ms = int((time.perf_counter() - started) * 1000)
                return self._from_metric(
                    spec, metric_obj, score, context, latency_ms, judge)
            except asyncio.TimeoutError as exc:
                last_error = exc
                if attempt >= self.retry_max:
                    break
            except DeepEvalLLMError as exc:
                last_error = exc
                if attempt >= self.retry_max:
                    break
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                logger.warning("DeepEval 指标 %s 第 %s 次失败: %s",
                               metric_name, attempt + 1, exc)
                if attempt >= self.retry_max:
                    break

        latency_ms = int((time.perf_counter() - started) * 1000)
        error_text = str(last_error or "未知错误")
        kind = (last_error.kind if isinstance(last_error, DeepEvalLLMError)
                else "timeout" if isinstance(last_error, asyncio.TimeoutError)
                else "provider")
        return self._result(
            spec, status="error", error=error_text[:1000], latency_ms=latency_ms,
            usage=judge.call_metrics(),
            model_config_id=getattr(judge, "model_config_id", None),
            detail={"error_kind": kind, "attempts": self.retry_max + 1},
        )

    def _build_test_case(self, context: MetricExecutionContext, spec: Any,
                         metric_name: str, metric_obj: Any) -> Any:
        if metric_name in CONVERSATIONAL_METRICS:
            return build_conversational_test_case(context)
        test_case = build_llm_test_case(context, dict(getattr(spec, "params", {}) or {}))
        if metric_name in TRACE_METRICS or getattr(metric_obj, "requires_trace", False):
            trace = None
            for run_trace in reversed(context.traces):
                trace = run_trace.get("deepeval_trace")
                if trace:
                    break
            if trace:
                compat.attach_trace(test_case, trace)
        return test_case

    def _from_metric(self, spec: Any, metric_obj: Any, score: Any,
                     context: MetricExecutionContext, latency_ms: int,
                     judge: Any) -> MetricResult:
        if getattr(metric_obj, "skipped", False):
            return self._result(
                spec, status="skipped",
                reason=str(getattr(metric_obj, "reason", "") or "指标被跳过")[:1000],
                latency_ms=latency_ms, usage=judge.call_metrics(),
                model_config_id=getattr(judge, "model_config_id", None))
        try:
            value = float(score if score is not None else metric_obj.score)
        except (TypeError, ValueError):
            return self._result(
                spec, status="error", error="DeepEval 指标未返回可解析分数",
                latency_ms=latency_ms, usage=judge.call_metrics(),
                model_config_id=getattr(judge, "model_config_id", None))
        threshold = getattr(spec, "threshold", None)
        passed = (value >= float(threshold)) if threshold is not None else None
        status = ("failed" if passed is False else "completed")
        reason_text = str(getattr(metric_obj, "reason", "") or "")[:2000]
        detail = {
            "engine_success": getattr(metric_obj, "success", None),
            "evaluation_model": getattr(metric_obj, "evaluation_model", None),
            "strict_mode": getattr(metric_obj, "strict_mode", None),
            "score_scale": "0-1",
        }
        return self._result(
            spec, status=status, score=value, passed=passed,
            reason=reason_text,
            evidence_refs=[f"trace:{context.trial_id}"],
            latency_ms=latency_ms, usage=judge.call_metrics(),
            model_config_id=getattr(judge, "model_config_id", None),
            detail=detail,
        )

    async def evaluate_many(self, context: MetricExecutionContext,
                            specs: List[Any]) -> List[MetricResult]:
        return [await self.evaluate(context, spec) for spec in specs]
