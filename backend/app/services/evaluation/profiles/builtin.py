"""第一批内置 Metric Profile（任务书 §7.2）。

约定：
- 每个任务通常不超过 5 个指标，不为所有任务默认运行全部指标；
- LLM 指标初期 threshold=None：先采集分数、建立人工校准集，再确定生产门禁；
- 确定性硬门禁（执行状态、Verifier、Project Verifier）优先，LLM 不能覆盖硬失败。
"""
from __future__ import annotations

from typing import Any, Dict, List

from .schema import build_profile_snapshot


def _metric(
    key: str,
    engine: str,
    metric: str = "",
    *,
    required: bool = False,
    threshold: float | None = None,
    params: Dict[str, Any] | None = None,
    preconditions: List[str] | None = None,
    primary: bool = False,
    description: str = "",
    enabled: bool = True,
) -> Dict[str, Any]:
    return {
        "key": key,
        "engine": engine,
        "metric": metric or key,
        "enabled": enabled,
        "required": required,
        "threshold": threshold,
        "params": params or {},
        "preconditions": preconditions or [],
        "metric_version": "1",
        "primary": primary,
        "description": description,
    }


_EXECUTION = _metric(
    "platform_execution", "platform", "execution_state", required=True,
    description="Agent 执行是否成功（确定性事实，不调用 LLM）",
)
_VERIFIER = _metric(
    "platform_verification", "platform", "verification",
    params={"use_trial_method": True},
    description="用例声明的确定性 Verifier（文本/约束/工具/产物/工程验收）",
)


BUILTIN_PROFILES: List[Dict[str, Any]] = [
    {
        "key": "agent_general_v1",
        "name": "通用 Agent",
        "description": "通用任务：任务完成度与步骤效率，执行状态为硬门禁。",
        "task_types": ["direct_qa", "multi_step_reasoning", "instruction_following"],
        "metrics": [
            _EXECUTION,
            _VERIFIER,
            _metric("task_completion", "deepeval", "TaskCompletionMetric",
                    primary=True, description="是否完成用户任务（Trajectory/E2E）"),
            _metric("step_efficiency", "deepeval", "StepEfficiencyMetric",
                    description="是否存在重复、冗余步骤"),
        ],
    },
    {
        "key": "agent_planning_v1",
        "name": "规划任务",
        "description": "显式计划任务：计划质量、执行遵循与任务完成度。",
        "task_types": ["multi_step_reasoning", "long_document", "deep_research"],
        "metrics": [
            _EXECUTION,
            _metric("plan_quality", "deepeval", "PlanQualityMetric",
                    params={"plan_required": True},
                    preconditions=["plan_required"],
                    description="计划是否合理、完整"),
            _metric("plan_adherence", "deepeval", "PlanAdherenceMetric",
                    params={"plan_required": True},
                    preconditions=["plan_required"],
                    description="执行是否遵循显式计划（无计划记为 not_applicable）"),
            _metric("task_completion", "deepeval", "TaskCompletionMetric",
                    primary=True),
        ],
    },
    {
        "key": "agent_tool_v1",
        "name": "工具任务",
        "description": "多工具任务：工具选择、参数正确性与任务完成度。",
        "task_types": ["tool_use"],
        "metrics": [
            _EXECUTION,
            _metric("platform_verification", "platform", "verification",
                    params={"use_trial_method": True}),
            _metric("tool_correctness", "deepeval", "ToolCorrectnessMetric",
                    preconditions=["expected_tools_required"]),
            _metric("argument_correctness", "deepeval", "ArgumentCorrectnessMetric",
                    preconditions=["tool_calls_required"]),
            _metric("task_completion", "deepeval", "TaskCompletionMetric",
                    primary=True),
        ],
    },
    {
        "key": "agent_rag_v1",
        "name": "RAG 任务",
        "description": "检索增强任务：忠实度、回答相关性与检索内容相关性。",
        "task_types": ["direct_qa", "long_document", "deep_research"],
        "metrics": [
            _EXECUTION,
            _metric("faithfulness", "deepeval", "FaithfulnessMetric",
                    preconditions=["retrieval_context_required"]),
            _metric("answer_relevancy", "deepeval", "AnswerRelevancyMetric",
                    preconditions=["retrieval_context_required"], primary=True),
            _metric("contextual_relevancy", "deepeval", "ContextualRelevancyMetric",
                    preconditions=["retrieval_context_required"]),
            _metric("contextual_precision", "deepeval", "ContextualPrecisionMetric",
                    preconditions=["retrieval_context_required",
                                   "expected_output_required"],
                    enabled=False,
                    description="有可靠参考信息时启用（默认关闭，避免无参考信息误判）"),
            _metric("contextual_recall", "deepeval", "ContextualRecallMetric",
                    preconditions=["retrieval_context_required",
                                   "expected_output_required"],
                    enabled=False,
                    description="有可靠参考信息时启用（默认关闭，避免无参考信息误判）"),
        ],
    },
    {
        "key": "agent_multiturn_v1",
        "name": "多轮对话",
        "description": "多轮任务：对话完整性、轮次相关性与知识保持。",
        "task_types": ["multi_turn"],
        "metrics": [
            _EXECUTION,
            _metric("platform_verification", "platform", "verification",
                    params={"use_trial_method": True}),
            _metric("conversation_completeness", "deepeval",
                    "ConversationCompletenessMetric",
                    preconditions=["conversation_required"], primary=True),
            _metric("turn_relevancy", "deepeval", "TurnRelevancyMetric",
                    preconditions=["conversation_required"]),
            _metric("knowledge_retention", "deepeval", "KnowledgeRetentionMetric",
                    preconditions=["conversation_required"]),
        ],
    },
    {
        "key": "agent_coding_v1",
        "name": "Coding Agent",
        "description": "工程任务：Build / Unit Test / API / Browser E2E 为确定性硬门禁。",
        "task_types": ["project_build"],
        "metrics": [
            _EXECUTION,
            _metric("platform_project_verification", "platform", "verification",
                    required=True,
                    params={"use_trial_method": True,
                            "force_method": "project_verification"},
                    description="工程验收硬门禁（不允许 LLM 高分覆盖）"),
            _metric("task_completion", "deepeval", "TaskCompletionMetric",
                    primary=True),
            _metric("step_efficiency", "deepeval", "StepEfficiencyMetric"),
            _metric("requirement_coverage", "custom", "RequirementCoverageMetric",
                    params={"requirements_from": ["metadata.requirements",
                                                  "metadata.requirement_list"]}),
        ],
        "hard_gates": [
            {"key": "project_verification", "metric_key":
                "platform_project_verification",
             "description": "Build / Test / API / Browser E2E 必须通过",
             "on_missing": "inconclusive"},
        ],
    },
    {
        "key": "agent_team_v1",
        "name": "Agent Team",
        "description": "多 Agent 协作：任务完成、效率与团队协调确定性事实。",
        "task_types": ["team_collab"],
        "metrics": [
            _EXECUTION,
            _metric("platform_verification", "platform", "verification",
                    params={"use_trial_method": True}),
            _metric("team_coordination", "custom", "TeamCoordinationMetric",
                    required=True,
                    params={"require_team": True},
                    preconditions=["team_evidence_required"]),
            _metric("task_completion", "deepeval", "TaskCompletionMetric",
                    primary=True),
            _metric("step_efficiency", "deepeval", "StepEfficiencyMetric"),
        ],
    },
    {
        "key": "agent_long_horizon_v1",
        "name": "长程任务",
        "description": "长程任务：任务完成、效率、上下文连续性与恢复正确性。",
        "task_types": ["long_document", "deep_research", "project_build"],
        "metrics": [
            _EXECUTION,
            _metric("task_completion", "deepeval", "TaskCompletionMetric",
                    primary=True),
            _metric("step_efficiency", "deepeval", "StepEfficiencyMetric"),
            _metric("context_continuity", "custom", "ContextContinuityMetric"),
            _metric("recovery_correctness", "custom", "RecoveryCorrectnessMetric",
                    preconditions=["tool_failure_required"]),
        ],
    },
]

