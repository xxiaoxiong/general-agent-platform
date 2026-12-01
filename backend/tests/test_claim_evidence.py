"""Claim-Evidence 核验：来源存在不等于结论得到支持（任务书 §4.5）。"""
from __future__ import annotations

import json

from app.services.assistant.evidence import (
    extract_citation_map, extract_key_claims, verify_claims,
)
from app.services.assistant.task_contract import build_task_contract
from app.services.assistant.verification import ToolEvidence, verify_task

_URL = "https://acme.example.com/report"
_SOURCE = (
    "Acme 公司 2024 年年度报告显示，公司营收同比增长 12%，主要来自云计算业务。"
    "报告还说明毛利率保持稳定，研发投入继续增加，管理层对下一财年给出谨慎指引。"
    "公司总部位于上海，员工总数约 8000 人，客户覆盖制造、零售和金融行业。"
) * 4


def _fetch(content: str = _SOURCE, url: str = _URL) -> ToolEvidence:
    return ToolEvidence(
        "fetch_webpage", "succeeded", output=content, input_args={"url": url},
    )


def _report(claim: str, url: str = _URL) -> str:
    return f"{claim}\n\n## 来源清单\n[1] Acme 年报 {url}\n"


def test_citation_map_reads_source_table_and_list():
    text = (
        "## 来源清单\n"
        "| 编号 | 标题 | 链接 |\n|---|---|---|\n"
        "| 1 | Acme 年报 | https://acme.example.com/report |\n"
        "[2] 行业分析 https://news.example.com/market\n"
    )
    mapping = extract_citation_map(text)
    assert mapping[1] == "https://acme.example.com/report"
    assert mapping[2] == "https://news.example.com/market"


def test_source_exists_but_does_not_support_the_numeric_claim():
    report = verify_claims(
        _report("据来源[1]，Acme 2025 年营收达到 500 亿美元，排名行业第一。"),
        [_fetch()],
    )
    assert report["applicable"] is True
    assert report["critical_gaps"]
    gap = report["critical_gaps"][0]
    assert "关键数字" in gap["reason"]
    assert gap["source"] == _URL


def test_source_supports_claim_has_no_critical_gap():
    report = verify_claims(
        _report("据来源[1]，Acme 2024 年营收同比增长 12%，主要来自云计算业务。"),
        [_fetch()],
    )
    assert report["applicable"] is True
    assert not report["critical_gaps"]
    assert report["counts"]["supported"] >= 1


def test_cited_source_not_read_in_this_run_is_a_gap():
    # 本地文件有可核验正文，但被引用的 URL 本轮没有读取
    local = ToolEvidence(
        "read_file", "succeeded", output=_SOURCE, path="/workspace/uploads/notes.md",
    )
    report = verify_claims(
        _report("报告指出市场正在快速增长[1]。"),
        [local],
    )
    assert report["applicable"] is True
    assert report["critical_gaps"]
    assert "未在本次工具账本中读取" in report["critical_gaps"][0]["reason"]


def test_single_local_document_is_implicit_evidence_for_uncited_claims():
    local = ToolEvidence(
        "read_file", "succeeded", output=_SOURCE, path="/workspace/uploads/report.md",
    )
    supported = verify_claims(
        "报告显示 Acme 2024 年营收同比增长 12%，主要来自云计算业务。", [local],
    )
    assert supported["applicable"] is True
    assert not supported["critical_gaps"]

    hallucinated = verify_claims(
        "报告显示 Acme 2025 年营收达到 500 亿美元。", [local],
    )
    assert hallucinated["critical_gaps"]
    assert "关键数字" in hallucinated["critical_gaps"][0]["reason"]


def test_years_and_small_counts_do_not_become_critical_numbers():
    report = verify_claims(
        "本报告对比了 2025 年两款主流产品，基于 3 个来源给出建议。",
        [_fetch()],
    )
    # 年份与小计数不构成关键主张：没有可核验 Claim，不产生阻塞缺口
    assert report["applicable"] is False
    assert report["critical_gaps"] == []
    assert report["counts"]["claims"] == 0


def test_snippet_only_sources_are_not_semantically_verified():
    report = verify_claims(
        _report("据来源[1]，市场正在快速增长。"),
        [ToolEvidence("web_search", "succeeded", output="搜索结果：https://acme.example.com/report"),
         ToolEvidence("fetch_webpage", "failed", output="timeout", input_args={"url": _URL})],
    )
    assert report["applicable"] is False
    assert report["critical_gaps"] == []


def test_research_verification_blocks_unsupported_key_claim():
    contract = build_task_contract("研究行业趋势，并给出市场规模数据")
    assert "claim_evidence" in contract.completion_checks
    text = _report("据来源[1]，Acme 2025 年营收达到 500 亿美元，排名行业第一。")
    result = verify_task(contract, text, [_fetch()])
    failed = {item.id for item in result.failed_checks}
    assert "claim_evidence" in failed
    assert result.status != "passed"


