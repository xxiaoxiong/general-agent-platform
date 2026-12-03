"""执行预算守卫：在每次模型调用前统一检查次数 / 步数 / Token 总预算。

`CompletionMiddleware` 只在复杂任务（TaskContract）挂载；普通对话仍必须有
Run 级预算拦截，尤其是输入 + 输出 Token 总预算（任务书 §6）。
"""
from __future__ import annotations

from typing import Any

from langchain.agents.middleware import AgentMiddleware

from ..context import RuntimeContext
from ..tools.policy import BudgetExceededError


class ExecutionBudgetGuard(AgentMiddleware):
    """所有执行器共享的预算闸门（只检查，不计数）。"""

    def __init__(self, ctx: RuntimeContext) -> None:
        self.ctx = ctx

    @property
    def name(self) -> str:  # noqa: D102 - 中间件唯一名
        return "ExecutionBudgetGuard"

    def _check(self) -> None:
        ctx = self.ctx
        reason = ctx.budget.exhausted_reason(
            ctx.steps + 1, ctx.tool_calls, ctx.model_calls + 1,
            tokens=ctx.tokens_generated + ctx.input_tokens,
        )
        if reason:
            raise BudgetExceededError(reason)

    def before_model(self, state: Any, runtime: Any):  # noqa: ANN001
        self._check()
        return None

    async def abefore_model(self, state: Any, runtime: Any):  # noqa: ANN001
        self._check()
        return None
