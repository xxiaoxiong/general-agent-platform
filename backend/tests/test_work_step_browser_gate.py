"""browser_automation 步骤必须留下真实浏览器记录。"""
from __future__ import annotations

from types import SimpleNamespace

from app.services.assistant.verification import ToolEvidence
from app.services.work_orchestrator.adapters.base import verify_deep_step
from app.services.work_orchestrator.adapters.deep_agent import _expected_artifacts
from app.services.work_orchestrator.schemas import WorkPlan, WorkPlanRecord, WorkStep


def _env() -> SimpleNamespace:
    return SimpleNamespace(
        agent_config={"capability_ids": ["general"]},
        tool_specs=[{"name": name} for name in (
            "browser_open", "browser_snapshot", "execute_command", "write_file",
        )],
    )


def _step() -> WorkStep:
    return WorkStep(
        id="collect", title="浏览器采集", objective="打开 https://example.com 并读取页面标题",
        executor_profile="browser_automation",
    )


def test_browser_automation_step_rejects_memory_only_answer():
    result = verify_deep_step(
        step=_step(), env=_env(),
        final_text="页面标题是 Example Domain。",
        evidence=[ToolEvidence("execute_command", "succeeded", output="ok")],
        external_handled=False,
    )
    assert result.status == "failed"
    assert any(check.id == "browser_evidence" and not check.passed for check in result.checks)


def test_browser_automation_step_accepts_real_browser_record():
    result = verify_deep_step(
        step=_step(), env=_env(),
        final_text="页面标题是 Example Domain。",
        evidence=[ToolEvidence(
            "browser_open", "succeeded",
            output='{"url":"https://example.com","title":"Example Domain","text_excerpt":"示例正文"}',
        )],
        external_handled=False,
    )
    assert not any(check.id == "browser_evidence" for check in result.checks)


def test_plan_deliverable_is_expected_for_coding_step_even_without_step_deliverables():
    """计划声明 research-notes.md、步骤未单独声明时，coding 步骤仍以该文件为交付物。"""
    plan = WorkPlan(
        objective="采集并生成笔记",
        deliverables=["research-notes.md"],
        steps=[
            WorkStep(id="collect", title="浏览器采集", objective="打开页面",
                     executor_profile="browser_automation"),
            WorkStep(id="gen", title="文件生成与验证", objective="生成文件并执行 wc -c",
                     executor_profile="coding", depends_on=["collect"]),
        ],
    )
    record = WorkPlanRecord(plan=plan)
    gen = plan.steps[1]
    assert _expected_artifacts(gen, record) == ["research-notes.md"]
    # 浏览器步骤不承担文件交付义务
    assert _expected_artifacts(plan.steps[0], record) == []