def test_current_claim_with_stale_source_is_disclosed():
    stale_source = (
        "Acme 公司 2023 年年度报告显示，公司营收同比增长 12%，主要来自云计算业务。"
        "报告还说明毛利率保持稳定，研发投入继续增加。"
    ) * 4
    report = verify_claims(
        _report("据来源[1]，Acme 当前营收同比增长 12%。"),
        [_fetch(stale_source)],
    )
    assert report["applicable"] is True
    assert report["counts"]["stale"] >= 1
    assert any("早于当前状态描述" in gap["reason"]
               for gap in report["critical_gaps"])


def test_search_result_title_and_locator_are_recorded():
    search_output = (
        "1. Acme 2024 年年度报告\n"
        "   https://acme.example.com/report\n"
        "   营收同比增长 12%，主要来自云计算业务。\n"
    ) + _SOURCE
    report = verify_claims(
        _report("据来源[1]，Acme 2024 年营收同比增长 12%。"),
        [ToolEvidence("web_search", "succeeded", output=search_output)],
    )
    assert report["applicable"] is True
    link = next(item for item in report["links"] if item["relation"] != "unrelated")
    assert "Acme" in link["title"]
    assert link["published_at"].startswith("2024")
    assert link["excerpt"]


def test_claim_evidence_report_is_attached_to_check_result():
    contract = build_task_contract("研究行业趋势，并给出市场规模数据")
    text = _report("据来源[1]，Acme 2025 年营收达到 500 亿美元。")
    result = verify_task(contract, text, [_fetch()])
    check = next(item for item in result.checks if item.id == "claim_evidence")
    assert check.passed is False
    assert check.evidence["applicable"] is True
    assert check.evidence["links"]
    assert check.evidence["critical_gaps"]


def test_key_claim_extraction_ignores_source_list_rows():
    text = _report("据来源[1]，Acme 2024 年营收同比增长 12%。")
    claims = extract_key_claims(text)
    assert claims and claims[0].citation_ids == [1]
    assert all("来源清单" not in claim.text for claim in claims)


def test_claim_evidence_check_can_be_disabled_for_rollout(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "AGENT_CLAIM_EVIDENCE_ENABLED", False)
    contract = build_task_contract("研究行业趋势，并给出市场规模数据")
    assert "claim_evidence" not in contract.completion_checks

    # 旧计划已带该检查时，关闭开关后也不执行语义核验
    contract.completion_checks = [*contract.completion_checks, "claim_evidence"]
    result = verify_task(
        contract, _report("据来源[1]，Acme 2025 年营收达到 500 亿美元。"), [_fetch()],
    )
    assert "claim_evidence" not in {item.id for item in result.checks}


def _browser_open(text: str = _SOURCE, url: str = _URL, title: str = "Acme 年报") -> ToolEvidence:
    output = json.dumps({
        "session_id": "br-test", "tab_id": "tab_1", "snapshot_id": "snap_1",
        "url": url, "title": title, "element_count": 2, "truncated": False,
        "elements": [{"element_id": "e1", "role": "link", "name": "Skip to content"}],
        "text_excerpt": text,
    }, ensure_ascii=False)
    return ToolEvidence("browser_open", "succeeded", output=output, input_args={"url": url})


def test_browser_snapshot_json_uses_page_text_not_structural_noise():
    report = verify_claims(
        _report("据来源[1]，Acme 2024 年营收同比增长 12%，主要来自云计算业务。"),
        [_browser_open(url=_URL)],
    )
    assert report["applicable"] is True
    assert not report["critical_gaps"]
    link = next(item for item in report["links"] if item["relation"] != "unrelated")
    # 标题取自页面元数据，不再从 JSON 结构行里猜
    assert link["title"] == "Acme 年报"
    assert "session_id" not in link["excerpt"]
    # 正文中的年份不是发布时间：浏览器来源只采信搜索结果的结构化 published
    assert link["published_at"] == ""


def test_uncited_data_claim_supported_by_read_source_numbers():
    # 未写引用编号但数字确实出现在本轮读取的页面中：属于写作瑕疵，不算编造
    report = verify_claims(
        "Acme 2024 年营收同比增长 12%，员工总数约 8000 人。",
        [_browser_open(url=_URL)],
    )
    assert report["applicable"] is True
    assert not report["critical_gaps"]
    assert report["counts"]["supported"] >= 1


def test_minor_claim_gaps_are_warnings_not_blocking():
    contract = build_task_contract("研究行业趋势，并给出市场规模数据")
    text = _report(
        "据来源[1]，Acme 2024 年营收同比增长 12%，主要来自云计算业务。\n"
        "据来源[1]，公司总部位于上海，客户覆盖制造、零售和金融行业。\n"
        "另据来源[2]，Acme 2025 年营收达到 500 亿美元。\n"
    )
    text += "[2] 未读来源 https://other.example.com/news\n"
    read = ToolEvidence(
        "fetch_webpage", "succeeded", output=f"{_SOURCE}\n来源：{_URL}",
        input_args={"url": _URL},
    )
    result = verify_task(contract, text, [read])
    check = next(item for item in result.checks if item.id == "claim_evidence")
    assert check.passed is False
    assert check.severity == "warning"
    assert result.status == "passed"
