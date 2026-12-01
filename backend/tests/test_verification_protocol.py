"""统一验收协议：partial/unverified 不得冒充完成（任务书 §3）。"""
from __future__ import annotations

from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.services.verification_protocol import (
    STATUS_FAILED, STATUS_PARTIAL, STATUS_PASSED, STATUS_UNVERIFIED,
    SEVERITY_BLOCKING, SEVERITY_WARNING, status_from_checks, worst_status,
)
from app.services.work_orchestrator import graph as graph_module
from app.services.work_orchestrator.adapters.base import (
    StepRuntimeEnv, failed_verification, step_status_for, unavailable_verification,
)
from app.services.work_orchestrator.graph import WorkOrchestrator
from app.services.work_orchestrator.schemas import (
    WorkArtifactRef, WorkCheck, WorkPlan, WorkPlanRecord, WorkStep, WorkStepOutcome,
    WorkStepState, WorkVerificationResult, new_plan_record,
)
from app.services.work_orchestrator.verification import final_verify


class FakeBus:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    async def publish(self, event) -> None:
        self.events.append((event.type, dict(event.data or {})))


class FakeRun:
    run_id = "run-protocol-1"
    user_id = 1
    status = "running"
    final_text_parts: list[str] = []
    summary: dict[str, Any] = {}

    def execution_lease(self):
        return None


class FakeAdapter:
    def __init__(self, outcome: WorkStepOutcome) -> None:
        self.outcome = outcome
        self.calls: list[str] = []

    async def execute(self, step, record, env, *, resume=None, attempt=1):
        self.calls.append(step.id)
        return self.outcome


def _step(step_id: str, profile: str = "general_agent", depends: list[str] | None = None) -> WorkStep:
    return WorkStep(
        id=step_id, title=step_id, objective=f"完成 {step_id}",
        executor_profile=profile, depends_on=depends or [],
    )


def _record(*steps: WorkStep) -> WorkPlanRecord:
    return new_plan_record(WorkPlan(objective="目标", steps=list(steps)), mode="auto")


def _env() -> StepRuntimeEnv:
    return StepRuntimeEnv(
        service=None, run=FakeRun(), ctx=type("Ctx", (), {
            "goal_mode": False, "agent_config": {}, "work_step_id": None,
        })(), bus=FakeBus(), provider={}, model_config={}, agent_config={},
        policy=None, tool_specs=[], checkpointer=InMemorySaver(), store=None,
        route={}, messages=[{"role": "user", "content": "目标"}], user_id=1,
    )


def test_status_aggregation_prefers_worst_and_warning_does_not_block():
    assert worst_status(STATUS_PASSED, STATUS_UNVERIFIED) == STATUS_UNVERIFIED
    assert worst_status(STATUS_UNVERIFIED, STATUS_PARTIAL) == STATUS_PARTIAL
    assert worst_status(STATUS_PARTIAL, STATUS_FAILED) == STATUS_FAILED
    checks = [
        {"id": "ok", "passed": True, "severity": SEVERITY_BLOCKING},
        {"id": "advisory", "passed": False, "severity": SEVERITY_WARNING},
    ]
    assert status_from_checks(checks) == STATUS_PASSED


def test_step_status_mapping_never_maps_partial_to_completed():
    assert step_status_for(STATUS_PASSED) == "completed"
    assert step_status_for(STATUS_PARTIAL) == "partial"
    assert step_status_for(STATUS_UNVERIFIED) == "unverified"
    assert step_status_for(STATUS_FAILED) == "failed"


def test_completed_step_with_failed_verification_fails_final():
    record = _record(_step("research"))
    record.steps["research"] = WorkStepState(
        status="completed",
        verification=WorkVerificationResult(
            status=STATUS_FAILED,
            checks=[WorkCheck(id="web_evidence", passed=False, detail="检索均失败")],
            missing_items=["检索均失败"],
        ),
    )
    outcome = WorkStepOutcome(
        step_id="research", status="completed",
        verification=record.steps["research"].verification,
    )
    result = final_verify(record, {"research": outcome})
    assert result.status == STATUS_FAILED
    assert any(item.id == "step_verification:research" for item in result.checks)
    assert "检索均失败" in result.missing_items


def test_passed_status_with_blocking_failure_is_still_failed():
    verification = WorkVerificationResult(
        status=STATUS_PASSED,
        checks=[WorkCheck(id="web_evidence", passed=False, detail="检索失败")],
    )
    record = _record(_step("research"))
    record.steps["research"] = WorkStepState(status="completed", verification=verification)
    outcome = WorkStepOutcome(
        step_id="research", status="completed", verification=verification,
    )
    result = final_verify(record, {"research": outcome})
    assert result.status == STATUS_FAILED


def test_missing_step_verification_is_unverified_not_passed():
    record = _record(_step("research"))
    record.steps["research"] = WorkStepState(status="completed")
    outcome = WorkStepOutcome(
        step_id="research", status="completed",
        verification=WorkVerificationResult(status=STATUS_UNVERIFIED),
    )
    result = final_verify(record, {"research": outcome})
    assert result.status == STATUS_UNVERIFIED
    assert result.stop_reason == "verification_unavailable"


