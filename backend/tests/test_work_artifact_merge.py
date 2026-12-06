"""WorkPlan 最终验收：同路径产物应取最新步骤的摘要。"""
from __future__ import annotations

from app.services.work_orchestrator.schemas import (
    WorkArtifactRef, WorkCheck, WorkPlan, WorkPlanRecord, WorkStep, WorkStepOutcome,
    WorkStepState, WorkVerificationResult,
)
from app.services.work_orchestrator.verification import final_verify


def _passed() -> WorkVerificationResult:
    return WorkVerificationResult(
        status="passed", checks=[WorkCheck(id="answer_present", passed=True)],
    )


def _artifact(size: int, digest: str) -> WorkArtifactRef:
    return WorkArtifactRef(path="research-notes.md", name="research-notes.md",
                           size=size, sha256=digest)


def test_same_path_artifact_uses_latest_step_digest():
    plan = WorkPlan(
        objective="采集页面并生成笔记",
        steps=[
            WorkStep(id="collect", title="采集", objective="打开页面",
                     executor_profile="browser_automation"),
            WorkStep(id="write", title="写文件", objective="生成笔记",
                     executor_profile="coding", depends_on=["collect"]),
        ],
    )
    record = WorkPlanRecord(plan=plan)
    record.steps["collect"] = WorkStepState(
        status="completed", artifact_refs=[_artifact(647, "a" * 64)],
    )
    record.steps["write"] = WorkStepState(
        status="completed", artifact_refs=[_artifact(728, "b" * 64)],
    )
    outcomes = {
        "collect": WorkStepOutcome(
            step_id="collect", status="completed", verification=_passed(),
            artifact_refs=[_artifact(647, "a" * 64)],
        ),
        "write": WorkStepOutcome(
            step_id="write", status="completed", verification=_passed(),
            artifact_refs=[_artifact(728, "b" * 64)],
        ),
    }
    result = final_verify(record, outcomes)
    assert result.status == "passed"
    assert len(result.artifact_refs) == 1
    assert result.artifact_refs[0].size == 728
    assert result.artifact_refs[0].sha256 == "b" * 64
