"""Context Policy / Budget / Compiler（任务书 §5.1.1 ~ §5.1.3）。"""
from __future__ import annotations

import pytest

from app.services.agent_runtime.context_manager.budget import (
    ContextBudget,
    ContextOverflowError,
    Priority,
)
from app.services.agent_runtime.context_manager.compiler import (
    ContextCompiler,
    ContextSection,
    truncate_to_tokens,
)
from app.services.agent_runtime.context_manager.estimator import estimate_messages, estimate_text
from app.services.agent_runtime.context_manager.policy import ContextPolicy


def _policy(**overrides) -> ContextPolicy:
    config = {
        "name": "test-model",
        "context_length": 32768,
        "max_tokens": 8192,
        "extra_params": {},
    }
    config.update(overrides)
    return ContextPolicy.from_model_config(config, provider_name="test")


def test_policy_separates_window_output_and_input_budget():
    policy = _policy()
    assert policy.context_length == 32768
    assert policy.max_output_tokens == 8192
    # 输出预留不超过窗口 25%（8192），安全余量 = max(512, 窗口 5%)
    assert policy.reserved_output_tokens == 8192
    assert policy.safety_margin_tokens == 1638
    assert policy.input_budget == 32768 - 8192 - 1638
    assert policy.warning_tokens < policy.compact_tokens < policy.emergency_tokens
    assert policy.source == "model_config"


def test_policy_falls_back_when_window_missing_and_caps_output_for_small_window():
    fallback = ContextPolicy.from_model_config({"name": "unknown"})
    assert fallback.context_length == 32768
    assert fallback.source.startswith("fallback")

    small = _policy(context_length=4096, max_tokens=8192)
    assert small.reserved_output_tokens == 1024  # 25% 上限
    assert small.input_budget == 4096 - 1024 - 512
    assert small.input_budget > 0


def test_policy_never_trusts_too_small_window():
    policy = ContextPolicy.from_model_config(
        {"name": "tiny", "context_length": 256, "max_tokens": 128}
    )
    assert policy.context_length == 2048


def test_budget_allocates_by_priority_and_truncates_low_priority():
    policy = _policy(context_length=4096, max_tokens=1024)
    budget = ContextBudget(policy)
    plan = budget.allocate([
        ("system", Priority.P0, 500),
        ("goal", Priority.P0, 300),
        ("recent_messages", Priority.P1, 4000),
        ("project_memory", Priority.P2, 4000),
        ("old_history", Priority.P3, 20000),
    ])
    by_key = {item.key: item for item in plan.sections}
    assert by_key["system"].allowed == 500
    assert by_key["goal"].allowed == 300
    assert by_key["recent_messages"].allowed <= budget.cap_for(
        "recent_messages", Priority.P1
    )
    assert by_key["old_history"].truncated
    assert plan.used <= plan.input_budget
    assert not plan.overflow


def test_p0_overflow_is_explicit_not_silently_truncated():
    policy = _policy(context_length=2048, max_tokens=256)
    compiler = ContextCompiler(ContextBudget(policy))
    compiled = compiler.compile([
        ContextSection(
            key="system", priority=Priority.P0,
            content="约束" * 5000, source="system", trust="authoritative",
        ),
        ContextSection(key="memory", priority=Priority.P2, content="项目事实" * 200),
    ])
    assert compiled.overflow
    assert compiled.gaps and compiled.gaps[0]["key"] == "system"
    with pytest.raises(ContextOverflowError):
        compiler.raise_if_overflow(compiled)


def test_compiler_orders_dedupes_and_truncates():
    policy = _policy(context_length=8192, max_tokens=1024)
    compiler = ContextCompiler(ContextBudget(policy))
    shared = "同一段内容" * 30
    compiled = compiler.compile([
        ContextSection(key="history", priority=Priority.P2, content=shared),
        ContextSection(key="goal", priority=Priority.P0, content="交付可运行服务"),
        ContextSection(key="dup", priority=Priority.P2, content=shared),
        ContextSection(key="recent", priority=Priority.P1, content="最近对话" * 2000),
    ])
    keys = [item.key for item in compiled.sections]
    assert keys[0] == "goal"  # P0 最前
    assert keys.index("recent") > keys.index("goal")
    assert "dup" in compiled.deduplicated
    recent = next(item for item in compiled.sections if item.key == "recent")
    assert recent.truncated and recent.tokens <= recent.original_tokens


def test_truncate_to_tokens_is_bounded_and_keeps_prefix():
    text = "第一段目标。" + "长内容" * 4000
    limited = truncate_to_tokens(text, 100)
    assert estimate_text(limited) <= 100
    assert limited.startswith("第一段目标")


def test_estimator_counts_tools_and_messages():
    assert estimate_text("hello world") > 0
    assert estimate_messages([{"role": "user", "content": "你好"}]) > 0
    from app.services.agent_runtime.context_manager.estimator import estimate_tools

    assert estimate_tools([{"name": "echo", "description": "x", "parameters": {}}]) > 0
