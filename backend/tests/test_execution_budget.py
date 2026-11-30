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
