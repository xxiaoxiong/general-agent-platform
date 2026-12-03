"""Context Compressor：显式摘要替换 + 紧急安全裁剪（任务书 §5.1.4）。"""
from __future__ import annotations

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import HumanMessage, ToolMessage

from app.services.agent_runtime.context import RunScope, RuntimeContext
from app.services.agent_runtime.context_manager.compressor import (
    build_platform_summarization_middleware,
    trim_emergency_tool_outputs,
)
from app.services.agent_runtime.context_manager.policy import ContextPolicy


def _policy(**overrides) -> ContextPolicy:
    config = {"name": "fake", "context_length": 4096, "max_tokens": 512}
    config.update(overrides)
    return ContextPolicy.from_model_config(config)


def _ctx(policy: ContextPolicy) -> RuntimeContext:
    ctx = RuntimeContext(
        scope=RunScope(user_id=1), run_id="run-compressor",
        thread_id="thread-compressor", agent_id=1,
        context_policy=policy,
    )
    return ctx


def test_platform_middleware_replaces_default_by_public_name():
    from deepagents.backends import StateBackend
    from deepagents.middleware.summarization import SummarizationMiddleware

    policy = _policy()
    middleware = build_platform_summarization_middleware(
        FakeListChatModel(responses=["ok"]), StateBackend(), policy=policy,
    )
    assert middleware.name == "SummarizationMiddleware"
    assert isinstance(middleware, SummarizationMiddleware)


def test_emergency_trim_preserves_original_goal_and_recent_messages():
    messages = [HumanMessage(id="goal", content="原始目标：交付可运行服务")]
    for index in range(40):
        messages.append(ToolMessage(
            id=f"tool-{index}", tool_call_id=f"call-{index}", name="read_file",
            content=("日志内容 " * 4000),
        ))
    messages.append(HumanMessage(id="latest-user", content="继续"))
    replacements, stats = trim_emergency_tool_outputs(
        messages, keep_recent=8, preview_chars=300,
    )
    replaced_ids = {item.id for item in replacements}
    assert stats["replaced"] > 0 and stats["freed_tokens"] > 0
    assert "goal" not in replaced_ids
    assert "latest-user" not in replaced_ids
    # 最近 8 条消息原样保留（消息总数 42：goal + 40 tools + latest）
    assert all(f"tool-{index}" not in replaced_ids for index in range(33, 40))
    assert all(f"tool-{index}" in replaced_ids for index in range(0, 33))


@pytest.mark.asyncio
async def test_middleware_emergency_trim_only_returns_replacements(monkeypatch):
    from deepagents.backends import StateBackend

    policy = _policy(context_length=4096, max_tokens=512)
    ctx = _ctx(policy)
    middleware = build_platform_summarization_middleware(
        FakeListChatModel(responses=["ok"]), StateBackend(), policy=policy, ctx=ctx,
    )
    messages = [HumanMessage(id="goal", content="目标")]
    for index in range(30):
        messages.append(ToolMessage(
            id=f"t{index}", tool_call_id=f"c{index}", name="execute_command",
            content="输出 " * 3000,
        ))
    update = await middleware.abefore_model({"messages": messages}, None)
    assert update is not None
    returned = update["messages"]
    assert all(getattr(item, "id", "") not in {"goal"} for item in returned)
    assert len(returned) < len(messages)
    assert ctx.context_stats["emergency_trimmed_messages"] == len(returned)


@pytest.mark.asyncio
async def test_summarization_failure_degrades_to_safe_trim():
    """摘要服务失败时降级为旧工具输出外置，原始目标等 P0 不得丢失（§5.1.4）。"""
    from deepagents.backends import StateBackend
    from langchain.agents.middleware.types import ModelRequest

    from app.services.agent_runtime.context_manager.compressor import (
        PlatformSummarizationMiddleware,
    )

    class _FailingSummaryBase:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        async def awrap_model_call(self, request, handler):
            raise RuntimeError("summary model unavailable")

    policy = _policy(context_length=4096, max_tokens=512)
    ctx = _ctx(policy)
    middleware = PlatformSummarizationMiddleware(
        FakeListChatModel(responses=["ok"]), backend=StateBackend(),
        policy=policy, ctx=ctx, base_cls=_FailingSummaryBase,
    )
    messages = [HumanMessage(id="goal", content="原始目标：交付可运行服务")]
    for index in range(30):
        messages.append(ToolMessage(
            id=f"t{index}", tool_call_id=f"c{index}", name="read_file",
            content="日志内容 " * 3000,
        ))
    messages.append(HumanMessage(id="latest", content="继续"))
    request = ModelRequest(
        model=FakeListChatModel(responses=["ok"]), messages=messages,
    )

    captured = {}

    async def handler(trimmed):
        captured["messages"] = list(trimmed.messages)
        return "ok"

    result = await middleware.awrap_model_call(request, handler)
    assert result == "ok"
    assert captured["messages"][0].id == "goal"
    assert len(captured["messages"]) == len(messages)
    assert any(
        "外置" in str(getattr(item, "content", ""))
        for item in captured["messages"]
    )
    assert ctx.context_stats["last_compaction_failed"] == "RuntimeError"
    assert ctx.context_stats["compaction_fallback"] == "safe_trim"
    assert ctx.context_stats["fallback_replaced_messages"] > 0


