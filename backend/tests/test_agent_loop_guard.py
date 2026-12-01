"""内部工具重复调用熔断与“无命令执行能力”提示。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.agent_runtime.loop_guard import InternalToolLoopGuard
from app.services.agent_runtime.subagents import build_subagents
from app.services.agent_runtime.tools.policy import ToolPolicy


class _Ctx:
    """只实现提示词拼装需要的 agent_config，其余属性一律返回 None。"""

    agent_config: dict = {}

    def __getattr__(self, name: str):
        return None


def _ctx() -> _Ctx:
    return _Ctx()


@pytest.mark.asyncio
async def test_loop_guard_blocks_identical_internal_tool_calls():
    """write_file 等内部工具重复同一调用必须被熔断，而不是一直写到 Run 超时。"""
    guard = InternalToolLoopGuard(limit=3)
    calls = {"n": 0}

    async def handler(request):
        calls["n"] += 1
        return SimpleNamespace(content="ok", status="success")

    request = SimpleNamespace(tool_call={
        "name": "write_file",
        "args": {"file_path": "/tmp/execute_gen.py", "content": "python3 x.py"},
        "id": "call-1",
    })
    for _ in range(3):
        await guard.awrap_tool_call(request, handler)
    blocked = await guard.awrap_tool_call(request, handler)
    assert calls["n"] == 3
    assert getattr(blocked, "status", "") == "error"
    assert "完全相同参数" in blocked.content
    assert "不要通过写脚本文件来间接执行命令" in blocked.content


@pytest.mark.asyncio
async def test_loop_guard_allows_different_args_and_disabled():
    guard = InternalToolLoopGuard(limit=1)
    calls = {"n": 0}

    async def handler(request):
        calls["n"] += 1
        return SimpleNamespace(content="ok")

    first = SimpleNamespace(tool_call={"name": "write_file", "args": {"p": "a"}, "id": "1"})
    second = SimpleNamespace(tool_call={"name": "write_file", "args": {"p": "b"}, "id": "2"})
    await guard.awrap_tool_call(first, handler)
    await guard.awrap_tool_call(second, handler)
    assert calls["n"] == 2

    disabled = InternalToolLoopGuard(limit=0)
    for _ in range(5):
        await disabled.awrap_tool_call(first, handler)
    assert calls["n"] == 7


def test_subagent_prompt_discloses_missing_exec_capability():
    readonly = ToolPolicy(allowed_tools={"calculator", "web_search"})
    general = next(
        item for item in build_subagents(readonly) if item["name"] == "general-purpose"
    )
    assert "能力边界" in general["system_prompt"]

    exec_policy = ToolPolicy(allowed_tools={"calculator", "python_exec"})
    capable = next(
        item for item in build_subagents(exec_policy) if item["name"] == "general-purpose"
    )
    assert "能力边界" not in capable["system_prompt"]


def test_system_prompt_discloses_no_command_execution():
    from app.services.agent_runtime.factory import _compose_system_prompt

    ctx = _ctx()
    no_exec = _compose_system_prompt(
        ctx, [{"name": "write_file"}, {"name": "read_file"}],
    )
    assert "能力边界（无命令执行）" in no_exec
    with_exec = _compose_system_prompt(ctx, [{"name": "execute_command"}])
    assert "能力边界（无命令执行）" not in with_exec