def test_verifier_exception_result_cannot_complete_plan():
    unavailable = unavailable_verification("验收器超时")
    record = _record(_step("research"))
    record.steps["research"] = WorkStepState(
        status="unverified", verification=unavailable,
    )
    outcome = WorkStepOutcome(step_id="research", status="unverified", verification=unavailable)
    result = final_verify(record, {"research": outcome})
    assert result.status == STATUS_UNVERIFIED
    result_no_verification = final_verify(
        _record(_step("research")), {},
    )
    # 步骤从未执行：属于结构性失败，不能成功
    assert result_no_verification.status == STATUS_FAILED


def test_document_artifact_matches_docx_deliverable_without_suffix():
    """平台文档产物（document:24:1 + 标题）必须能满足 .docx 声明交付物。"""
    step = WorkStep(
        id="document", title="生成 Word", objective="生成报告",
        executor_profile="document_docx",
        deliverables=["agent_swarm_2026深度调研报告.docx"],
    )
    record = _record(step)
    artifact = WorkArtifactRef(
        path="document:24:1", name="agent_swarm_2026深度调研报告",
    )
    verification = WorkVerificationResult(
        status=STATUS_PASSED,
        checks=[WorkCheck(id="artifact_published", passed=True)],
    )
    record.steps["document"] = WorkStepState(
        status="completed", verification=verification, artifact_refs=[artifact],
    )
    outcome = WorkStepOutcome(
        step_id="document", status="completed",
        verification=verification, artifact_refs=[artifact],
    )
    result = final_verify(record, {"document": outcome})
    assert result.status == STATUS_PASSED
    assert not any(check.id.startswith("deliverable:") for check in result.checks)
    assert not any(check.id == "all_steps_completed" and not check.passed
                   for check in result.checks)


def test_budget_exceeded_step_has_failed_verification_and_fails_plan():
    verification = failed_verification("step_execution_blocked", "模型调用次数超过预算")
    record = _record(_step("research"))
    record.steps["research"] = WorkStepState(
        status="failed", error_code="budget_exceeded", verification=verification,
    )
    outcome = WorkStepOutcome(
        step_id="research", status="failed",
        verification=verification, error_code="budget_exceeded",
    )
    result = final_verify(record, {"research": outcome})
    assert result.status == STATUS_FAILED
    assert any(check.id == "step_verification:research" for check in result.checks)


@pytest.mark.asyncio
async def test_partial_step_plan_status_is_partial(monkeypatch):
    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr(graph_module, "persist_work_plan_record", _noop)
    verification = WorkVerificationResult(
        status=STATUS_PARTIAL,
        checks=[
            WorkCheck(id="answer_present", passed=True),
            WorkCheck(id="citations_present", passed=False, detail="来源未核实"),
        ],
        missing_items=["来源未核实"],
        repairable=False,
    )
    adapter = FakeAdapter(WorkStepOutcome(
        step_id="research", status="partial", summary="部分交付",
        final_text="有结论但来源不足", verification=verification,
    ))
    monkeypatch.setitem(graph_module._ADAPTERS, "research", adapter)
    env = _env()
    orchestrator = WorkOrchestrator(env)
    final = await orchestrator.drive(_record(_step("research", "research")))

    assert final.steps["research"].status == "partial"
    assert final.steps["research"].status != "completed"
    assert final.status == "partial"
    assert final.final_verification.status == STATUS_PARTIAL
    assert orchestrator.last_result["final_verification"]["status"] == STATUS_PARTIAL
    # partial 步骤的可用成果必须保留，不能因验收未通过而丢弃
    assert orchestrator.last_result["final_text"] == "有结论但来源不足"
    kinds = [event[0] for event in env.bus.events]
    assert "work_step_completed" not in kinds
    assert "work_step_partial" in kinds


def test_delivery_report_discloses_unresolved_items_and_marks_cost_unavailable():
    from types import SimpleNamespace

    from app.services.agent_runtime.delivery_report import build_delivery_report
    from app.services.assistant.task_contract import build_task_contract

    ctx = SimpleNamespace(
        task_contract=build_task_contract("研究行业趋势"),
        goal_contract={},
        budget=SimpleNamespace(max_model_calls=10, max_tool_calls=20, max_steps=30),
        model_calls=3, tool_calls=5, tokens_generated=1200,
        elapsed=lambda: 12.5,
    )
    verification = {
        "status": STATUS_PARTIAL,
        "checks": [
            {"id": "answer_present", "passed": True, "severity": "blocking", "detail": ""},
            {"id": "citations_present", "passed": False, "severity": "blocking",
             "detail": "需要引用 1 个已读取来源"},
        ],
        "missing_items": ["需要引用 1 个已读取来源"],
        "artifacts": [{"path": "report.md", "name": "report.md", "sha256": "a" * 64}],
        "stop_reason": "partial_delivery",
        "verifier_version": "verification/v2",
    }
    report = build_delivery_report(
        ctx, verification, repairs=1, final_status=STATUS_PARTIAL,
    )
    assert report["schema_version"] == "delivery/v1"
    assert report["verification_status"] == STATUS_PARTIAL
    assert report["final_status"] == STATUS_PARTIAL
    assert report["unresolved"] == ["需要引用 1 个已读取来源"]
    assert report["deliverables"][0]["path"] == "report.md"
    assert report["repairs"] == 1
    assert report["usage"]["model_calls"] == 3
    assert report["cost"]["available"] is False
    assert "actual_cost" in report["missing_metrics"]
    assert "project_verifier_duration" in report["missing_metrics"]
    # 未通过验收的交付不能被报告成 completed
    assert report["final_status"] != "completed"
