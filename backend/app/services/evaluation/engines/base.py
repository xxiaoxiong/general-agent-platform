"""评测引擎统一接口：执行上下文 / 结果 / 引擎协议。

任务书 §4：
- MetricExecutionContext 汇总 Trial 的执行、证据、Trace、产物与敏感数据策略；
- MetricResult 统一 engine / metric / status / score / threshold / evidence 口径；
- 指标执行失败不得误判为 Agent 执行失败（状态区分 error / skipped / not_applicable）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable

# 指标状态（任务书 §4）：completed / failed / error / skipped / not_applicable / needs_review
METRIC_STATUSES = (
    "completed", "failed", "error", "skipped", "not_applicable", "needs_review",
)

# DeepEval 分数为 0~1；平台确定性 Verifier 原始分为 0~10，统一归一化到 0~1
SCORE_SCALE = "0-1"


@dataclass
class MetricExecutionContext:
    """单个 Trial 的评测上下文（由执行事实 + Trace + 数据集元数据构建）。"""

    eval_run_id: int
    trial_id: int
    dataset_id: Optional[int] = None
    dataset_item_id: Optional[int] = None
    agent_id: Optional[int] = None
    agent_version_id: Optional[int] = None
    suite_version_id: Optional[int] = None
    metric_profile_version_id: Optional[int] = None

    run_ids: List[str] = field(default_factory=list)
    input: str = ""
    expected_output: str = ""
    criteria: str = ""
    actual_output: str = ""

    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    expected_tools: List[str] = field(default_factory=list)
    available_tools: List[str] = field(default_factory=list)
    expected_tool_arguments: Dict[str, Any] = field(default_factory=dict)

    retrieval_context: List[str] = field(default_factory=list)
    artifacts: List[Dict[str, Any]] = field(default_factory=list)
    platform_verification: Dict[str, Any] = field(default_factory=dict)

    # 标准化 Trace（每个 Run 一份）与显式计划（WorkPlan / Todo，不读取隐藏思维链）
    traces: List[Dict[str, Any]] = field(default_factory=list)
    plan: List[Dict[str, Any]] = field(default_factory=list)
    turns: List[Dict[str, Any]] = field(default_factory=list)
    team: Dict[str, Any] = field(default_factory=dict)

    execution_status: str = "succeeded"
    sensitive_data_policy: Dict[str, Any] = field(default_factory=dict)
    stats: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)
    workspace_text: str = ""

    # ── 便捷派生 ──
    @property
    def succeeded_tools(self) -> List[str]:
        return sorted({
            str(call.get("tool_name") or call.get("tool") or "")
            for call in self.tool_calls
            if str(call.get("status") or "") == "succeeded"
        } - {""})

    @property
    def used_tools(self) -> List[str]:
        return sorted({
            str(call.get("tool_name") or call.get("tool") or "")
            for call in self.tool_calls
        } - {""})

    @property
    def failed_tool_calls(self) -> List[Dict[str, Any]]:
        return [
            call for call in self.tool_calls
            if str(call.get("status") or "") not in ("succeeded",)
        ]

    @property
    def is_multi_turn(self) -> bool:
        return int(self.metadata.get("turn_count") or 0) > 1


@dataclass
class MetricResult:
    """统一指标结果；score 统一为 0~1（DeepEval 原生口径）。"""

    metric_key: str
    engine: str
    status: str
    metric_name: str = ""
    engine_version: str = ""
    metric_version: str = "1"
    score: Optional[float] = None
    threshold: Optional[float] = None
    passed: Optional[bool] = None
    reason: str = ""
    evidence_refs: List[str] = field(default_factory=list)
    model_config_id: Optional[int] = None
    prompt_version: Optional[str] = None
    latency_ms: Optional[int] = None
    usage: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None
    detail: Dict[str, Any] = field(default_factory=dict)
    trace_id: Optional[int] = None
    profile_version_id: Optional[int] = None

    def __post_init__(self) -> None:
        if self.status not in METRIC_STATUSES:
            self.status = "error"
            self.error = self.error or f"非法指标状态: {self.status}"
        if self.score is not None:
            self.score = round(max(0.0, min(1.0, float(self.score))), 4)

    @property
    def is_completed(self) -> bool:
        return self.status == "completed"

    @property
    def blocks_on_failure(self) -> bool:
        """只有明确失败（有阈值且未达标）才属于硬失败。"""
        return self.status == "failed" and self.passed is False

    @property
    def is_missing_evidence(self) -> bool:
        return self.status in ("error", "skipped", "not_applicable") or (
            self.status == "completed" and self.score is None
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "metric_key": self.metric_key,
            "metric_name": self.metric_name or self.metric_key,
            "engine": self.engine,
            "engine_version": self.engine_version,
            "metric_version": self.metric_version,
            "status": self.status,
            "score": self.score,
            "threshold": self.threshold,
            "passed": self.passed,
            "reason": self.reason,
            "evidence_refs": list(self.evidence_refs),
            "model_config_id": self.model_config_id,
            "prompt_version": self.prompt_version,
            "latency_ms": self.latency_ms,
            "usage": dict(self.usage),
            "error": self.error,
            "detail": dict(self.detail),
            "trace_id": self.trace_id,
            "profile_version_id": self.profile_version_id,
            "score_scale": SCORE_SCALE,
        }


@runtime_checkable
class MetricEngine(Protocol):
    """指标引擎协议：每个引擎只负责一种评测能力，不直接修改 Trial 状态。"""

    key: str

    async def evaluate(self, context: MetricExecutionContext, spec: Any) -> MetricResult:
        ...

    async def evaluate_many(
        self, context: MetricExecutionContext, specs: List[Any],
    ) -> List[MetricResult]:
        ...