@pytest.mark.asyncio
async def test_summarization_failure_without_safe_trim_stops_explicitly():
    """没有可外置内容时不得静默继续，必须把失败显式抛出（§5.1.4）。"""
    from deepagents.backends import StateBackend
    from langchain.agents.middleware.types import ModelRequest

    from app.services.agent_runtime.context_manager.compressor import (
        PlatformSummarizationMiddleware,
    )

    class _FailingSummaryBase:
        def __init__(self, **kwargs):
            pass

        async def awrap_model_call(self, request, handler):
            raise RuntimeError("summary model unavailable")

    policy = _policy(context_length=4096, max_tokens=512)
    middleware = PlatformSummarizationMiddleware(
        FakeListChatModel(responses=["ok"]), backend=StateBackend(),
        policy=policy, ctx=_ctx(policy), base_cls=_FailingSummaryBase,
    )
    request = ModelRequest(
        model=FakeListChatModel(responses=["ok"]),
        messages=[HumanMessage(id="goal", content="原始目标")],
    )

    async def handler(trimmed):  # pragma: no cover - 不应被调用
        raise AssertionError("无安全裁剪时不得继续调用模型")

    with pytest.raises(RuntimeError, match="summary model unavailable"):
        await middleware.awrap_model_call(request, handler)


@pytest.mark.asyncio
async def test_incremental_summary_keeps_p0_goal_and_records_cursor(tmp_path):
    """增量摘要：游标可追溯、第二轮只压缩新增内容、原始目标不被摘要覆盖。"""
    from deepagents.backends import FilesystemBackend
    from langchain.agents.middleware.types import ModelRequest
    from langchain_core.messages import AIMessage

    policy = _policy(context_length=4096, max_tokens=512)
    ctx = _ctx(policy)
    middleware = build_platform_summarization_middleware(
        FakeListChatModel(responses=["历史摘要"]),
        FilesystemBackend(root_dir=str(tmp_path)),
        policy=policy, ctx=ctx,
    )
    messages = [HumanMessage(id="goal", content="原始目标：交付可运行服务")]
    for index in range(20):
        messages.append(ToolMessage(
            id=f"t{index}", tool_call_id=f"c{index}", name="read_file",
            content="日志内容 " * 2000,
        ))
    messages.append(HumanMessage(id="latest", content="继续"))

    captured = {}

    async def handler(request):
        captured["messages"] = list(request.messages)
        return AIMessage(content="ok")

    request = ModelRequest(
        model=FakeListChatModel(responses=["ok"]), messages=messages, state={},
    )
    result = await middleware.awrap_model_call(request, handler)
    event = result.command.update["_summarization_event"]
    assert event["cutoff_index"] > 0
    assert any(getattr(item, "id", None) == "goal" for item in captured["messages"])
    assert any(
        getattr(item, "additional_kwargs", {}).get("lc_source") == "summarization"
        for item in captured["messages"]
    )
    stats = ctx.context_stats
    assert stats["compactions"] == 1
    assert stats["last_compaction_cutoff_index"] == event["cutoff_index"]
    assert stats["last_compaction_source_hash"]
    assert stats["last_summary_hash"]
    assert stats["summary_prompt_version"] == "deepagents/0.7.34"

    # 第二轮：复用摘要游标，旧消息不再重复进入有效上下文
    second_captured = {}

    async def second_handler(request):
        second_captured["messages"] = list(request.messages)
        return AIMessage(content="ok2")

    request2 = ModelRequest(
        model=FakeListChatModel(responses=["ok2"]),
        messages=messages + [HumanMessage(id="next", content="继续第二步")],
        state={"_summarization_event": event},
    )
    await middleware.awrap_model_call(request2, second_handler)
    seen = second_captured["messages"]
    assert any(getattr(item, "id", None) == "goal" for item in seen)
    assert any(getattr(item, "id", None) == "next" for item in seen)
    assert not any(getattr(item, "id", None) == "t0" for item in seen)


@pytest.mark.asyncio
async def test_stale_summary_event_rebuilds_from_source_messages(tmp_path):
    """摘要版本变化时不得沿用旧摘要，必须从权威消息重建。"""
    from deepagents.backends import FilesystemBackend
    from langchain.agents.middleware.types import ModelRequest
    from langchain_core.messages import AIMessage

    from app.services.agent_runtime.context_manager.compressor import (
        SUMMARY_EVENT_VERSION,
    )

    policy = _policy(context_length=4096, max_tokens=512)
    ctx = _ctx(policy)
    middleware = build_platform_summarization_middleware(
        FakeListChatModel(responses=["重建摘要"]),
        FilesystemBackend(root_dir=str(tmp_path)),
        policy=policy, ctx=ctx,
    )
    messages = [HumanMessage(id="goal", content="原始目标：交付可运行服务")]
    for index in range(20):
        messages.append(ToolMessage(
            id=f"t{index}", tool_call_id=f"c{index}", name="read_file",
            content="日志内容 " * 2000,
        ))
    stale_event = {
        "cutoff_index": 999,
        "summary_message": HumanMessage(content="旧版本摘要"),
        "platform_summary_version": "platform-summary/v0",
    }
    captured = {}

    async def handler(request):
        captured["messages"] = list(request.messages)
        return AIMessage(content="ok")

    request = ModelRequest(
        model=FakeListChatModel(responses=["ok"]), messages=messages,
        state={"_summarization_event": stale_event},
    )
    result = await middleware.awrap_model_call(request, handler)
    assert ctx.context_stats["last_compaction_event_invalid"] == "summary_version_mismatch"
    assert all(
        "旧版本摘要" not in str(getattr(item, "content", ""))
        for item in captured["messages"]
    )
    rebuilt = result.command.update["_summarization_event"]
    assert rebuilt["platform_summary_version"] == SUMMARY_EVENT_VERSION
