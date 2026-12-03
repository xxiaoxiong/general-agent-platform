"""执行预算：Token 预算必须真正参与判定，输入 Token 必须累计。"""
from __future__ import annotations

from app.services.agent_runtime.context import (
    ExecutionBudget, ModelUsageCallback, RuntimeContext, RunScope, _usage_tokens,
)


def test_token_budget_participates_in_exhaustion_check():
    budget = ExecutionBudget(max_tokens_budget=100)
    assert budget.exhausted_reason(1, 1, 1, tokens=50) is None
    reason = budget.exhausted_reason(1, 1, 1, tokens=101)
    assert reason and "Token" in reason
    # 未提供 Token 计数时不能误判；0/None 表示不限制
    assert budget.exhausted_reason(1, 1, 1) is None
    assert ExecutionBudget(max_tokens_budget=None).exhausted_reason(1, 1, 1, tokens=10**9) is None


def test_usage_tokens_reads_input_and_output_metadata():
    class Message:
        usage_metadata = {"input_tokens": 7, "output_tokens": 5}

    class Generation:
        message = Message()

    class Response:
        generations = [[Generation()]]
        llm_output = None

    assert _usage_tokens(Response()) == (7, 5)

    class LlmResponse:
        generations = []
        llm_output = {"token_usage": {"prompt_tokens": 9, "completion_tokens": 4}}

    assert _usage_tokens(LlmResponse()) == (9, 4)


def test_execution_budget_guard_blocks_before_model_call():
    """普通对话也必须真正拦截输入 + 输出 Token 总预算（任务书 §6）。"""
    import pytest

    from app.services.agent_runtime.context_manager.guard import ExecutionBudgetGuard
    from app.services.agent_runtime.tools.policy import BudgetExceededError

    ctx = RuntimeContext(
        scope=RunScope(user_id=1), run_id="r-guard", thread_id="t-guard",
        agent_id=1, budget=ExecutionBudget(max_tokens_budget=100),
    )
    guard = ExecutionBudgetGuard(ctx)
    ctx.input_tokens = 60
    ctx.tokens_generated = 60
    with pytest.raises(BudgetExceededError):
        guard.before_model({}, None)
    ctx.input_tokens = 20
    ctx.tokens_generated = 20
    assert guard.before_model({}, None) is None


def test_missing_usage_is_marked_as_estimated():
    """模型未返回 usage 时，估算输入/输出必须单独标记来源（任务书 §6）。"""
    ctx = RuntimeContext(scope=RunScope(user_id=1), run_id="r-est", thread_id="t-est", agent_id=1)
    ctx.context_stats["last_input_tokens"] = 120
    callback = ModelUsageCallback(ctx)

    callback.on_chat_model_start({}, [], run_id="call-est")
    callback.on_llm_new_token("a", run_id="call-est")
    callback.on_llm_new_token("b", run_id="call-est")
    callback.on_chat_model_end(object(), run_id="call-est")

    assert ctx.tokens_generated == 2
    assert ctx.tokens_estimated_generated == 2
    assert ctx.input_tokens == 120
    assert ctx.input_tokens_estimated == 120
    assert ctx.context_stats["usage_estimated_calls"] == 1


def test_model_usage_callback_accumulates_input_tokens():
    ctx = RuntimeContext(scope=RunScope(user_id=1), run_id="r", thread_id="t", agent_id=1)
    callback = ModelUsageCallback(ctx)

    class Message:
        usage_metadata = {"input_tokens": 11, "output_tokens": 3}

    class Generation:
        message = Message()

    class Response:
        generations = [[Generation()]]
        llm_output = None

    callback.on_chat_model_start({}, [], run_id="call-1")
    callback.on_chat_model_end(Response(), run_id="call-1")
    assert ctx.model_calls == 1
    assert ctx.input_tokens == 11
    assert ctx.tokens_generated == 3


def test_team_member_usage_includes_input_tokens_in_parent_budget():
    """团队成员的输入 Token 必须回传父 Run 总预算（任务书 §6）。"""
    import asyncio

    from app.services.agent_runtime.team.runtime.member_manager import (
        MemberRuntimeManager,
    )

    manager = object.__new__(MemberRuntimeManager)
    manager.parent_ctx = RuntimeContext(
        scope=RunScope(user_id=1), run_id="r-team", thread_id="t-team", agent_id=1,
    )
    manager.usage_lock = asyncio.Lock()
    manager.flush_budget = None

    asyncio.run(manager._flush_usage({
        "model_calls": 1,
        "tool_calls": 2,
        "tokens": 10,
        "input_tokens": 90,
        "tokens_estimated": 4,
        "input_tokens_estimated": 6,
    }))

    ctx = manager.parent_ctx
    assert ctx.model_calls == 1 and ctx.tool_calls == 2 and ctx.steps == 1
    assert ctx.tokens_generated == 10
    assert ctx.input_tokens == 90  # 输入 Token 不再丢失
    assert ctx.tokens_estimated_generated == 4
    assert ctx.input_tokens_estimated == 6