DEFAULT_PROFILE_KEY = "agent_general_v1"

# task_type → Profile key（显式选择 Profile 时优先使用显式值）
TASK_TYPE_PROFILE = {
    "direct_qa": "agent_general_v1",
    "multi_step_reasoning": "agent_planning_v1",
    "tool_use": "agent_tool_v1",
    "instruction_following": "agent_general_v1",
    "multi_turn": "agent_multiturn_v1",
    "adversarial": "agent_general_v1",
    "project_build": "agent_coding_v1",
    "long_document": "agent_long_horizon_v1",
    "complex_math": "agent_planning_v1",
    "deep_research": "agent_long_horizon_v1",
    "team_collab": "agent_team_v1",
    "error_recovery": "agent_long_horizon_v1",
    "interrupt_recovery": "agent_long_horizon_v1",
}


def builtin_profile_keys() -> List[str]:
    return [profile["key"] for profile in BUILTIN_PROFILES]


def get_builtin_profile(key: str) -> Dict[str, Any] | None:
    for profile in BUILTIN_PROFILES:
        if profile["key"] == key:
            return profile
    return None


def build_builtin_snapshot(key: str, version: int = 1) -> Dict[str, Any]:
    profile = get_builtin_profile(key)
    if profile is None:
        raise KeyError(f"未知内置 Profile: {key}")
    return build_profile_snapshot(
        key=profile["key"],
        version=version,
        name=profile.get("name") or profile["key"],
        description=profile.get("description") or "",
        task_types=profile.get("task_types") or [],
        metrics=profile["metrics"],
        hard_gates=profile.get("hard_gates") or [],
    )


def resolve_builtin_key_for_task(task_type: str | None) -> str:
    return TASK_TYPE_PROFILE.get((task_type or "").strip(), DEFAULT_PROFILE_KEY)
