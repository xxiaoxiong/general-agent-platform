"""Platform Verifier Engine：确定性验收（任务书 §4 / §10）。

只验证客观事实，不调用 LLM：
- execution_state：Agent 执行是否成功；
- verification：用例声明的确定性 Verifier（文本 / 约束 / 工具 / 产物 / Mock 状态）；
- project_verification：解析工程验收工具的结构化 JSON Receipt（Build / Test /
  API / Browser），不再把字符串 ``"passed": true`` 作为唯一依据。
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from ..engines.base import MetricExecutionContext, MetricResult
from ..verifiers import VerifyContext, verify_output


def _result(
    spec: Any, *, status: str, score: Optional[float] = None,
    passed: Optional[bool] = None, reason: str = "",
    evidence_refs: Optional[List[str]] = None, error: Optional[str] = None,
    detail: Optional[Dict[str, Any]] = None,
) -> MetricResult:
    return MetricResult(
        metric_key=spec.key,
        metric_name=spec.metric or spec.key,
        engine="platform",
        engine_version="platform-verifier-v1",
        metric_version=getattr(spec, "metric_version", "1"),
        status=status,
        score=score,
        threshold=getattr(spec, "threshold", None),
        passed=passed,
        reason=reason,
        evidence_refs=evidence_refs or [],
        error=error,
        detail=detail or {},
    )


def _execution_state(ctx: MetricExecutionContext, spec: Any) -> MetricResult:
    ok = (ctx.execution_status or "") == "succeeded"
    return _result(
        spec,
        status="completed",
        score=1.0 if ok else 0.0,
        passed=ok,
        reason="Agent 执行成功" if ok else f"Agent 执行状态={ctx.execution_status}",
        evidence_refs=[f"execution:{ctx.execution_status}"],
        detail={"execution_status": ctx.execution_status},
    )


def _normalize_score(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    # 平台 Verifier / score_output 统一为 0~10，转为统一 0~1 口径
    value = value / 10.0
    return round(max(0.0, min(1.0, value)), 4)


def _parse_json(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                return None
    return None


def _structured_project_checks(
    ctx: MetricExecutionContext, spec: Any,
) -> Tuple[str, Optional[float], Optional[bool], str, List[str], Dict[str, Any]]:
    """解析工程验收 Receipt；返回 (status, score, passed, reason, refs, detail)。"""
    params = dict(getattr(spec, "params", {}) or {})
    tool_name = str(params.get("tool") or "verify_workspace_project")
    calls = [
        call for call in ctx.tool_calls
        if str(call.get("tool_name") or call.get("tool") or "") == tool_name
    ]
    succeeded = [
        call for call in calls
        if str(call.get("status") or "") == "succeeded"
    ]
    if not calls:
        return ("not_applicable", None, None,
                f"未发现工程验收调用（{tool_name}）", [], {"tool": tool_name})
    if not succeeded:
        errors = [str(call.get("error") or "")[:300] for call in calls
                  if call.get("error")]
        return ("failed", 0.0, False,
                f"工程验收工具未成功执行: {'; '.join(errors)[:500]}",
                [f"tool:{tool_name}"], {"tool": tool_name, "calls": len(calls)})

    receipts: List[Dict[str, Any]] = []
    for call in succeeded:
        parsed = _parse_json(call.get("result"))
        if isinstance(parsed, dict):
            receipts.append(parsed)
    if not receipts:
        return ("failed", 0.0, False,
                "工程验收未返回结构化 JSON Receipt（不得默认通过）",
                [f"tool:{tool_name}"], {"tool": tool_name})

    receipt = receipts[-1]
    checks = receipt.get("checks") if isinstance(receipt, dict) else None
    check_rows: List[Dict[str, Any]] = []
    if isinstance(checks, list) and checks:
        for item in checks[:50]:
            if not isinstance(item, dict):
                continue
            raw_passed = item.get("passed")
            if isinstance(raw_passed, bool):
                passed_flag = raw_passed
            else:
                passed_flag = str(item.get("status") or "").lower() == "passed"
            check_rows.append({
                "id": item.get("id") or item.get("check") or "check",
                "label": item.get("label") or item.get("name"),
                "passed": passed_flag,
                "status": item.get("status"),
                "detail": str(item.get("detail") or item.get("message") or "")[:300],
            })
        passed = all(row["passed"] for row in check_rows)
        reason = ("工程验收全部通过"
                  if passed else
                  "工程验收未通过：" + "、".join(
                      str(row["id"]) for row in check_rows if not row["passed"]))
        score = 1.0 if passed else 0.0
        return ("passed" if passed else "failed", score, passed, reason,
                [f"check:{row['id']}" for row in check_rows],
                {"tool": tool_name, "checks": check_rows,
                 "source_digest": receipt.get("source_digest")})
    explicit = receipt.get("passed") if isinstance(receipt, dict) else None
    if isinstance(explicit, bool):
        return ("passed" if explicit else "failed", 1.0 if explicit else 0.0,
                explicit, "工程验收 passed=" + str(explicit),
                [f"tool:{tool_name}"],
                {"tool": tool_name, "source_digest": receipt.get("source_digest")})
    return ("failed", 0.0, False,
            "工程验收 Receipt 缺少 checks/passed 证据（不得默认通过）",
            [f"tool:{tool_name}"], {"tool": tool_name})


async def _verification(
    ctx: MetricExecutionContext, spec: Any,
) -> MetricResult:
    params = dict(getattr(spec, "params", {}) or {})
    force_method = str(params.get("force_method") or "").strip().lower()
    method = force_method
    if not method and params.get("use_trial_method", False):
        method = str(ctx.metadata.get("scoring_method") or "").strip().lower()
    if not method:
        method = str(params.get("method") or "").strip().lower()

    if force_method == "project_verification" or method == "project_verification":
        status, score, passed, reason, refs, detail = _structured_project_checks(
            ctx, spec)
        if status == "not_applicable":
            return _result(spec, status="not_applicable", reason=reason,
                           evidence_refs=refs, detail=detail)
        return _result(spec, status="completed", score=score, passed=passed,
                       reason=reason, evidence_refs=refs, detail=detail)

    if method in ("", "none"):
        return _result(spec, status="not_applicable",
                       reason="用例未配置确定性 Verifier")
    if method == "llm_judge":
        return _result(spec, status="not_applicable",
                       reason="llm_judge 不属于确定性 Verifier")

    config = params.get("config")
    if not isinstance(config, dict):
        config = dict(ctx.metadata.get("scoring_config") or {})
    verification = await verify_output(VerifyContext(
        method=method,
        config=config,
        input_text=ctx.input,
        expected=ctx.expected_output,
        criteria=ctx.criteria,
        actual_output=ctx.actual_output + (ctx.workspace_text or ""),
        output_text=ctx.actual_output,
        tool_chain=list(ctx.tool_calls),
        artifacts=list(ctx.artifacts),
        workspace_text=ctx.workspace_text or "",
    ))
    status = str(verification.get("status") or "unscored")
    score = _normalize_score(verification.get("score"))
    passed = verification.get("passed")
    detail = dict(verification.get("detail") or {})
    evidence = dict(verification.get("evidence") or {})
    refs = [f"verifier:{method}"]
    for check in (detail.get("checks") or [])[:20]:
        if isinstance(check, dict) and check.get("check"):
            refs.append(f"check:{check.get('check')}")
    if status == "passed":
        return _result(spec, status="completed", score=score if score is not None
                       else 1.0, passed=True if passed is None else bool(passed),
                       reason=f"确定性验证通过（{method}）", evidence_refs=refs,
                       detail={**detail, "evidence": evidence})
    if status == "failed":
        return _result(spec, status="completed", score=score if score is not None
                       else 0.0, passed=False,
                       reason=f"确定性验证未通过（{method}）", evidence_refs=refs,
                       detail={**detail, "evidence": evidence})
    if status == "error":
        return _result(spec, status="error",
                       error=str(detail.get("error") or "Verifier 执行异常")[:500],
                       reason=f"确定性验证执行异常（{method}）", evidence_refs=refs,
                       detail=detail)
    return _result(spec, status="not_applicable",
                   reason=f"确定性验证未产生可用结论（{status}）",
                   evidence_refs=refs, detail=detail)


class PlatformVerifierEngine:
    key = "platform"

    async def evaluate(self, context: MetricExecutionContext,
                       spec: Any) -> MetricResult:
        metric = str(getattr(spec, "metric", "") or spec.key)
        if metric in ("execution_state", "execution"):
            return _execution_state(context, spec)
        if metric in ("verification", "verifier", "project_verification"):
            return await _verification(context, spec)
        return _result(spec, status="error",
                       error=f"未知平台验证指标: {metric}")

    async def evaluate_many(self, context: MetricExecutionContext,
                            specs: List[Any]) -> List[MetricResult]:
        return [await self.evaluate(context, spec) for spec in specs]
