"""统一最终验收：所有必需步骤、交付物、证据与未决副作用（任务书 §9）。

不重写专业验证器：本模块只汇总各步骤已有的确定性验证结果，并检查
WorkPlan 级别的交付完整性。
"""
from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any

from app.observability import metrics
from app.services.verification_protocol import (
    STATUS_FAILED, STATUS_PARTIAL, STATUS_PASSED, STATUS_UNVERIFIED,
    VERIFIER_VERSION, worst_status,
)

from .schemas import (
    WorkArtifactRef, WorkCheck, WorkPlanRecord, WorkStepOutcome, WorkStepState,
    WorkVerificationResult,
)

_FILE_SUFFIXES = {
    ".docx", ".xlsx", ".pptx", ".pdf", ".md", ".txt", ".csv", ".json",
    ".zip", ".html", ".png", ".jpg", ".jpeg",
}
_IGNORE_SUFFIXES = {"research_sources", "comparison_analysis", "analysis", "report"}


def _deliverable_is_file(value: str) -> bool:
    text = str(value or "").strip().casefold()
    if not text or text in _IGNORE_SUFFIXES:
        return False
    if text.startswith(("document:", "project:")):
        return True
    suffix = PurePosixPath(text.replace(" ", "_")).suffix
    return suffix in _FILE_SUFFIXES


def _artifact_matches(artifact: WorkArtifactRef, deliverable: str) -> bool:
    name = (artifact.name or "").casefold()
    path = (artifact.path or "").casefold()
    target = deliverable.casefold().strip()
    if not target:
        return False
    if target in name or target in path:
        return True
    if path.startswith(("document:", "project:")):
        # 平台文档/工程产物名通常不带扩展名（如 document:24:1 + 标题）：
        # 按标题主干匹配 .docx/.pdf 等声明交付物，不能误判为缺失。
        stem = PurePosixPath(target.replace(" ", "_")).stem.casefold()
        return bool(stem) and (stem in name or stem in path)
    return name.endswith(target) or path.endswith(target)


def _verification_detail(step, verification: WorkVerificationResult) -> str:
    missing = [str(item).strip() for item in verification.missing_items if str(item).strip()]
    if not missing:
        missing = [
            str(item.detail or item.id)
            for item in verification.blocking_failures
        ]
    if not missing and verification.status != STATUS_PASSED:
        missing = [f"步骤 {step.id} 验收状态为 {verification.status}"]
    return ("；".join(missing)[:600]) if missing else ""


