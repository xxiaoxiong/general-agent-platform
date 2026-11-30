"""结构化 Working Context：版本、压缩差异、恢复注入（任务书 §6）。"""
from __future__ import annotations

import pytest

from app.services.agent_runtime.completion import _execution_handoff
from app.services.agent_runtime.working_context import (
    build_context, digest_of, render_context,
)


def _context(**overrides):
    values = dict(
        goal="交付一个可运行的后端服务",
        constraints=["必须使用 Python"],
        plan=[{"content": "实现接口", "status": "completed"},
              {"content": "补测试", "status": "pending"}],
        verified_facts=[{"claim_id": "C1", "statement": "框架支持异步",
                         "status": "supported", "evidence_refs": ["src-1"]}],
        decisions=[{"iteration": "1", "status": "continue", "reason": "测试缺失"}],
        progress={"tool_calls": 5, "tokens": 1200, "files": ["app/main.py"]},
        failures=["测试未通过"],
        next_actions=["补齐测试"],
        artifacts=[{"path": "app/main.py", "sha256": "a" * 64}],
    )
    values.update(overrides)
    return build_context(**values)


def test_context_version_and_diff_track_compression_changes():
    first = _context()
    assert first["version"] == 1
    assert first["digest"] == digest_of(first)
    assert first["changes"] == ["首次生成结构化工作上下文"]

    second = _context(
        plan=[{"content": "实现接口", "status": "completed"},
              {"content": "补测试", "status": "completed"}],
        failures=[], next_actions=[], progress={"tool_calls": 9},
    )
    second = build_context(
        goal=second["goal"], constraints=second["constraints"], plan=second["plan"],
        verified_facts=second["verified_facts"], decisions=second["decisions"],
        progress=second["progress"], failures=second["failures"],
        next_actions=second["next_actions"], artifacts=second["artifacts"],
        previous=first,
    )
    assert second["version"] == 2
    assert second["previous_digest"] == first["digest"]
    joined = "；".join(second["changes"])
    assert "失败/缺口" in joined
    assert "完成/移除待办" in joined


def test_render_keeps_goal_facts_failures_next_actions_and_artifacts():
    text = render_context(_context())
    for heading in (
        "### Goal", "### Plan", "### Verified Facts", "### Decisions",
        "### Progress", "### Failures", "### Next Actions", "### Artifacts",
    ):
        assert heading in text
    assert "交付一个可运行的后端服务" in text
    assert "框架支持异步" in text
    assert "补齐测试" in text
    assert "app/main.py" in text


@pytest.mark.asyncio
async def test_resume_prefers_persisted_working_context_snapshot():
    from app.models.agent import AgentRun

    snapshot = _context()
    run = AgentRun(
        id="run-working-context",
        status="failed",
        input_payload={"messages": [{"role": "user", "content": "历史会话完整正文XYZ"}]},
        summary={"working_context": snapshot},
    )
    text = await _execution_handoff(None, run)
    assert "上次执行进度" in text
    assert f"Working Context v{snapshot['version']}" in text
    assert "### Verified Facts" in text
    assert "框架支持异步" in text
    assert "原始目标" in text  # 章节标题
    assert "历史会话完整正文XYZ" not in text  # 快照是任务认知，不是完整历史回放
