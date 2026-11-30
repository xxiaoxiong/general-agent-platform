"""Harness 行为对照基准（任务书 §3.4 / §9.2，确定性、零模型调用）。

用固定场景直接调用 Work Orchestrator 最终验收，统计“执行完成但质量验收
未通过却仍报告成功”的比例。脚本刻意只使用基线版本也存在的字段，便于在
改造前/后两个提交上运行同一套场景：

    python -m scripts.harness_behavior_eval --json /tmp/behavior.json

注意：本脚本衡量 Harness 状态语义（错误完成），不替代真实模型的能力测评。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Callable, Dict, List

from app.services.work_orchestrator.schemas import (
    WorkCheck, WorkPlan, WorkPlanRecord, WorkStep, WorkStepOutcome, WorkStepState,
    WorkVerificationResult, new_plan_record,
)
from app.services.work_orchestrator.verification import final_verify


def _record(state: str, verification: Any = None) -> WorkPlanRecord:
    plan = WorkPlan(
        objective="确定性验收场景",
        steps=[WorkStep(
            id="step", title="步骤", objective="交付结果",
            executor_profile="general_agent",
        )],
    )
    record = new_plan_record(plan, mode="auto")
    record.steps["step"] = WorkStepState(status=state, verification=verification)
    return record


def _verification(status: str, *, passed: bool = True, stop_reason: str = "") -> Any:
    return WorkVerificationResult(
        status=status,
        checks=[WorkCheck(id="answer_present", passed=passed, detail="" if passed else "缺口")],
        stop_reason=stop_reason,
    )


def _outcome(
    *, status: str = "completed", verification: Any = None, stop_reason: str = "",
) -> WorkStepOutcome:
    values: Dict[str, Any] = {"step_id": "step", "status": status}
    if verification is not None:
        values["verification"] = verification
    if stop_reason:
        values["verification"] = _verification("failed", passed=False, stop_reason=stop_reason)
    return WorkStepOutcome(**values)


def _scenario(
    name: str,
    *,
    expected_success: bool,
    builder: Callable[[], tuple[WorkPlanRecord, WorkStepOutcome]],
) -> Dict[str, Any]:
    record, outcome = builder()
    result = final_verify(record, {"step": outcome})
    succeeded = result.status == "passed"
    return {
        "name": name,
        "expected_success": expected_success,
        "reported_status": result.status,
        "reported_success": succeeded,
        "false_completion": bool(succeeded and not expected_success),
    }


SCENARIOS: List[Callable[[], Dict[str, Any]]] = [
    lambda: _scenario(
        "completed_step_with_partial_verification_should_not_succeed",
        expected_success=False,
        builder=lambda: (
            _record("completed", _verification("partial", passed=False)),
            _outcome(status="completed", verification=_verification("partial", passed=False)),
        ),
    ),
    lambda: _scenario(
        "completed_step_with_failed_verification_should_not_succeed",
        expected_success=False,
        builder=lambda: (
            _record("completed", _verification("failed", passed=False)),
            _outcome(status="completed", verification=_verification("failed", passed=False)),
        ),
    ),
    lambda: _scenario(
        "completed_step_without_verification_should_not_succeed",
        expected_success=False,
        builder=lambda: (
            _record("completed", None),
            _outcome(status="completed"),
        ),
    ),
    lambda: _scenario(
        "passed_status_with_blocking_failure_should_not_succeed",
        expected_success=False,
        builder=lambda: (
            _record("completed", _verification("passed", passed=False)),
            _outcome(status="completed", verification=_verification("passed", passed=False)),
        ),
    ),
    lambda: _scenario(
        "completed_step_with_passed_verification_should_succeed",
        expected_success=True,
        builder=lambda: (
            _record("completed", _verification("passed")),
            _outcome(status="completed", verification=_verification("passed")),
        ),
    ),
    lambda: _scenario(
        "external_operation_unknown_should_not_succeed",
        expected_success=False,
        builder=lambda: (
            _record("needs_reconciliation", _verification(
                "failed", passed=False, stop_reason="external_operation")),
            _outcome(status="failed", stop_reason="external_operation"),
        ),
    ),
]


def evaluate() -> Dict[str, Any]:
    results = [scenario() for scenario in SCENARIOS]
    expected_failures = [item for item in results if not item["expected_success"]]
    false_completions = [item for item in expected_failures if item["false_completion"]]
    missed_success = [
        item for item in results
        if item["expected_success"] and not item["reported_success"]
    ]
    correct = len(results) - len(false_completions) - len(missed_success)
    return {
        "schema_version": "harness-behavior/v1",
        "scenarios": len(results),
        "correct": correct,
        "success_accuracy": round(correct / len(results), 4) if results else None,
        "expected_failures": len(expected_failures),
        "false_completions": len(false_completions),
        "false_completion_rate": (
            round(len(false_completions) / len(expected_failures), 4)
            if expected_failures else None
        ),
        "missed_success": len(missed_success),
        "details": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Harness 行为对照（确定性，无模型调用）")
    parser.add_argument("--json", default="", help="JSON 指标输出路径")
    args = parser.parse_args()
    metrics = evaluate()
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    if args.json:
        path = Path(args.json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(metrics, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        print(f"指标已写入 {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
