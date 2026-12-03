"""长程连续性：输入/输出 Token 恢复、150 轮压缩、100+ 工具输出外置。"""
from __future__ import annotations

import pytest
import pytest_asyncio
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from sqlalchemy import delete

from app.core.database import AsyncSessionLocal, init_db
from app.models.agent import Agent, AgentRun, AgentRunEvent, AgentToolExecution
from app.models.context_snapshot import AgentRunContextSnapshot
from app.models.user import User
from app.services.agent_runtime.context import ExecutionBudget, RuntimeContext, RunScope
from app.services.agent_runtime.context_manager.budget import ContextBudget, Priority
from app.services.agent_runtime.context_manager.compiler import ContextCompiler, ContextSection
from app.services.agent_runtime.context_manager.compressor import trim_emergency_tool_outputs
from app.services.agent_runtime.context_manager.estimator import estimate_messages
from app.services.agent_runtime.context_manager.policy import ContextPolicy
from app.services.agent_runtime.lifecycle import RunHandle
from app.services.agent_runtime.repositories.run_repository import RunRepository
from app.services.agent_runtime.service import AgentRuntimeService


@pytest_asyncio.fixture(autouse=True)
async def _db():
    await init_db()
    async with AsyncSessionLocal() as db:
        for model in (
            AgentRunContextSnapshot, AgentRunEvent, AgentToolExecution, AgentRun,
        ):
            await db.execute(delete(model))
        await db.execute(delete(Agent))
        await db.execute(delete(User))
        db.add(Agent(id=1, name="long-horizon-agent"))
        db.add(User(id=1, username="owner", email="owner@test.local", hashed_password="x"))
        await db.commit()
    yield


async def _seed_run(run_id: str = "run-long-horizon") -> str:
    async with AsyncSessionLocal() as db:
        repo = RunRepository(db)
        run, _ = await repo.create_run(
            run_id=run_id, agent_id=1, session_id=None, user_id=1,
            thread_id=f"thread-{run_id}",
            input_payload={"messages": [{"role": "user", "content": "长任务目标"}]},
        )
        assert await repo.claim(run.id, "w-long", 300) is not None
        await db.commit()
    return run_id


def _ctx(run_id: str, *, max_tokens: int) -> RuntimeContext:
    return RuntimeContext(
        scope=RunScope(user_id=1), run_id=run_id, thread_id=f"thread-{run_id}",
        agent_id=1, budget=ExecutionBudget(max_tokens_budget=max_tokens),
    )


def _handle(run_id: str) -> RunHandle:
    return RunHandle(
        run_id=run_id, agent_id=1, session_id=None, user_id=1,
        thread_id=f"thread-{run_id}",
    )


@pytest.mark.asyncio
async def test_input_and_output_tokens_survive_worker_restart():
    run_id = await _seed_run()
    svc = AgentRuntimeService()

    first = _ctx(run_id, max_tokens=200)
    await svc._load_budget(first, _handle(run_id))
    first.input_tokens += 80
    first.tokens_generated += 60
    first.input_tokens_estimated += 30
    first.tokens_estimated_generated += 20
    await svc._flush_budget(first, _handle(run_id))

    async with AsyncSessionLocal() as db:
        run = await RunRepository(db).get_run(run_id)
        assert int(run.budget_tokens) == 60
        assert int(run.budget_input_tokens) == 80
        assert int(run.budget_tokens_estimated) == 20
        assert int(run.budget_input_tokens_estimated) == 30

    # 模拟 Worker 重启：新 ctx 从 DB 恢复输入 + 输出累计（含估算来源）
    second = _ctx(run_id, max_tokens=200)
    await svc._load_budget(second, _handle(run_id))
    assert second.input_tokens == 80
    assert second.tokens_generated == 60
    assert second.input_tokens_estimated == 30
    assert second.tokens_estimated_generated == 20
    assert second.budget.exhausted_reason(
        second.steps, second.tool_calls, second.model_calls,
        tokens=second.input_tokens + second.tokens_generated,
    ) is None
    # 再消耗后跨过总预算（输入 + 输出）
    second.input_tokens += 40
    second.tokens_generated += 40
    assert second.budget.exhausted_reason(
        second.steps, second.tool_calls, second.model_calls,
        tokens=second.input_tokens + second.tokens_generated,
    ) is not None


def test_150_turns_survive_three_compactions_and_keep_p0_goal():
    goal = "最终目标：交付可运行服务，并保留所有硬约束"
    messages = [HumanMessage(id="goal", content=goal)]
    for index in range(150):
        messages.append(HumanMessage(id=f"u{index}", content=f"第 {index} 轮要求"))
        messages.append(AIMessage(id=f"a{index}", content=f"第 {index} 轮回答"))
        messages.append(ToolMessage(
            id=f"t{index}", tool_call_id=f"c{index}", name="execute_command",
            content=f"第 {index} 次工具输出 " * 800,
        ))

    policy = ContextPolicy.from_model_config(
        {"name": "test", "context_length": 8192, "max_tokens": 1024}
    )
    compiler = ContextCompiler(ContextBudget(policy))
    for round_index in range(3):
        # 每轮压缩前继续产生新的长工具输出（模拟长任务持续推进）
        for inner in range(12):
            messages.append(ToolMessage(
                id=f"round{round_index}-{inner}",
                tool_call_id=f"round-call-{round_index}-{inner}",
                name="execute_command",
                content=f"第 {round_index} 轮新增工具输出 " * 1200,
            ))
        replacements, stats = trim_emergency_tool_outputs(
            messages, keep_recent=policy.keep_recent_messages,
            preview_chars=policy.tool_preview_chars,
        )
        index = {item.id: item for item in messages}
        for replacement in replacements:
            index[replacement.id] = replacement
        messages = [index[item.id] for item in messages]
        assert stats["replaced"] > 0

    # 原始目标始终是第一条且未被修改
    assert isinstance(messages[0], HumanMessage)
    assert messages[0].id == "goal"
    assert messages[0].content == goal

    compiled = compiler.compile([
        ContextSection(
            key="goal", priority=Priority.P0, content=str(messages[0].content),
            source="user", trust="authoritative",
        ),
        ContextSection(
            key="recent_messages", priority=Priority.P1,
            content="\n".join(
                str(item.content) for item in messages[-8:] if isinstance(item.content, str)
            ),
        ),
    ])
    compiler.raise_if_overflow(compiled)
    assert "交付可运行服务" in compiled.render()


def test_100_tool_outputs_are_externalized_without_touching_recent():
    messages = [HumanMessage(id="goal", content="目标")]
    for index in range(120):
        messages.append(ToolMessage(
            id=f"tool-{index}", tool_call_id=f"call-{index}",
            name="read_file", content="大日志内容 " * 5000,
        ))
    before = estimate_messages(messages)
    replacements, stats = trim_emergency_tool_outputs(
        messages, keep_recent=8, preview_chars=400,
    )
    after = estimate_messages(replacements + messages[-8:])
    assert stats["replaced"] == 112
    assert after < before / 10
    replaced_ids = {item.id for item in replacements}
    assert all(f"tool-{index}" not in replaced_ids for index in range(112, 120))
    assert all(len(str(item.content)) < 2500 for item in replacements)
