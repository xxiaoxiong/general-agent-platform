"""Verification（P4-02）：按任务类型的确定性验证器。

任务书 §9：
- 按任务类型选择验证器（不给简单问答加验证负担，不额外调用模型）；
- 验证失败必须产生结构化事件，不允许模型说"已完成"就通过；
- 结论：通过 → 最终交付；部分通过 → 补充执行；不通过 → 修复/重试/请求用户。

验证依据是执行证据（工具账本 + 最终文本），全部确定性可测试：
- answer_present       最终回答非空（模型自评不算证据）
- citations_present    研究任务：回答/工具输出含来源 URL
- web_evidence         研究任务：工具账本有成功网络检索记录（硬门槛，防凭记忆编造）
- artifact_produced    文档任务：写文件工具成功执行
- computation_evidence 数据任务：计算/统计工具被执行或回答含数值结论
- db_evidence          数据库任务：db 工具成功执行
- exec_evidence        代码任务：python_exec / 写文件成功执行
- side_effect_evidence 业务任务：副作用工具有外部 Operation ID（账本证据）
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import urlsplit

from .task_contract import TaskContract
from app.services.verification_protocol import (
    SEVERITY_BLOCKING, SEVERITY_WARNING, STATUS_FAILED, STATUS_PARTIAL,
    STATUS_PASSED, STATUS_UNVERIFIED, VERIFIER_VERSION, missing_items_from_checks,
    status_from_checks,
)

_URL_RE = re.compile(r"https?://[^\s)）\"'<>，。；]+", re.IGNORECASE)
_NUMBER_RE = re.compile(r"\d[\d,]*\.?\d*%?")
# 用户明确禁止的占位内容（只在契约包含 no_placeholders 时启用）
_PLACEHOLDER_RE = re.compile(r"\bTODO\b|\bTBD\b|待补充|占位符?", re.I)

_WRITE_TOOLS = {"write_file", "edit_file"}
_DB_TOOLS = {"db_query", "db_count", "db_aggregate"}
_EXEC_TOOLS = {"python_exec"}
# Browser 实际页面操作：打开/导航/点击/填写/下载等都属于“实际执行过操作”，
# 不能因为没写文件/没执行 shell 就判定浏览器任务没有执行证据。
_BROWSER_ACTION_TOOLS = {
    "browser_search", "browser_open", "browser_navigate", "browser_click", "browser_fill",
    "browser_press", "browser_select", "browser_scroll", "browser_wait",
    "browser_screenshot", "browser_switch_tab", "browser_close_tab",
    "browser_batch", "browser_upload", "browser_download", "browser_confirm_action",
}
# 能证明“实际执行过操作”的工具：写文件、执行命令、服务管理、浏览器页面操作。
_ACTION_TOOLS = _WRITE_TOOLS | _EXEC_TOOLS | _BROWSER_ACTION_TOOLS | {
    "execute_command", "delete_file", "start_service", "stop_service",
    "stop_all_services", "restart_service",
}
_WEB_TOOLS = {
    "web_search", "fetch_webpage", "http_get",
    # 浏览器读取的页面同样是可核验的网络来源
    "browser_search", "browser_open", "browser_navigate", "browser_snapshot",
}
_READ_TOOLS = {"read_file"}
_SIDE_EFFECT_TOOLS = {"http_post", "send_email_tool", "webhook_notify"}
# 回答中“已经完成某类实际操作”的客观声明（用于核对是否留下执行证据）。
_ACTION_CLAIM = re.compile(
    r"(?:已|已经|刚刚|方才)\s*(?:成功)?\s*"
    r"(?:清空|删除|移除|写入|保存|创建|新建|修改|更新|移动|重命名|"
    r"执行|运行|安装|卸载|启动|停止|部署|上传|下载|导入|导出|"
    r"打开|访问|点击|填写|登录|跳转)"
)
# 正文对已读本地资料的引用标注：编号引用、来源清单、明确指代源文件/附件/原文
_LOCAL_CITATION = re.compile(
    r"\[\d{1,3}\]|来源清单|参考(?:资料|文献|文件)|根据(?:附件|原文|源文件|文档|报告)"
    r"|(?:附件|源文件|原文|上传的文件)", re.I,
)
_ROW_COUNTS = {
    "raw_rows": re.compile(r"(?:原始记录|原始数据|输入记录|\b(?:raw|original) (?:rows|records)\b)(?:条数|行数|数|共计|共|为)?[ \t*`：:|=]*(\d+)(?=\s*(?:[条行|。.；]|$))", re.M | re.I),
    "valid_rows": re.compile(r"(?:有效记录|有效数据|有效条数|有效行数|\bvalid (?:rows|records)\b)(?:条数|行数|数|共计|共|为)?[ \t*`：:|=]*(\d+)(?=\s*(?:[条行|。.；]|$))", re.M | re.I),
}


def _invalid_json_constant(value: str) -> None:
    raise ValueError(value)


@dataclass
class ToolEvidence:
    """一次工具执行的验证证据（来自 Tool Execution Ledger）。"""

    tool_name: str
    status: str = "succeeded"          # succeeded / failed / unknown
    external_operation_id: Optional[str] = None
    output: str = ""
    path: str = ""                       # 已确认存在并可提交的产物相对路径
    artifact_content: Any = None         # 用于内容验收，不能当作模型自报事实
    input_args: Dict[str, Any] = field(default_factory=dict)  # 脱敏后的工具入参（URL 等）


@dataclass
class CheckResult:
    id: str
    passed: bool
    detail: str
    severity: str = SEVERITY_BLOCKING
    evidence: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        data = {
            "id": self.id, "passed": self.passed,
            "severity": self.severity, "detail": self.detail,
        }
        if self.evidence:
            data["evidence"] = self.evidence
        return data


@dataclass
class VerificationResult:
    status: str = STATUS_UNVERIFIED
    task_type: str = "other"
    checks: List[CheckResult] = field(default_factory=list)
    missing_items: List[str] = field(default_factory=list)
    repairable: bool = False
    stop_reason: str = ""
    verifier_version: str = VERIFIER_VERSION

    @property
    def failed_checks(self) -> List[CheckResult]:
        """只有阻塞性失败需要返工；warning 仅披露。"""
        return [c for c in self.checks if not c.passed and c.severity == SEVERITY_BLOCKING]

    @property
    def advisory_checks(self) -> List[CheckResult]:
        return [c for c in self.checks if not c.passed and c.severity != SEVERITY_BLOCKING]

    def to_event_data(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "task_type": self.task_type,
            "checks": [c.to_dict() for c in self.checks],
            "missing_items": list(self.missing_items),
            "repairable": self.repairable,
            "stop_reason": self.stop_reason,
            "verifier_version": self.verifier_version,
        }

    def feedback_text(self) -> str:
        """补充执行的反馈提示（交给模型修复）。"""
        lines = ["以下完成条件尚未满足，请补充完成："]
        for c in self.failed_checks:
            lines.append(f"- [{c.id}] {c.detail}")
        return "\n".join(lines)


def _has_success(evidence: Sequence[ToolEvidence], names: set) -> bool:
    return any(e.tool_name in names and e.status == "succeeded" for e in evidence)


def _check_answer_present(final_text: str, _evidence: Sequence[ToolEvidence] = ()) -> CheckResult:
    text = (final_text or "").strip()
    if not text:
        return CheckResult("answer_present", False, "最终回答为空，任务未产出结论")
    return CheckResult("answer_present", True, "")


def _check_no_placeholders(final_text: str,
                           _evidence: Sequence[ToolEvidence] = ()) -> CheckResult:
    match = _PLACEHOLDER_RE.search(final_text or "")
    if match:
        return CheckResult(
            "no_placeholders", False,
            f"正文包含用户明确禁止的占位内容：{match.group(0)}",
        )
    return CheckResult("no_placeholders", True, "")


def _urls(text: str) -> set[tuple]:
    urls = set()
    for match in _URL_RE.findall(text):
        try:
            url = urlsplit(match.rstrip(".,;]}`"))
            if url.hostname:
                urls.add((url.hostname.casefold(), url.path.rstrip("/"), url.query))
        except ValueError:
            continue
    return urls


def _check_citations_present(final_text: str, evidence: Sequence[ToolEvidence], contract: TaskContract) -> CheckResult:
    text = final_text or ""
    observed = _urls("\n".join(contract.supplied_urls))
    read_local = False
    for entry in evidence:
        if entry.status != "succeeded":
            continue
        if entry.tool_name in _WEB_TOOLS:
            observed.update(_urls(entry.output))
        elif entry.tool_name in _READ_TOOLS:
            read_local = True
    cited = _urls(text)
    verified = len(cited & observed)
    # 用户提供的本地资料：成功读过且正文有引用标注（编号/来源清单/源文件指代）即算一个来源
    file_cited = read_local and bool(_LOCAL_CITATION.search(text))
    required = max(1, contract.source_count)
    if verified + (1 if file_cited else 0) >= required:
        # 客观数据：附带未经工具账本/用户输入核对的引用数量，供复核
        unverified = len(cited - observed)
        detail = f"已核对来源 {verified} 个"
        if file_cited:
            detail += "；已引用本次读取的本地资料"
        if unverified:
            detail += f"；另有 {unverified} 个引用链接未在工具账本中出现"
        return CheckResult("citations_present", True, detail)
    return CheckResult("citations_present", False, f"需要引用 {required} 个已读取或由用户提供的来源，当前验收 {verified} 个")


def _check_artifact_produced(evidence: Sequence[ToolEvidence], contract: TaskContract) -> CheckResult:
    valid = {item.path for item in evidence if item.tool_name in _WRITE_TOOLS and item.status == "succeeded" and item.path}
    names = {PurePosixPath(path).name for path in valid}
    suffixes = {PurePosixPath(path).suffix.removeprefix(".").casefold() for path in valid}
    missing = [path for path in contract.artifact_paths if path not in (valid if "/" in path else names)]
    missing.extend(f".{suffix} 文件" for suffix in contract.artifact_formats if suffix not in suffixes)
    if missing:
        return CheckResult("artifact_produced", False, "缺少可下载的交付文件 " + "、".join(missing[:12]))
    if not valid:
        return CheckResult("artifact_produced", False, "当前任务尚未在会话工作区保存可读取的交付文件")
    return CheckResult("artifact_produced", True, f"已核对 {len(valid)} 份交付文件")


def _check_table_facts(final_text: str, evidence: Sequence[ToolEvidence], contract: TaskContract) -> CheckResult:
    facts = contract.table_facts
    problems = []
    raw_count, valid_count = facts.raw_rows, facts.valid_rows
    text_parts = [("最终正文", final_text), *((row.path, row.artifact_content) for row in evidence
                  if row.path and isinstance(row.artifact_content, str))]
    matched_valid_count = False
    for label, text in text_parts:
        for field, expected in (("raw_rows", raw_count), ("valid_rows", valid_count)):
            found = {int(value) for value in _ROW_COUNTS[field].findall(text)}
            if field == "valid_rows" and expected in found:
                matched_valid_count = True
            if found - {expected}:
                metric = "原始" if field == "raw_rows" else "有效"
                problems.append(f"{label} 的{metric}记录数应为 {expected} 条")
    if contract.expected_json:
        verified_json = []
        targets = {path for path in contract.artifact_paths if path.casefold().endswith(".json")}
        for row in evidence:
            if not row.path or not row.path.casefold().endswith(".json"):
                continue
            if targets and row.path not in targets and PurePosixPath(row.path).name not in targets:
                continue
            verified_json.append((row.path, row.artifact_content))
        if "json_answer" in contract.completion_checks:
            try:
                verified_json.append(("最终 JSON", json.loads(final_text, parse_constant=_invalid_json_constant)))
            except (ValueError, RecursionError):
                pass
        if not verified_json:
            problems.append("缺少可核对条数和排除记录的 JSON 交付")
        for label, data in verified_json:
            for field, expected in contract.expected_json.items():
                actual = data.get(field) if isinstance(data, dict) else None
                equal = type(actual) is type(expected) and actual == expected
                if isinstance(expected, list) and isinstance(actual, list) and all(isinstance(item, str) for item in actual):
                    equal = sorted(actual) == sorted(expected)
                if not equal:
                    problems.append(f"{label} 的 {field} 应为 {json.dumps(expected, ensure_ascii=False)}")
    elif not matched_valid_count:
        problems.append(f"请在交付中写明从原始表格独立复算的有效记录数 {valid_count} 条")
    return CheckResult("table_facts", not problems, "。".join(problems[:6]) if problems else f"已按原始表格复算 {raw_count} 条记录和 {valid_count} 条有效记录")


def _check_computation_evidence(final_text: str, evidence: Sequence[ToolEvidence]) -> CheckResult:
    calc_used = any(e.tool_name in {"calculator", "db_aggregate"} and e.status == "succeeded"
                    for e in evidence)
    if calc_used:
        return CheckResult("computation_evidence", True, "")
    if _NUMBER_RE.search(final_text or ""):
        # 回答含数值结论但无计算证据：部分可信（不阻塞交付，标记供复核）
        return CheckResult("computation_evidence", True, "数值结论未经计算工具复核")
    return CheckResult("computation_evidence", False, "数据分析任务缺少计算/统计证据")


def _check_db_evidence(_final_text: str, evidence: Sequence[ToolEvidence]) -> CheckResult:
    if _has_success(evidence, _DB_TOOLS):
        return CheckResult("db_evidence", True, "")
    return CheckResult("db_evidence", False, "数据库任务未成功执行任何数据库查询")


def _check_web_evidence(_final_text: str, evidence: Sequence[ToolEvidence], contract: TaskContract) -> CheckResult:
    """研究任务必须有真实检索证据（工具账本），杜绝凭模型记忆编造调研结论。

    用户已提供来源资料（supplied_urls）时豁免：其来源义务由 citations_present
    按"已读取或由用户提供"口径核对。
    """
    succeeded = [e for e in evidence if e.tool_name in _WEB_TOOLS and e.status == "succeeded"]
    if succeeded:
        return CheckResult("web_evidence", True, f"已执行 {len(succeeded)} 次网络检索/抓取")
    if contract.supplied_urls:
        return CheckResult("web_evidence", True, "来源由用户提供，未另行执行网络检索")
    # 项目内本地资料（例如上一轮采集保存的笔记）是合法来源：整理本地资料
    # 不应被强制重新联网检索；其事实仍由 citations_present / claim_evidence 核验。
    local_sources = [
        entry for entry in evidence
        if entry.tool_name in _READ_TOOLS and entry.status == "succeeded"
        and len(str(entry.output or "").strip()) >= 120
    ]
    if local_sources:
        return CheckResult(
            "web_evidence", True,
            f"来源由本轮读取的 {len(local_sources)} 份本地资料提供，未另行执行网络检索",
        )
    attempted = [e for e in evidence if e.tool_name in _WEB_TOOLS]
    if attempted:
        return CheckResult("web_evidence", False, "网络检索/抓取均未成功，调研结论缺少可核验来源，请重试检索或如实说明无法联网核实")
    return CheckResult("web_evidence", False, "调研任务未执行任何网络检索，不能仅凭模型记忆输出调研结论，请先用 web_search 检索再作答")


def _check_exec_evidence(_final_text: str, evidence: Sequence[ToolEvidence]) -> CheckResult:
    if _has_success(evidence, _EXEC_TOOLS | _WRITE_TOOLS):
        return CheckResult("exec_evidence", True, "")
    return CheckResult("exec_evidence", False, "代码任务未执行代码或写入文件")


def _check_action_evidence(_final_text: str, evidence: Sequence[ToolEvidence]) -> CheckResult:
    if _has_success(evidence, _ACTION_TOOLS):
        return CheckResult("action_evidence", True, "")
    return CheckResult(
        "action_evidence", False,
        "本轮要求实际执行操作，但没有成功的命令执行、文件写入或浏览器页面操作记录；"
        "请先执行，再依据工具实际返回结果交付",
    )


def action_claim_present(final_text: str) -> bool:
    """回答是否声称已经完成实际写操作（用于决定是否需要核对执行证据）。"""
    return bool(_ACTION_CLAIM.search(final_text or ""))


def action_claim_checks(final_text: str, evidence: Sequence[ToolEvidence]) -> List[CheckResult]:
    """声称已完成实际操作时，必须能在工具账本/事件中找到成功执行记录。"""
    if not action_claim_present(final_text) or _has_success(evidence, _ACTION_TOOLS):
        return []
    return [CheckResult(
        "action_evidence", False,
        "回答声称已完成实际操作，但没有成功的命令执行、文件写入或浏览器页面操作记录；"
        "请先实际执行并以工具返回结果为依据交付，不要复述历史回答或仅声明完成",
    )]


def _check_side_effect_evidence(_final_text: str, evidence: Sequence[ToolEvidence]) -> CheckResult:
    side_effects = [e for e in evidence if e.tool_name in _SIDE_EFFECT_TOOLS]
    succeeded = [e for e in side_effects if e.status == "succeeded"]
    if succeeded:
        with_op = [e for e in succeeded if e.external_operation_id]
        if with_op:
            return CheckResult("side_effect_evidence", True, "")
        return CheckResult("side_effect_evidence", True, "副作用已执行但无外部 Operation ID（账本留痕供核对）")
    if any(e.status == "unknown" for e in side_effects):
        return CheckResult("side_effect_evidence", False, "外部操作结果未知，需人工核对后再确认完成")
    return CheckResult("side_effect_evidence", False, "业务任务未执行任何外部副作用操作")


def _check_claim_evidence(final_text: str, evidence: Sequence[ToolEvidence], _contract: TaskContract) -> CheckResult:
    """关键结论是否被实际读取的来源正文支持（确定性，零模型调用）。"""
    from .evidence import verify_claims

    report = verify_claims(final_text, evidence)
    if not report["applicable"]:
        # 只有搜索摘要/没有可核验正文：识别为证据不足并披露，但不把普通检索
        # 任务全部判失败（引用存在性由 citations_present 负责）。
        return CheckResult(
            "claim_evidence", False,
            "工具账本未提供可核验的完整来源正文，无法确认结论是否被来源支持",
            severity="warning",
            evidence=_claim_evidence_payload(report),
        )
    gaps = report.get("critical_gaps") or []
    counts = report.get("counts") or {}
    if gaps:
        first = gaps[0]
        detail = (
            f"关键结论未被来源支持：{first['claim_id']} {first['reason']}"
            f"（{first['text'][:120]}）"
        )
        claims = max(1, int(counts.get("claims") or 0))
        blocking_gaps = int(counts.get("unsupported") or 0) + int(counts.get("unverified") or 0)
        # 只有大面积（≥50%）主张缺证据才阻塞返工；少量编号/覆盖缺口作为
        # 警告披露即可。否则跨语言摘要的确定性词覆盖会反复误判，返工轮次
        # 吃光任务预算，用户最终看到的是“超时未完成”。
        severity = (
            SEVERITY_BLOCKING if blocking_gaps * 2 >= claims else SEVERITY_WARNING
        )
        return CheckResult(
            "claim_evidence", False, detail,
            severity=severity,
            evidence=_claim_evidence_payload(report),
        )
    return CheckResult(
        "claim_evidence", True,
        f"已核验 {counts.get('claims', 0)} 条关键主张："
        f"支持 {counts.get('supported', 0)}，部分支持 {counts.get('partial', 0)}，"
        f"无法核验 {counts.get('unverified', 0)}",
        evidence=_claim_evidence_payload(report),
    )


def _claim_evidence_payload(report: Dict[str, Any]) -> Dict[str, Any]:
    """可回放的证据报告（有界）：Claim / 来源 / 关系 / 片段定位。"""
    links = []
    for item in (report.get("links") or [])[:16]:
        if not isinstance(item, dict):
            continue
        links.append({
            key: str(item.get(key) or "")[:300]
            for key in ("claim_id", "ref", "relation", "reason", "title",
                        "published_at", "excerpt")
            if item.get(key)
        })
    return {
        "applicable": bool(report.get("applicable")),
        "counts": dict(report.get("counts") or {}),
        "links": links,
        "critical_gaps": [
            {key: str(item.get(key) or "")[:300]
             for key in ("claim_id", "text", "reason", "source") if item.get(key)}
            for item in (report.get("critical_gaps") or [])[:8]
            if isinstance(item, dict)
        ],
    }


_CHECKS = {
    "answer_present": _check_answer_present,
    "no_placeholders": _check_no_placeholders,
    "computation_evidence": _check_computation_evidence,
    "db_evidence": _check_db_evidence,
    "exec_evidence": _check_exec_evidence,
    "action_evidence": _check_action_evidence,
    "side_effect_evidence": _check_side_effect_evidence,
}


def verify_task(
    contract: TaskContract,
    final_text: str,
    evidence: Sequence[ToolEvidence],
    *,
    execution_checks: Sequence[CheckResult] = (),
) -> VerificationResult:
    """执行验证（确定性，零模型调用）。

    状态口径（统一协议见 ``verification_protocol``）：
    - passed：全部阻塞性检查通过（warning 不阻塞）；
    - partial：有回答但存在未通过的阻塞项，且未达到关键失败阈值；
    - failed：回答缺失、研究检索硬门槛失败或阻塞项一半及以上失败；
    - unverified：由验证器异常/不可用路径显式产生，本函数不会默认返回。
    """
    checks: List[CheckResult] = []
    for cid in contract.completion_checks:
        if cid == "citations_present":
            checks.append(_check_citations_present(final_text, evidence, contract))
        elif cid == "claim_evidence":
            from app.core.config import settings

            if settings.AGENT_CLAIM_EVIDENCE_ENABLED:
                checks.append(_check_claim_evidence(final_text, evidence, contract))
        elif cid == "web_evidence":
            checks.append(_check_web_evidence(final_text, evidence, contract))
        elif cid == "artifact_produced":
            checks.append(_check_artifact_produced(evidence, contract))
        elif cid == "table_facts" and contract.table_facts:
            checks.append(_check_table_facts(final_text, evidence, contract))
        elif cid == "minimum_chars":
            count = sum(not char.isspace() for char in final_text)
            checks.append(CheckResult(cid, count >= contract.minimum_chars, f"正文共 {count} 个非空白字符，要求至少 {contract.minimum_chars} 个"))
        elif cid == "json_answer":
            try:
                json.loads(final_text, parse_constant=_invalid_json_constant)
                valid = True
            except (ValueError, RecursionError):
                valid = False
            checks.append(CheckResult(cid, valid, "" if valid else "回复需要是可直接解析的 JSON"))
        elif fn := _CHECKS.get(cid):
            checks.append(fn(final_text, evidence))

    checks.extend(execution_checks)

    answer = next((c for c in checks if c.id == "answer_present"), None)
    web = next((c for c in checks if c.id == "web_evidence"), None)

    if answer is not None and not answer.passed:
        status = STATUS_FAILED
    elif web is not None and not web.passed:
        # 硬门槛：研究任务没有真实检索证据不得交付（防止凭记忆编造调研结论）
        status = STATUS_FAILED
    else:
        # 只按阻塞性检查聚合；warning 失败仅披露，不把已完成任务降级。
        # web_evidence 通过时不计入分母，避免稀释其余检查缺口的严重度。
        status = status_from_checks(
            checks, answer_present=True, exclude_passed_ids=("web_evidence",),
        )

    return VerificationResult(
        status=status, task_type=contract.task_type, checks=checks,
        missing_items=missing_items_from_checks(checks),
        repairable=status in (STATUS_FAILED, STATUS_PARTIAL),
        stop_reason="",
    )


def unavailable_verification(reason: str, *, task_type: str = "other") -> VerificationResult:
    """验证器异常/超时/预算耗尽：返回 unverified，绝不默认通过。"""
    check = CheckResult("verifier_unavailable", False, reason[:600])
    return VerificationResult(
        status=STATUS_UNVERIFIED, task_type=task_type, checks=[check],
        missing_items=[reason[:600]], repairable=True,
        stop_reason="verification_unavailable",
    )
