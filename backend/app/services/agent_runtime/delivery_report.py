"""统一交付报告（任务书 §7.2）。

每个复杂任务在 Run summary 中生成机器可读的 ``delivery_report``：
原始目标、验收标准、交付物、逐项验收结果、证据缺口、修复次数与资源消耗。
执行状态（completed/failed/limit_exceeded）与交付质量状态（verification）
分开记录，UI/评测只依据本报告判断是否真正完成。
"""
from __future__ import annotations

from typing import Any, Dict, List

from app.services.verification_protocol import (
    SEVERITY_BLOCKING, VERIFIER_VERSION, normalize_status,
)

SCHEMA_VERSION = "delivery/v1"


def _check_rows(verification: Dict[str, Any] | None) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for item in (verification or {}).get("checks") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        rows.append({
            "id": str(item["id"])[:80],
            "passed": bool(item.get("passed")),
            "severity": str(item.get("severity") or SEVERITY_BLOCKING),
            "detail": str(item.get("detail") or "")[:600],
            **({"evidence": item.get("evidence")} if item.get("evidence") else {}),
        })
    return rows[:48]


def _acceptance(ctx: Any, checks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    goal = getattr(ctx, "goal_contract", None) or {}
    criteria = [
        item for item in (goal.get("acceptance_criteria") or [])
        if isinstance(item, dict) and item.get("id")
    ]
    if criteria:
        return [
            {
                "id": str(item.get("id"))[:40],
                "description": str(item.get("description") or "")[:300],
                "required": bool(item.get("required", True)),
                "status": str(item.get("status") or "pending"),
            }
            for item in criteria[:16]
        ]
    contract = getattr(ctx, "task_contract", None)
    if contract is not None:
        rows: List[Dict[str, Any]] = []
        for check_id in list(contract.completion_checks)[:16]:
            passed = next(
                (item["passed"] for item in checks if item["id"] == check_id), False,
            )
            rows.append({
                "id": str(check_id)[:80],
                "description": str(check_id),
                "required": True,
                "status": "passed" if passed else "failed",
            })
        return rows
    return []


def build_delivery_report(
    ctx: Any,
    verification: Dict[str, Any] | None,
    *,
    repairs: int = 0,
    final_status: str = "",
) -> Dict[str, Any]:
    checks = _check_rows(verification)
    contract = getattr(ctx, "task_contract", None)
    goal = getattr(ctx, "goal_contract", None) or {}
    goal_text = str(goal.get("objective") or (contract.goal if contract is not None else "") or "")
    status = normalize_status(
        (verification or {}).get("status"), default="unverified",
    )
    blocking_failed = [
        item for item in checks
        if not item["passed"] and item["severity"] == SEVERITY_BLOCKING
    ]
    warnings = [
        item for item in checks
        if not item["passed"] and item["severity"] != SEVERITY_BLOCKING
    ]
    artifacts = [
        {
            "path": str(item.get("path") or "")[:400],
            "name": str(item.get("name") or "")[:200],
            "sha256": str(item.get("sha256") or "")[:64],
            "download_url": str(item.get("download_url") or "")[:600],
        }
        for item in (verification or {}).get("artifacts") or []
        if isinstance(item, dict) and item.get("path")
    ][:24]
    budget = getattr(ctx, "budget", None)
    return {
        "schema_version": SCHEMA_VERSION,
        "verifier_version": str(
            (verification or {}).get("verifier_version") or VERIFIER_VERSION
        ),
        "goal": goal_text[:2000],
        "constraints": [
            str(item)[:300] for item in (goal.get("constraints") or [])[:8]
        ],
        "acceptance_criteria": _acceptance(ctx, checks),
        "deliverables": artifacts,
        "verification_status": status,
        "final_status": normalize_status(final_status or status),
        "checks": checks,
        "missing_items": [
            str(item)[:600] for item in (verification or {}).get("missing_items") or []
        ][:16],
        "unresolved": [item["detail"] or item["id"] for item in blocking_failed][:12],
        "warnings": [item["detail"] or item["id"] for item in warnings][:12],
        "stop_reason": str((verification or {}).get("stop_reason") or "")[:120],
        "repairs": int(repairs or 0),
        "usage": {
            "model_calls": int(getattr(ctx, "model_calls", 0) or 0),
            "tool_calls": int(getattr(ctx, "tool_calls", 0) or 0),
            "tokens_generated": int(getattr(ctx, "tokens_generated", 0) or 0),
            "input_tokens": int(getattr(ctx, "input_tokens", 0) or 0),
            "elapsed_seconds": round(ctx.elapsed(), 2) if hasattr(ctx, "elapsed") else 0,
            "budget": {
                "max_model_calls": int(getattr(budget, "max_model_calls", 0) or 0),
                "max_tool_calls": int(getattr(budget, "max_tool_calls", 0) or 0),
                "max_steps": int(getattr(budget, "max_steps", 0) or 0),
            },
        },
        # 无法获取真实账单时明确标记缺失，不把估算值当实际费用
        "cost": {"available": False, "reason": "平台未接入计费账单"},
        # 无法按调用粒度采集的耗时/费用显式标记缺失，避免被误读为 0
        "missing_metrics": [
            "model_call_duration",
            "tool_call_duration",
            "project_verifier_duration",
            "sandbox_duration",
            "actual_cost",
        ],
    }


def attach_delivery_report(
    summary: Dict[str, Any],
    ctx: Any,
    verification: Dict[str, Any] | None,
    *,
    repairs: int = 0,
    final_status: str = "",
) -> Dict[str, Any]:
    summary["delivery_report"] = build_delivery_report(
        ctx, verification, repairs=repairs, final_status=final_status,
    )
    return summary
