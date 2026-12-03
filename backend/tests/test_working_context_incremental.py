"""Working Context Schema v2：稳定 ID、语义 diff、digest（任务书 §5.2.3）。"""
from __future__ import annotations

from app.services.agent_runtime.working_context import (
    SCHEMA_VERSION,
    build_context,
    digest_of,
    render_context,
)


def _context(**overrides):
    values = dict(
        goal="交付一个可运行的后端服务",
        constraints=["必须使用 Python"],
        acceptance_criteria=["接口可调用"],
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


def test_schema_v2_has_stable_ids_and_watermarks():
    first = _context()
    second = _context()
    assert first["schema_version"] == SCHEMA_VERSION == 2
    assert first["plan"][0]["id"].startswith("plan-")
    assert first["verified_facts"][0]["id"].startswith("fact-")
    assert first["artifacts"][0]["id"].startswith("artifact-")
    # 相同内容派生相同稳定 ID
    assert [item["id"] for item in first["plan"]] == [
        item["id"] for item in second["plan"]
    ]
    assert first["digest"] == second["digest"] == digest_of(first)


def test_same_count_content_change_is_detected():
    first = _context()
    current = _context(
        plan=[{"content": "实现接口", "status": "completed"},
              {"content": "补齐回归测试", "status": "pending"}],
        previous=first,
    )
    joined = "；".join(current["changes"])
    assert len(current["plan"]) == len(first["plan"])
    assert ("内容变化" in joined) or ("新增" in joined and "移除" in joined)


def test_same_count_status_change_is_detected():
    first = _context()
    current = _context(
        plan=[{"content": "实现接口", "status": "completed"},
              {"content": "补测试", "status": "completed"}],
        previous=first,
    )
    assert any("状态变化" in item for item in current["changes"])


def test_same_count_string_changes_are_detected():
    """约束 / 失败项数量不变但内容变化时，diff 也必须识别。"""
    first = _context()
    current = _context(
        constraints=["必须使用 Rust"],
        failures=["回归测试未通过"],
        previous=first,
    )
    joined = "；".join(current["changes"])
    assert "约束内容变化" in joined
    assert "失败/缺口内容变化" in joined


def test_deletion_and_pending_side_effects_are_tracked():
    first = _context(
        pending_side_effects=[{
            "tool": "http_request", "action": "POST /hooks",
            "status": "unknown", "evidence_refs": ["tool_execution:9"],
        }],
    )
    current = _context(
        artifacts=[],
        pending_side_effects=[],
        previous=first,
    )
    joined = "；".join(current["changes"])
    assert "产物" in joined
    assert "未决副作用" in joined
    rendered = render_context(first)
    assert "Pending Side Effects" in rendered
    assert "禁止直接重试" in rendered


def test_render_keeps_p0_sections():
    text = render_context(_context())
    for heading in (
        "### Goal", "### Plan", "### Verified Facts", "### Decisions",
        "### Progress", "### Failures", "### Next Actions", "### Artifacts",
    ):
        assert heading in text
    assert "交付一个可运行的后端服务" in text
    assert "必须使用 Python" in text
    assert "接口可调用" in text
