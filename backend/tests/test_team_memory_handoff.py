"""Team Memory Handoff：Leader → Member 最小必要分发（任务书 §5.5）。"""
from __future__ import annotations

from app.services.agent_runtime.memory_router import MemoryBundle, MemoryItemView
from app.services.agent_runtime.team.runtime.member_context import MemberExecutionContext
from app.services.agent_runtime.team.runtime.member_factory import member_system_prompt
from app.services.agent_runtime.team.runtime.member_profile import MemberProfile


def _bundle() -> MemoryBundle:
    return MemoryBundle(items=[
        MemoryItemView(1, "project", "constraint", "所有接口必须鉴权", 0.9, "active"),
        MemoryItemView(2, "project", "project_fact", "前端使用 Vue 3", 0.9, "active"),
        MemoryItemView(3, "project", "project_fact", "后端使用 FastAPI", 0.9, "active"),
        MemoryItemView(4, "user", "preference", "回答使用中文", 0.9, "active"),
        MemoryItemView(5, "project", "milestone", "v2 已上线", 0.9, "active"),
    ])


def test_member_bundle_is_subset_and_keeps_constraints():
    full = _bundle()
    member = full.for_member("实现 FastAPI 鉴权接口", max_items=3)
    ids = {item.memory_id for item in member.items}
    assert 1 in ids  # 约束必须保留
    assert 3 in ids  # 与任务相关
    assert len(member.items) <= 3
    assert len(member.items) < len(full.items)
    # 成员不会拿到完整记忆库
    assert "v2 已上线" not in member.render()


def test_member_prompt_contains_only_handoff_memory():
    execution = MemberExecutionContext(
        team_run_id="team-1", member_id="m-1", role="backend",
        thread_id="t-1", task_id="task-1", objective="交付后端接口",
        task_brief="实现 FastAPI 鉴权接口",
        memory_context="## 长期记忆\n- [constraint] 所有接口必须鉴权",
    )
    prompt = member_system_prompt(
        execution, MemberProfile(role="backend", name="后端"), is_leader=False,
    )
    assert "所有接口必须鉴权" in prompt
    assert "## 长期记忆" in prompt


def test_member_prompt_without_memory_has_no_memory_block():
    execution = MemberExecutionContext(
        team_run_id="team-1", member_id="m-1", role="backend",
        thread_id="t-1", task_id="task-1", objective="交付后端接口",
        task_brief="实现接口",
    )
    prompt = member_system_prompt(
        execution, MemberProfile(role="backend", name="后端"), is_leader=False,
    )
    assert "长期记忆" not in prompt
