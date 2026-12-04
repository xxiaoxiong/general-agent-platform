"""Metric Profile Schema：可版本化的指标配置（任务书 §7）。

Profile 只描述“评什么、怎么评、什么算通过”，不包含执行逻辑：
- metrics：指标列表（engine / metric / threshold / params / preconditions）；
- hard_gates：外部硬门禁（确定性验收失败可直接判 fail）；
- aggregation_policy：默认 no_blind_average，禁止把所有指标平均成唯一结论。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

ENGINE_KEYS = ("deepeval", "platform", "custom")
AGGREGATION_POLICIES = ("no_blind_average",)
PRECONDITIONS = (
    "plan_required",
    "expected_tools_required",
    "tool_calls_required",
    "retrieval_context_required",
    "expected_output_required",
    "conversation_required",
    "team_evidence_required",
    "tool_failure_required",
)


class MetricSpec(BaseModel):
    """单个指标配置。"""

    key: str = Field(..., min_length=1, max_length=64)
    engine: Literal["deepeval", "platform", "custom"]
    metric: str = ""
    enabled: bool = True
    required: bool = False
    # DeepEval / 统一分数口径为 0~1；None 表示“先采集分数，不设生产门禁”
    threshold: Optional[float] = None
    params: Dict[str, Any] = Field(default_factory=dict)
    preconditions: List[str] = Field(default_factory=list)
    metric_version: str = "1"
    # 仅用于旧字段兼容展示的“主指标”（0~1 原样保存，0~10 仅做映射）
    primary: bool = False
    description: str = ""

    @field_validator("threshold")
    @classmethod
    def _threshold_range(cls, value: Optional[float]) -> Optional[float]:
        if value is None:
            return None
        if not 0.0 <= float(value) <= 1.0:
            raise ValueError("threshold 必须在 0~1 之间")
        return float(value)

    @field_validator("preconditions")
    @classmethod
    def _precondition_names(cls, value: List[str]) -> List[str]:
        unknown = [item for item in value if item not in PRECONDITIONS]
        if unknown:
            raise ValueError(f"未知前置条件: {unknown}")
        return value


class HardGateSpec(BaseModel):
    """确定性硬门禁（Build / Test / API / Browser / 业务状态等）。"""

    key: str = Field(..., min_length=1, max_length=64)
    metric_key: str = ""
    description: str = ""
    # 缺少证据时的处理：inconclusive（不得默认通过）或 skipped
    on_missing: Literal["inconclusive", "skipped"] = "inconclusive"


class MetricProfileSnapshot(BaseModel):
    """Profile 版本快照（持久化到 EvalMetricProfileVersion.snapshot）。"""

    key: str = Field(..., min_length=1, max_length=64)
    version: int = Field(..., ge=1)
    name: str = ""
    description: str = ""
    task_types: List[str] = Field(default_factory=list)
    metrics: List[MetricSpec] = Field(default_factory=list)
    hard_gates: List[HardGateSpec] = Field(default_factory=list)
    aggregation_policy: Literal["no_blind_average"] = "no_blind_average"
    created_at: str = ""
    digest: str = ""

    @model_validator(mode="after")
    def _validate_profile(self) -> "MetricProfileSnapshot":
        enabled = [metric for metric in self.metrics if metric.enabled]
        if not enabled:
            raise ValueError("Metric Profile 至少需要一个启用的指标")
        keys = [metric.key for metric in self.metrics]
        if len(set(keys)) != len(keys):
            raise ValueError("Metric Profile 指标 key 必须唯一")
        primary = [metric for metric in enabled if metric.primary]
        if len(primary) > 1:
            raise ValueError("最多只能有一个 primary 指标")
        metric_keys = {metric.key for metric in enabled}
        for gate in self.hard_gates:
            if gate.metric_key and gate.metric_key not in metric_keys:
                raise ValueError(
                    f"硬门禁 {gate.key} 引用了未启用的指标 {gate.metric_key}")
        return self

    def compute_digest(self) -> str:
        payload = self.model_dump(exclude={"digest"})
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         default=str)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def to_snapshot(self, *, digest: Optional[str] = None) -> Dict[str, Any]:
        data = self.model_dump()
        data["digest"] = digest or self.compute_digest()
        if not data.get("created_at"):
            data["created_at"] = datetime.utcnow().isoformat()
        return data


def parse_profile_snapshot(snapshot: Dict[str, Any]) -> MetricProfileSnapshot:
    return MetricProfileSnapshot.model_validate(snapshot or {})


def build_profile_snapshot(
    *,
    key: str,
    version: int,
    name: str = "",
    description: str = "",
    task_types: Optional[List[str]] = None,
    metrics: List[Dict[str, Any]],
    hard_gates: Optional[List[Dict[str, Any]]] = None,
    aggregation_policy: str = "no_blind_average",
) -> Dict[str, Any]:
    """由配置构造带 digest 的 Profile 快照。"""
    profile = MetricProfileSnapshot(
        key=key, version=version, name=name or key, description=description,
        task_types=list(task_types or []),
        metrics=[MetricSpec.model_validate(item) for item in metrics],
        hard_gates=[HardGateSpec.model_validate(item)
                    for item in (hard_gates or [])],
        aggregation_policy=aggregation_policy,
    )
    return profile.to_snapshot()
