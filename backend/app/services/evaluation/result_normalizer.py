"""Result Normalizer：把统一 MetricResult / QualityGate 映射回 Trial 与 Grade。

任务书 §3.4 / §8.2 / §9：
- DeepEval 与独立 Metric 分数原样保存 0~1；
- 旧 EvalRunItem.score（0~10）只做兼容映射，且只映射单个 primary 指标；
- 指标 Grade 使用 kind=metric 独立保存，历史 Grade 不覆盖；
- 综合分数只作为辅助信息，不掩盖硬失败。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .engines.base import MetricResult
from .profiles.schema import MetricProfileSnapshot
from .quality_gate import QualityGateResult

_FIELD_LIMITS = {
    "engine": 24,
    "metric_key": 64,
    "metric_version": 32,
    "engine_version": 32,
}


def legacy_status(outcome: str) -> str:
    return {
        "pass": "passed",
        "fail": "failed",
        "inconclusive": "error",
        "infra_error": "error",
        "cancelled": "skipped",
        "unscored": "unscored",
    }.get(outcome, "error")


def _verification_status(results: List[MetricResult]) -> str:
    verifier_results = [
        result for result in results
        if result.engine == "platform"
        and result.metric_key != "platform_execution"
        and ("verification" in result.metric_key or "project" in result.metric_key)
    ]
    if any(result.status == "failed" or result.passed is False
           for result in verifier_results):
        return "failed"
    if any(result.status == "error" for result in verifier_results):
        return "error"
    if any(result.status == "completed" and result.passed is True
           for result in verifier_results):
        return "passed"
    return "unscored"


def _grading_status(results: List[MetricResult],
                    profile: MetricProfileSnapshot) -> str:
    graded = [
        result for result in results
        if result.status in ("completed", "failed")
        and result.score is not None
    ]
    if graded:
        return "graded"
    required_error = any(
        metric.required
        and result.status == "error"
        for metric in profile.metrics if metric.enabled
        for result in results if result.metric_key == metric.key
    )
    return "error" if required_error else "unscored"


def primary_metric_score(
    results: List[MetricResult], profile: MetricProfileSnapshot,
) -> Optional[float]:
    """取唯一 primary 指标的 0~1 分数（不混合多个指标）。"""
    primaries = [metric for metric in profile.metrics
                 if metric.enabled and metric.primary]
    if len(primaries) != 1:
        return None
    target = primaries[0].key
    for result in results:
        if result.metric_key == target and result.score is not None:
            return float(result.score)
    return None


def metric_grade_rows(
    *, trial_id: int, profile: MetricProfileSnapshot,
    profile_version_id: Optional[int], results: List[MetricResult],
    trace_id: Optional[int] = None,
) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for result in results:
        detail = {
            **dict(result.detail or {}),
            "reason": result.reason,
            "score_scale": "0-1",
            "evidence_refs": list(result.evidence_refs),
            "profile_key": profile.key,
            "profile_version": profile.version,
        }
        rows.append({
            "trial_id": trial_id,
            "kind": "metric",
            "name": str(result.metric_name or result.metric_key)[:64],
            "status": result.status,
            "score": result.score,
            "passed": result.passed,
            "detail": detail,
            "evidence": {
                "evidence_refs": list(result.evidence_refs),
                "usage": dict(result.usage or {}),
            },
            "model_config_id": result.model_config_id,
            "prompt_version": result.prompt_version,
            "engine": (result.engine or "")[:24],
            "engine_version": (result.engine_version or "")[:32],
            "metric_key": (result.metric_key or "")[:64],
            "metric_version": (result.metric_version or "")[:32],
            "threshold": result.threshold,
            "latency_ms": result.latency_ms,
            "trace_id": trace_id,
            "profile_version_id": profile_version_id,
        })
    return rows


def normalize_trial_result(
    *,
    execution_status: str,
    profile: MetricProfileSnapshot,
    gate: QualityGateResult,
    results: List[MetricResult],
    engine_mode: str,
    legacy_detail: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    primary = primary_metric_score(results, profile)
    verification_status = _verification_status(results)
    grading_status = _grading_status(results, profile)
    outcome = gate.outcome
    detail: Dict[str, Any] = {
        "engine_mode": engine_mode,
        "profile": {
            "key": profile.key,
            "version": profile.version,
            "digest": profile.digest,
            "aggregation_policy": profile.aggregation_policy,
        },
        "quality_gate": gate.to_dict(),
        "metrics": [result.to_dict() for result in results],
        "score_compat": {
            "source": "primary_metric" if primary is not None else None,
            "score_0_1": primary,
            "score_0_10": (round(primary * 10, 2)
                           if primary is not None else None),
            "note": ("EvalRunItem.score 仅为旧字段兼容映射；"
                     "指标真实分数以 0~1 保存在 EvalGrade(kind=metric)"),
        },
    }
    if legacy_detail:
        detail["legacy"] = legacy_detail
    return {
        "execution_status": execution_status,
        "verification_status": verification_status,
        "grading_status": grading_status,
        "outcome": outcome,
        "legacy_status": legacy_status(outcome),
        "score": round(primary * 10, 2) if primary is not None else None,
        "passed": (True if outcome == "pass"
                   else False if outcome == "fail" else None),
        "detail": detail,
        "quality_gate": gate.to_dict(),
    }
