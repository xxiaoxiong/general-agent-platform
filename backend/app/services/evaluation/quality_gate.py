"""Quality Gate：确定性硬门禁 + 必需指标共同决定 Trial Outcome（任务书 §9）。

规则：
- Agent 执行失败 / 必需 Verifier 失败 / 必需 Metric 低于阈值 → fail；
- 必需 Metric 执行异常或缺少证据 → inconclusive（不得默认通过）；
- Optional Metric 失败不自动改变 Outcome；
- 所有必需门禁通过 → pass；未配置有效评测 → unscored；
- LLM 分数不得覆盖确定性硬失败；禁止把指标平均为唯一综合结论。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .engines.base import MetricResult
from .profiles.schema import MetricProfileSnapshot


@dataclass
class QualityGateResult:
    outcome: str
    reasons: List[str] = field(default_factory=list)
    hard_gates: List[Dict[str, Any]] = field(default_factory=list)
    metric_summary: Dict[str, Any] = field(default_factory=dict)
    auxiliary_score: Optional[float] = None
    requires_human_review: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "outcome": self.outcome,
            "reasons": list(self.reasons),
            "hard_gates": list(self.hard_gates),
            "metric_summary": dict(self.metric_summary),
            "auxiliary_score": self.auxiliary_score,
            "auxiliary_score_note": "仅辅助信息，不参与 Outcome 判定",
            "requires_human_review": self.requires_human_review,
        }


def _execution_outcome(execution_status: str) -> Optional[str]:
    mapping = {
        "agent_failed": "fail",
        "timeout": "fail",
        "cancelled": "cancelled",
        "infra_error": "infra_error",
    }
    if execution_status != "succeeded":
        return mapping.get(execution_status, "inconclusive")
    return None


def _metric_summary(results: List[MetricResult]) -> Dict[str, Any]:
    by_status: Dict[str, int] = {}
    for result in results:
        by_status[result.status] = by_status.get(result.status, 0) + 1
    completed = [result for result in results if result.status == "completed"
                 and result.score is not None]
    return {
        "total": len(results),
        "by_status": by_status,
        "scored": len(completed),
        "avg_score": (round(sum(result.score for result in completed)
                            / len(completed), 4) if completed else None),
        "metrics": [result.to_dict() for result in results],
    }


def evaluate_quality_gate(
    *,
    execution_status: str,
    metric_results: List[MetricResult],
    profile: MetricProfileSnapshot,
    platform_verification: Optional[Dict[str, Any]] = None,
) -> QualityGateResult:
    results = list(metric_results)
    reasons: List[str] = []
    hard_gates: List[Dict[str, Any]] = []
    by_key = {result.metric_key: result for result in results}
    enabled = [metric for metric in profile.metrics if metric.enabled]
    occupied_outcome: Optional[str] = None

    # 1) Agent 执行状态优先：执行失败不能被任何 LLM 指标覆盖
    exec_outcome = _execution_outcome(execution_status or "succeeded")
    if exec_outcome:
        reasons.append(f"Agent 执行状态={execution_status}")
        completed = [result for result in results
                     if result.status == "completed" and result.score is not None]
        auxiliary = (round(sum(result.score for result in completed)
                           / len(completed), 4) if completed else None)
        return QualityGateResult(
            outcome=exec_outcome,
            reasons=reasons,
            hard_gates=[],
            metric_summary=_metric_summary(results),
            auxiliary_score=auxiliary,
            requires_human_review=any(
                result.status == "needs_review" for result in results),
        )

    # 2) Shadow 模式旧路径硬失败保护：旧结果 fail 不允许被新指标翻转为 pass
    legacy_guard = by_key.get("legacy_hard_failure")
    if legacy_guard is not None and legacy_guard.passed is False:
        reasons.append("旧评分路径判定为硬失败（Shadow 模式只采用旧结果）")
        occupied_outcome = "fail"

    # 3) 外部硬门禁（Build / Test / API / Browser / 业务状态）
    for gate in profile.hard_gates:
        target = by_key.get(gate.metric_key) if gate.metric_key else None
        if target is None:
            entry = {
                "key": gate.key, "result": "missing",
                "description": gate.description,
            }
            hard_gates.append(entry)
            if gate.on_missing == "inconclusive":
                reasons.append(f"硬门禁 {gate.key} 缺少验收证据")
                occupied_outcome = occupied_outcome or "inconclusive"
            continue
        entry = {
            "key": gate.key,
            "metric_key": gate.metric_key,
            "status": target.status,
            "score": target.score,
            "passed": target.passed,
            "result": ("pass" if target.passed is True else
                       "fail" if target.passed is False else
                       "missing"),
            "description": gate.description,
        }
        hard_gates.append(entry)
        if target.passed is False or target.status == "failed":
            reasons.append(f"硬门禁 {gate.key} 未通过")
            occupied_outcome = "fail"
        elif target.is_missing_evidence:
            reasons.append(f"硬门禁 {gate.key} 缺少可用证据")
            occupied_outcome = occupied_outcome or "inconclusive"

    # 4) 必需指标：失败 / 异常 / 缺证据
    for metric in enabled:
        result = by_key.get(metric.key)
        if not metric.required:
            continue
        if result is None:
            reasons.append(f"必需指标 {metric.key} 未执行")
            occupied_outcome = occupied_outcome or "inconclusive"
            continue
        if result.status in ("error", "skipped", "not_applicable"):
            reasons.append(
                f"必需指标 {metric.key} 状态为 {result.status}"
                + (f"（{result.error}）" if result.error else ""))
            occupied_outcome = occupied_outcome or "inconclusive"
            continue
        if result.status == "needs_review":
            reasons.append(f"必需指标 {metric.key} 需要人工复核")
            occupied_outcome = occupied_outcome or "inconclusive"
            continue
        if result.passed is False or result.status == "failed":
            reasons.append(
                f"必需指标 {metric.key} 未达阈值"
                + (f"（{result.score} < {result.threshold}）"
                   if result.threshold is not None else ""))
            occupied_outcome = "fail"
            continue
        if result.status == "completed" and result.score is None:
            reasons.append(f"必需指标 {metric.key} 缺少分数")
            occupied_outcome = occupied_outcome or "inconclusive"

    # 5) 结果判定
    if occupied_outcome:
        outcome = occupied_outcome
    else:
        effective = [result for result in results
                     if result.status in ("completed", "failed")
                     and result.score is not None]
        if not effective and not any(
                metric.engine == "platform" and metric.metric == "execution_state"
                for metric in enabled):
            outcome = "unscored"
            reasons.append("未配置有效评测")
        elif not effective and platform_verification is None:
            outcome = "inconclusive"
            reasons.append("没有产生可用的指标分数")
        else:
            outcome = "pass"
            reasons.append("所有必需门禁通过")

    completed = [result for result in results
                 if result.status == "completed" and result.score is not None]
    auxiliary = (round(sum(result.score for result in completed)
                       / len(completed), 4) if completed else None)
    requires_review = any(
        result.status in ("needs_review",) for result in results)
    return QualityGateResult(
        outcome=outcome,
        reasons=reasons,
        hard_gates=hard_gates,
        metric_summary=_metric_summary(results),
        auxiliary_score=auxiliary,
        requires_human_review=requires_review,
    )