def final_verify(
    record: WorkPlanRecord,
    outcomes: dict[str, WorkStepOutcome],
) -> WorkVerificationResult:
    """最终验收：读取每一步真实 VerificationResult，按统一语义聚合。

    步骤执行完成不等于验收通过：
    - 步骤 ``partial`` → 最终只能 ``partial``（不得成功）；
    - 步骤 ``unverified`` 或缺少验收结果 → 最终 ``unverified``；
    - 步骤失败/跳过/待核对 → 最终 ``failed``；
    - 只有全部步骤验收 ``passed`` 且 WorkPlan 级检查通过才允许成功。
    """
    checks: list[WorkCheck] = []
    artifacts: list[WorkArtifactRef] = []
    evidence: list[str] = []
    missing: list[str] = []
    step_statuses: list[str] = []
    unresolved = False
    structural_failed = False

    def _add_missing(items: list[str]) -> None:
        for item in items:
            text = str(item or "").strip()
            if text and text not in missing and len(missing) < 16:
                missing.append(text[:600])

    def _merge_artifact(items: list[WorkArtifactRef], item: WorkArtifactRef) -> None:
        """同一路径以最后出现的产物引用为准（后续步骤会更新文件内容与摘要）。"""
        for index, existing in enumerate(items):
            if existing.path == item.path:
                items[index] = item
                return
        items.append(item)

    steps = record.plan.steps
    for step in steps:
        state = record.steps.get(step.id) or WorkStepState()
        outcome = outcomes.get(step.id)
        verification = outcome.verification if outcome is not None else state.verification
        if outcome is not None:
            for item in outcome.artifact_refs:
                _merge_artifact(artifacts, item)
            for item in outcome.evidence_refs:
                if item not in evidence:
                    evidence.append(item)
            if outcome.verification.stop_reason == "external_operation":
                unresolved = True
        if state.status == "completed":
            for item in state.artifact_refs:
                _merge_artifact(artifacts, item)
            for item in state.evidence_refs:
                if item not in evidence:
                    evidence.append(item)
        if state.verification and state.verification.stop_reason == "external_operation":
            unresolved = True

        if state.status in {"partial", "unverified"}:
            step_status = state.status
        elif state.status == "completed":
            step_status = verification.status if verification is not None else STATUS_UNVERIFIED
        else:
            step_status = STATUS_FAILED
            structural_failed = True
            _add_missing([f"步骤 {step.id} 未完成（{state.status}）"])

        if (verification is not None and verification.status == STATUS_PASSED
                and verification.blocking_failures):
            # 状态与检查项不一致时以阻塞项为准，防止手写/旧版结果冒充通过
            step_status = STATUS_FAILED
            detail = _verification_detail(step, verification)
            checks.append(WorkCheck(
                id=f"step_verification:{step.id}", passed=False, detail=detail,
            ))
            _add_missing([detail or f"步骤 {step.id} 存在未通过的阻塞验收项"])
        elif verification is not None and verification.status != STATUS_PASSED:
            detail = _verification_detail(step, verification)
            checks.append(WorkCheck(
                id=f"step_verification:{step.id}", passed=False, detail=detail,
            ))
            _add_missing(list(verification.missing_items))
        elif verification is None and state.status in {"completed", "partial", "unverified"}:
            # 执行器未提供验收结果：不能默认通过
            checks.append(WorkCheck(
                id=f"step_verification:{step.id}", passed=False,
                detail=f"步骤 {step.id} 缺少可核验的验收结果",
            ))
            _add_missing([f"步骤 {step.id} 缺少验收结果"])

        step_statuses.append(step_status)

        if state.status in {"completed", "partial"}:
            for deliverable in step.deliverables:
                if not _deliverable_is_file(deliverable):
                    continue
                if not any(_artifact_matches(item, deliverable) for item in artifacts):
                    checks.append(WorkCheck(
                        id=f"deliverable:{step.id}", passed=False,
                        detail=f"缺少声明的交付物 {deliverable}",
                    ))
                    _add_missing([f"缺少声明的交付物 {deliverable}"])
                    structural_failed = True
                    break

    checks.append(WorkCheck(
        id="all_steps_completed", passed=not structural_failed,
        detail="" if not structural_failed else "存在未完成或失败的步骤",
    ))
    checks.append(WorkCheck(
        id="external_operation", passed=not unresolved,
        detail="存在未核对的外部副作用，不能自动确认完成" if unresolved else "",
    ))
    requires_artifacts = any(
        step.executor_profile in {"document_docx", "software_project"}
        or any(_deliverable_is_file(item) for item in step.deliverables)
        for step in steps
    )
    checks.append(WorkCheck(
        id="artifacts_present", passed=(not requires_artifacts) or bool(artifacts),
        detail="" if (not requires_artifacts or artifacts)
        else "最终计划没有产生可下载/可展示的交付物",
    ))

    status = worst_status(*step_statuses)
    if structural_failed or unresolved or any(
        not item.passed for item in checks
        if item.id in {"all_steps_completed", "external_operation", "artifacts_present"}
    ):
        status = STATUS_FAILED
    stop_reason = (
        "external_operation" if unresolved
        else "step_failed" if structural_failed
        else "verification_unavailable" if status == STATUS_UNVERIFIED
        else "partial_delivery" if status == STATUS_PARTIAL
        else ""
    )
    result = WorkVerificationResult(
        status=status, checks=checks[:32], evidence_refs=evidence[:16],
        artifact_refs=artifacts[:24], missing_items=missing,
        repairable=status in {STATUS_FAILED, STATUS_PARTIAL, STATUS_UNVERIFIED} and not unresolved,
        stop_reason=stop_reason, verifier_version=VERIFIER_VERSION,
    )
    metrics.inc_work_plan_verification(status)
    return result


def plan_digest(record: WorkPlanRecord) -> dict[str, Any]:
    verification = record.final_verification
    return {
        "plan_id": record.plan.plan_id,
        "revision": record.plan.revision,
        "mode": record.mode,
        "status": record.status,
        "step_count": record.step_count,
        "completed_count": record.completed_count,
        "repairs": record.repairs,
        "steps": [
            {
                "id": step.id,
                "title": step.title,
                "executor_profile": step.executor_profile,
                "status": (record.steps.get(step.id).status if record.steps.get(step.id) else "pending"),
                "summary": (record.steps.get(step.id).summary if record.steps.get(step.id) else ""),
                "artifact_count": len((record.steps.get(step.id).artifact_refs if record.steps.get(step.id) else [])),
            }
            for step in record.plan.steps
        ],
        "verification_status": verification.status if verification else "unknown",
    }


def compose_final_text(record: WorkPlanRecord, outcomes: dict[str, WorkStepOutcome]) -> str:
    """最终交付文本：优先最后一个有实际输出的文档/分析步骤。

    ``partial/unverified`` 步骤的成果仍属于可用交付，必须保留在最终文本中并披露
    未通过项，而不是因为验收未通过就丢弃。
    """
    ordered = [
        step for step in record.plan.steps
        if (record.steps.get(step.id).status if record.steps.get(step.id) else "")
        in {"completed", "partial", "unverified"}
    ]
    if not ordered:
        return ""
    last = ordered[-1]
    outcome = outcomes.get(last.id)
    if outcome is not None and outcome.final_text.strip():
        return outcome.final_text.strip()
    lines = ["工作计划已结束（存在未通过验收项）："]
    for step in record.plan.steps:
        state = record.steps.get(step.id)
        status = state.status if state else "pending"
        lines.append(f"- {step.title}：{'完成' if status == 'completed' else status}")
        if state and state.summary:
            lines.append(f"  {state.summary}")
    return "\n".join(lines)
