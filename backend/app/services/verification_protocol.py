"""统一验收协议（任务书 §3）。

执行状态（running/completed/failed/cancelled）不等于交付质量状态。所有执行
路径（DeepAgents 完成检查、Work Orchestrator 步骤/最终验收、脚本化验证器）
共用本模块定义的状态、严重级别与聚合规则：

- ``passed``：全部阻塞性验收项通过，证据充分；
- ``partial``：有可用成果，但至少一项必要验收未通过；
- ``failed``：关键验收失败或没有可用交付；
- ``unverified``：缺少足够证据/验证器不可用，无法判断是否正确。

聚合优先级：failed > partial > unverified > passed。验证器异常、超时或预算
耗尽不得默认通过；非阻塞警告不改变 passed。
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping

STATUS_PASSED = "passed"
STATUS_PARTIAL = "partial"
STATUS_FAILED = "failed"
STATUS_UNVERIFIED = "unverified"

VERIFICATION_STATUSES = (
    STATUS_PASSED, STATUS_PARTIAL, STATUS_FAILED, STATUS_UNVERIFIED,
)

SEVERITY_BLOCKING = "blocking"
SEVERITY_WARNING = "warning"
SEVERITY_INFO = "info"

SEVERITIES = (SEVERITY_BLOCKING, SEVERITY_WARNING, SEVERITY_INFO)

# 规则版本：写入每条 VerificationResult，便于历史结果回放与规则演进对比。
VERIFIER_VERSION = "verification/v2"

_STATUS_RANK = {
    STATUS_PASSED: 0,
    STATUS_UNVERIFIED: 1,
    STATUS_PARTIAL: 2,
    STATUS_FAILED: 3,
}


def normalize_status(value: Any, default: str = STATUS_UNVERIFIED) -> str:
    """未知/缺失状态一律按 ``unverified``，绝不默认通过。"""
    text = str(value or "").strip().lower()
    return text if text in _STATUS_RANK else default


def normalize_severity(value: Any, default: str = SEVERITY_BLOCKING) -> str:
    text = str(value or "").strip().lower()
    return text if text in SEVERITIES else default


def worst_status(*statuses: Any) -> str:
    """按 failed > partial > unverified > passed 聚合。"""
    result = STATUS_PASSED
    for value in statuses:
        status = normalize_status(value)
        if _STATUS_RANK[status] > _STATUS_RANK[result]:
            result = status
    return result


def _check_passed(check: Any) -> bool:
    if isinstance(check, Mapping):
        return bool(check.get("passed"))
    return bool(getattr(check, "passed", False))


def _check_severity(check: Any) -> str:
    if isinstance(check, Mapping):
        return normalize_severity(check.get("severity"))
    return normalize_severity(getattr(check, "severity", None))


def status_from_checks(
    checks: Iterable[Any], *, answer_present: bool = True,
    exclude_passed_ids: Iterable[str] = (),
) -> str:
    """按阻塞性检查聚合状态；警告失败不降级。

    - 回答缺失 → failed（没有可用交付）；
    - 阻塞性失败占阻塞项一半及以上 → failed（关键验收失败）；
    - 否则 → partial（有可用成果但仍有未通过项）；
    - 没有阻塞性失败 → passed。
    """
    if not answer_present:
        return STATUS_FAILED
    materialized = list(checks)
    blocking = [check for check in materialized if _check_severity(check) == SEVERITY_BLOCKING]
    blocking_failures = [check for check in blocking if not _check_passed(check)]
    if not blocking_failures:
        return STATUS_PASSED
    excluded = {str(item) for item in exclude_passed_ids}
    denominator = [
        check for check in blocking
        if not (_check_id(check) in excluded and _check_passed(check))
    ]
    if len(blocking_failures) * 2 >= max(1, len(denominator)):
        return STATUS_FAILED
    return STATUS_PARTIAL


def _check_id(check: Any) -> str:
    value = check.get("id") if isinstance(check, Mapping) else getattr(check, "id", "")
    return str(value or "")


def failed_check_ids(checks: Iterable[Any]) -> list[str]:
    """阻塞性失败的检查 ID（用于返工反馈与缺口披露）。"""
    ids: list[str] = []
    for check in checks:
        if _check_passed(check) or _check_severity(check) != SEVERITY_BLOCKING:
            continue
        check_id = check.get("id") if isinstance(check, Mapping) else getattr(check, "id", "")
        text = str(check_id or "").strip()
        if text and text not in ids:
            ids.append(text)
    return ids


def missing_items_from_checks(checks: Iterable[Any], limit: int = 12) -> list[str]:
    """把未通过的阻塞项转换为可展示的缺口说明。"""
    items: list[str] = []
    for check in checks:
        if _check_passed(check) or _check_severity(check) != SEVERITY_BLOCKING:
            continue
        check_id = check.get("id") if isinstance(check, Mapping) else getattr(check, "id", "")
        detail = check.get("detail") if isinstance(check, Mapping) else getattr(check, "detail", "")
        text = str(detail or check_id or "").strip()
        if text and text not in items:
            items.append(text[:600])
        if len(items) >= limit:
            break
    return items
