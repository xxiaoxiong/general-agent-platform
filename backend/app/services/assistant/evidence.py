"""Claim-Evidence 事实证据核验（任务书 §4）。

目标不是检查“有没有引用”，而是判断最终报告中的关键结论是否被实际读取的
来源正文支持。全部判断确定性完成（零额外模型调用）：

- 来源必须来自本轮工具账本（``fetch_webpage`` / ``http_get`` / ``web_search`` /
  ``read_file``），模型自行生成的 URL、摘要或编号不算证据；
- 引用编号必须能映射到来源清单里的真实地址，且该地址本轮确实读取过；
- 关键数字必须能在来源正文中定位，否则视为无来源支持；
- 其余主张按二元词/英文词覆盖率判断 supports / partially_supports /
  unrelated，并保留可定位的缺口说明。

无法获得来源正文（例如只有搜索摘要）时报告 ``applicable=False``，由调用方
保留原有引用存在性检查，不伪造语义核验结论。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Iterable, List, Sequence
from urllib.parse import urlsplit

from .verification import ToolEvidence

_WEB_TOOLS = {
    "web_search", "fetch_webpage", "http_get",
    # 浏览器读取的页面同样作为可核验来源正文
    "browser_search", "browser_open", "browser_navigate", "browser_snapshot",
}
_FETCH_TOOLS = {
    "fetch_webpage", "http_get",
    "browser_open", "browser_navigate", "browser_search",
}
_READ_TOOLS = {"read_file"}

_URL_RE = re.compile(r"https?://[^\s)）\"'<>，。；|`（【《]+", re.I)
_FILE_REF_RE = re.compile(r"(?:/workspace/|file:)[^\s)）\"'<>，。；|`（【《]+", re.I)
_CITATION_RE = re.compile(r"\[(\d{1,3})\]")
# 来源清单行：[1] 标题 https://... / 1. 标题 /workspace/report.docx / 表格行 | 1 | 标题 | 链接 |
_SOURCE_TABLE_ROW = re.compile(
    r"^\s*\|\s*(\d{1,3})\s*\|[^|\n]*\|[^|\n]*?"
    r"(https?://[^\s|]+|/workspace/[^\s|]+)",
    re.M | re.I,
)
_SOURCE_LIST_LINE = re.compile(
    r"^\s*(?:\[(\d{1,3})\]|(\d{1,3})\s*[.、|)）])\s*[^\n]*?"
    r"(https?://[^\s)）\"'<>，。；|]+|/workspace/[^\s)）\"'<>，。；|]+)",
    re.M | re.I,
)
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s")
_TABLE_SEPARATOR = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")
_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_FENCE_BLOCK = re.compile(r"```.*?```", re.S)
_SENTENCE_SPLIT = re.compile(r"(?<=[。！？!?；;])|\n+")
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?\s*(?:%|％|亿|万|百万|千|年|月|美元|元|人|家|个|倍|GB|MB|ms|秒|分钟|小时)?")
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_CAUSAL = re.compile(
    r"第一|最高|最低|最大|最小|领先|超过|低于|高于|增长|下降|提升|减少|"
    r"导致|因此|所以|首次|唯一|宣布|发布|支持|不支持|兼容|优于|劣于|"
    r"\b(?:first|largest|smallest|leading|growth|decline|increase|decrease|"
    r"because|causes?|only|announced|released)\b",
    re.I,
)
# 纯流程/交付说明（打开、读取、快照、路径、下载等）不是需要来源支持的
# 事实主张；否则“本轮已打开 URL 并读取页面”会被误判为无来源支持的结论。
_PROCESS_CLAIM = re.compile(
    r"打开|读取|访问|采集|快照|工具账本|重新打开|核对|复核|路径|下载|"
    r"写入|创建|更新|编辑|修改|修订|替换|更正|追加|删除|重命名|保存|"
    r"执行了|输出了|验证|浏览器|页面已|文件已|已保存|读到|直接读|"
    r"opened|read|fetched|snapshot|edited|modified|updated|replaced|appended",
    re.I,
)
# 本地交付物的大小/字节数/校验和属于交付说明，不是需要外部来源支持的事实主张；
# “wc -c 输出 1107 字节”这类命令回执不应触发「关键数字无来源」阻塞。
_DELIVERY_CLAIM = re.compile(
    r"文件大小|字节数|字节|字符数|字数|行数|sha256|校验和|checksum|"
    r"生成文件|已生成|产出文件|交付物|文件存在|已存在|"
    r"file size|bytes?\b|wc -c",
    re.I,
)
# 对“补齐引用编号/来源清单/验收缺口”的元陈述不是事实结论，不需要来源正文支持。
_META_DELIVERY = re.compile(
    r"补齐.{0,8}(?:引用|编号|来源)|来源清单|编号引用|满足.{0,10}缺口|"
    r"验收(?:表格|缺口|对照|记录|器|结果|认为)|缺口(?:指的是|是|在于|[:：])|"
    r"被当成(?:了)?关键(?:结论|主张)|未被来源(?:正文)?支持|检查项|阻塞项|"
    r"前序步骤|重新(?:用|打开|读取|核验)|修复核验|逐句一致|来源支持|"
    r"未在本次工具账本|此前仅靠|转述|确认.{0,8}(?:支持|一致)|核验两个来源|"
    r"added (?:the )?(?:citations?|references?)|source list",
    re.I,
)
_DATE_RE = re.compile(
    r"(20\d{2})(?:\s*[-/年.]\s*(\d{1,2})(?:\s*[-/月.]\s*(\d{1,2}))?)?"
)
_CN_TEXT = re.compile(r"[\u4e00-\u9fff]")
_CURRENT_CLAIM = re.compile(
    r"当前|目前|现在|如今|最新|今年|本年度|current|currently|latest|now\b", re.I,
)
_STOP_TOKENS = {
    "我们", "他们", "以及", "并且", "但是", "然而", "因此", "所以", "这个",
    "那个", "这些", "那些", "进行", "相关", "可以", "已经", "正在", "通过",
    "根据", "报告", "结论", "内容", "同时", "其中", "对于", "关于", "需要",
    "the", "and", "with", "that", "this", "from", "for", "are", "was",
}


@dataclass
class SourceRead:
    """本轮真实读取到的来源（仅来自工具账本）。"""

    ref: str
    tool: str
    text: str
    fetched: bool = False
    title: str = ""
    published_at: str = ""

    @property
    def key(self) -> str:
        return _ref_key(self.ref)


@dataclass
class Claim:
    claim_id: str
    text: str
    kind: str = "fact"
    citation_ids: List[int] = field(default_factory=list)
    refs: List[str] = field(default_factory=list)


@dataclass
class EvidenceLink:
    claim_id: str
    ref: str
    relation: str
    verified: bool
    reason: str = ""
    title: str = ""
    published_at: str = ""
    excerpt: str = ""


def _ref_key(value: str) -> str:
    text = str(value or "").strip().rstrip(".,;]}`）)。，；")
    if not text:
        return ""
    if text.lower().startswith(("http://", "https://")):
        try:
            parts = urlsplit(text)
            host = (parts.hostname or "").casefold()
            path = (parts.path or "").rstrip("/")
            return f"{host}{path}"
        except ValueError:
            return text.casefold()
    if text.lower().startswith("file:"):
        text = text[5:]
    return text.replace("\\", "/").rstrip("/")


def _urls(text: str) -> List[str]:
    return list(dict.fromkeys(_URL_RE.findall(str(text or ""))))


def _source_refs(text: str) -> List[str]:
    refs = [*_URL_RE.findall(text or ""), *_FILE_REF_RE.findall(text or "")]
    cleaned = [item.rstrip(".,;]}`）)。，；") for item in refs if item.strip()]
    return list(dict.fromkeys(cleaned))


def _context_window(text: str, ref: str, *, size: int = 300) -> str:
    index = str(text or "").find(str(ref or ""))
    if index < 0:
        return ""
    return str(text)[max(0, index - size): index + len(ref) + size]


def _title_for_ref(text: str, ref: str) -> str:
    """从搜索/抓取文本中提取来源标题（可获取时；不采信模型自编标题）。"""
    window = _context_window(text, ref, size=160)
    if not window:
        return ""
    lines = [line.strip(" \t-*#|") for line in window.splitlines() if line.strip()]
    for index, line in enumerate(lines):
        if ref in line:
            before = line.replace(ref, "").strip(" \t-*#|:：[]()（）")
            if len(before) >= 4 and not before.lower().startswith("http"):
                return before[:200]
            if index > 0 and len(lines[index - 1]) >= 4:
                return lines[index - 1][:200]
    return ""


def _published_at_for_ref(text: str, ref: str) -> str:
    window = _context_window(text, ref, size=240)
    match = _DATE_RE.search(window or str(text or ""))
    if not match:
        return ""
    year, month, day = match.group(1), match.group(2) or "1", match.group(3) or "1"
    return f"{year}-{int(month):02d}-{int(day):02d}"


def _excerpt_for_claim(claim_text: str, source_text: str, *, size: int = 220) -> str:
    """定位来源正文中与主张最相关的片段，供人工复核。"""
    source = str(source_text or "")
    lowered = source.casefold()
    tokens = _tokens(claim_text)
    for token in tokens:
        index = lowered.find(token)
        if index >= 0:
            start = max(0, index - size // 3)
            return source[start:start + size].strip()
    return source[:size].strip()


def _browser_json(output: str) -> Dict[str, Any] | None:
    """浏览器工具的 JSON 输出；普通网页正文（非 JSON）返回空。"""
    text = str(output or "").strip()
    if not text.startswith("{"):
        return None
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _browser_text(data: Dict[str, Any]) -> str:
    """浏览器 JSON → 可读页面正文。

    Snapshot 里的 session_id / elements / 结构字段不是来源正文；直接拿整段 JSON
    做 Claim 核验会把结构噪声当内容，中文主张对英文页面也会出现假失败。
    这里只保留标题、页面可见文本和搜索结果标题/摘要/链接。
    """
    parts: List[str] = []
    title = str(data.get("title") or "").strip()
    if title:
        parts.append(title)
    body = str(data.get("text_excerpt") or "").strip()
    if body:
        parts.append(body)
    results = data.get("search_results")
    if isinstance(results, list):
        for item in results:
            if not isinstance(item, dict):
                continue
            line = " ".join(
                str(item.get(key) or "").strip()
                for key in ("title", "snippet", "summary", "url")
                if str(item.get(key) or "").strip()
            )
            if line:
                parts.append(line)
    return "\n".join(parts)



def extract_source_reads(evidence: Sequence[ToolEvidence]) -> List[SourceRead]:
    """工具账本 → 可核验来源正文（只接受成功执行且实际产出内容的记录）。"""
    sources: List[SourceRead] = []
    seen: Dict[tuple[str, str], int] = {}
    for entry in evidence:
        if entry.status != "succeeded":
            continue
        output = str(entry.output or "")
        if entry.tool_name in _WEB_TOOLS:
            args = entry.input_args if isinstance(entry.input_args, dict) else {}
            arg_url = ""
            for key in ("url", "href", "target", "uri", "link"):
                value = args.get(key)
                if isinstance(value, str) and value.strip():
                    arg_url = value.strip()
                    break
            data = (
                _browser_json(output)
                if entry.tool_name.startswith("browser_")
                else None
            )
            readable = _browser_text(data) if data is not None else output
            refs: List[str] = []
            if data is not None:
                page_url = str(data.get("url") or "").strip()
                if page_url:
                    refs.append(page_url)
                for item in data.get("search_results") or []:
                    if isinstance(item, dict) and str(item.get("url") or "").strip():
                        refs.append(str(item["url"]).strip())
            if entry.tool_name in _FETCH_TOOLS and arg_url:
                refs.insert(0, arg_url)
            elif arg_url and arg_url not in output:
                refs.insert(0, arg_url)
            refs.extend(_urls(readable))
            refs = list(dict.fromkeys(refs))
            if not refs:
                refs = [arg_url or f"tool:{entry.tool_name}"]
            fetched = entry.tool_name in _FETCH_TOOLS
            for ref in refs:
                title = str((data or {}).get("title") or "").strip()
                published = ""
                if data is not None:
                    # 浏览器页面正文里任意出现的日期不能当作发布时间；只采信
                    # 搜索结果的结构化 published 字段，避免把正文随机年份当来源日期。
                    for item in data.get("search_results") or []:
                        if not isinstance(item, dict):
                            continue
                        if _ref_key(str(item.get("url") or "")) == _ref_key(ref):
                            published = str(item.get("published") or "")[:32]
                            break
                read = SourceRead(
                    ref=ref, tool=entry.tool_name, text=readable, fetched=fetched,
                    title=title or _title_for_ref(readable, ref),
                    published_at=(
                        published if data is not None
                        else _published_at_for_ref(readable, ref)
                    ),
                )
                marker = (read.key, entry.tool_name)
                if marker in seen:
                    index = seen[marker]
                    if len(read.text) > len(sources[index].text):
                        sources[index] = read
                    continue
                seen[marker] = len(sources)
                sources.append(read)
        elif entry.tool_name in _READ_TOOLS:
            args = entry.input_args if isinstance(entry.input_args, dict) else {}
            path = entry.path or str(
                args.get("file_path") or args.get("path") or args.get("filename") or ""
            )
            if not path:
                refs = _source_refs(output)
                path = refs[0] if refs else "read_file"
            ref = path if str(path).startswith(("file:", "/workspace/")) else f"file:{path}"
            read = SourceRead(
                ref=ref, tool=entry.tool_name, text=output, fetched=True,
                title=str(path).replace("\\", "/").rsplit("/", 1)[-1][:200],
            )
            marker = (read.key, entry.tool_name)
            if marker not in seen:
                seen[marker] = len(sources)
                sources.append(read)
    return sources


def extract_citation_map(text: str) -> Dict[int, str]:
    """从来源清单/表格中解析 [N] → 真实地址；不采信正文里孤立的自编编号。"""
    mapping: Dict[int, str] = {}
    for match in _SOURCE_TABLE_ROW.finditer(text or ""):
        mapping.setdefault(int(match.group(1)), match.group(2).strip())
    for match in _SOURCE_LIST_LINE.finditer(text or ""):
        index = int(match.group(1) or match.group(2))
        mapping.setdefault(index, match.group(3).strip())
    # 没有来源清单时，按正文出现顺序给真实 URL 编号（仍要求工具账本读取过）
    next_index = max(mapping, default=0) + 1
    for url in _urls(text or ""):
        if all(_ref_key(url) != _ref_key(value) for value in mapping.values()):
            mapping[next_index] = url
            next_index += 1
    return mapping


def _clean_claim_text(text: str) -> str:
    text = _CITATION_RE.sub(" ", text)
    text = _URL_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def _claim_numbers(text: str) -> List[str]:
    cleaned = _clean_claim_text(text)
    values: List[str] = []
    for match in _NUMBER.finditer(cleaned):
        token = match.group(0).replace(",", "").replace(" ", "").strip(".")
        if not token:
            continue
        digits = re.sub(r"[^\d.]", "", token)
        if not digits:
            continue
        # 纯 1~2 位数字仅在带单位/百分号/年份时算关键数字，避免列表序号噪声
        if len(digits) <= 2 and len(token) == len(digits):
            continue
        # 年份是时间限定，不是需要来源定位的量化指标
        if re.fullmatch(r"(?:19|20)\d{2}(?:年)?", token):
            continue
        # “3 个来源 / 2 家厂商”这类小计数不是关键数据
        if re.fullmatch(r"\d{1,3}(?:个|家|人)", token):
            continue
        values.append(token)
    return list(dict.fromkeys(values))


def extract_key_claims(text: str, limit: int = 15) -> List[Claim]:
    """识别影响决策的关键主张：带引用、关键数字、排名/因果/能力判断。"""
    claims: List[Claim] = []
    citation_map = extract_citation_map(text)
    # 围栏代码块通常是命令/输出（如 wc -c 的 “87 9584 report.md”），
    # 不是需要来源正文支持的结论，不进入 Claim 抽取。
    prose = _FENCE_BLOCK.sub("\n", str(text or ""))
    for block in re.split(r"\n+", prose):
        if _HEADING.match(block) or _TABLE_SEPARATOR.match(block) or _TABLE_ROW.match(block):
            continue
        if _SOURCE_TABLE_ROW.match(block) or _SOURCE_LIST_LINE.match(block):
            continue
        for sentence in _SENTENCE_SPLIT.split(block):
            value = str(sentence or "").strip()
            if len(value) < 8 or _SOURCE_LIST_LINE.match(value):
                continue
            citations = [int(item) for item in _CITATION_RE.findall(value)]
            refs = _source_refs(value)
            numbers = _claim_numbers(value)
            key = bool(citations or refs or numbers or _CAUSAL.search(value))
            if not key:
                continue
            # 只有 URL/文件路径、没有数字与判断的流程说明（“已打开 X 并读取页面”）
            # 不属于需要正文支持的事实主张，避免跨语言页面出现 0 token 假失败。
            if (
                refs and not citations and not numbers
                and not _CAUSAL.search(value) and _PROCESS_CLAIM.search(value)
            ):
                continue
            # 本地交付说明（文件大小/字节数/wc -c 回执）不是外部事实主张；
            # 只对无引用或仅本地文件引用的句子生效，外部 URL 上的数字仍照常核验。
            local_only = not refs or all(
                str(ref).startswith(("/workspace/", "file:")) for ref in refs
            )
            if not citations and local_only and _DELIVERY_CLAIM.search(value):
                continue
            # “已补齐引用编号/来源清单/验收缺口/前序步骤”等流程元陈述，
            # 即使带有“支持/确认”等判断词也不按事实结论核验。
            if not numbers and _META_DELIVERY.search(value):
                continue
            resolved = [
                citation_map[index] for index in citations
                if index in citation_map
            ]
            claims.append(Claim(
                claim_id=f"C{len(claims) + 1}",
                text=value[:300],
                kind="data" if numbers else "fact",
                citation_ids=list(dict.fromkeys(citations)),
                refs=list(dict.fromkeys([*refs, *resolved])),
            ))
            if len(claims) >= limit:
                return claims
    return claims


def _tokens(text: str) -> List[str]:
    cleaned = _clean_claim_text(text).casefold()
    tokens: List[str] = []
    for part in re.findall(r"[0-9a-zA-Z\u4e00-\u9fff]+", cleaned):
        if re.search(r"[\u4e00-\u9fff]", part):
            if len(part) <= 2:
                tokens.append(part)
            else:
                tokens.extend(part[index:index + 2] for index in range(len(part) - 1))
        elif len(part) >= 3:
            tokens.append(part)
    return [token for token in dict.fromkeys(tokens) if token not in _STOP_TOKENS][:80]


def _cjk_ratio(text: str) -> float:
    value = str(text or "")
    cjk = len(_CN_TEXT.findall(value))
    latin = len(re.findall(r"[A-Za-z]", value))
    return cjk / max(1, cjk + latin)


def _cross_language(claim_text: str, source_text: str) -> bool:
    """主张与来源是否跨语言（典型：中文结论引英文页面）。

    确定性 token 覆盖在跨语言时天然偏低，用同一阈值会把真实引用误判为无关；
    对跨语言场景改用较低的部分支持阈值（仍需数字与部分 token 命中）。
    以主导文字比例判断，避免英文页面里的少量中文导航链接把来源误判为中文。
    """
    claim_cn = _cjk_ratio(claim_text) >= 0.2
    source_cn = _cjk_ratio(source_text) >= 0.2
    return claim_cn != source_cn


def _support_relation(claim_text: str, source_text: str) -> tuple[str, str]:
    """判断来源正文是否支持主张（确定性词覆盖 + 关键数字定位）。"""
    source = str(source_text or "")
    lowered = source.casefold()
    compact = re.sub(r"\s+", "", source)
    for number in _claim_numbers(claim_text):
        normalized = re.sub(r"\s+", "", number)
        if normalized not in compact and number.casefold() not in lowered:
            return "unrelated", f"关键数字 {number} 未在来源正文中出现"
    tokens = _tokens(claim_text)
    if not tokens:
        return "partially_supports", "主张过短，无法判断支持关系"
    matched = sum(1 for token in tokens if token in lowered)
    coverage = matched / len(tokens)
    if coverage >= 0.5:
        return "supports", ""
    partial_threshold = 0.1 if _cross_language(claim_text, source) else 0.25
    if coverage >= partial_threshold:
        return "partially_supports", f"来源仅覆盖 {matched}/{len(tokens)} 个关键 token"
    return "unrelated", f"来源正文仅覆盖 {matched}/{len(tokens)} 个关键 token，不足以支持该结论"


def _best_source_for_numbers(
    claim_text: str, sources: Sequence[SourceRead],
) -> SourceRead | None:
    """未编号的数据主张：只要本轮确实读过含该数字的来源，就不算“无来源支持”。

    引用编号缺失属于写作问题，不等同于编造；仍要求数字与至少 3 个关键 token
    同时出现在同一来源正文中，避免仅凭一个数字（如年份）误判为有证据。
    """
    numbers = _claim_numbers(claim_text)
    if not numbers or not sources:
        return None
    tokens = _tokens(claim_text)
    best: tuple[int, SourceRead] | None = None
    for source in sources:
        compact = re.sub(r"\s+", "", source.text)
        lowered = source.text.casefold()
        if any(re.sub(r"\s+", "", number) not in compact
               and number.casefold() not in lowered for number in numbers):
            continue
        matched = sum(1 for token in tokens if token in lowered)
        if matched < 3:
            continue
        if best is None or matched > best[0]:
            best = (matched, source)
    return best[1] if best else None


def verify_claims(text: str, evidence: Sequence[ToolEvidence]) -> Dict[str, Any]:
    """核验报告关键主张与工具账本来源的支持关系。"""
    sources = extract_source_reads(evidence)
    usable = [source for source in sources if len(source.text.strip()) >= 120]
    claims = extract_key_claims(text)
    if not usable or not claims:
        return {
            "applicable": False, "claims": [], "links": [],
            "counts": {"claims": len(claims), "supported": 0, "partial": 0,
                       "unverified": 0, "unsupported": 0, "stale": 0},
            "critical_gaps": [], "checked_sources": len(usable),
        }
    by_key = {source.key: source for source in usable}
    # 只有一个明确读取的来源（典型：上传文档分析）时，未显式编号的主张默认由
    # 该来源承担证据义务；仍会核对关键数字是否真的出现在正文中。
    implicit = usable[0] if len(usable) == 1 and usable[0].fetched else None
    citation_map = extract_citation_map(text)
    counts = {"claims": len(claims), "supported": 0, "partial": 0,
              "unverified": 0, "unsupported": 0, "stale": 0}
    links: List[EvidenceLink] = []
    gaps: List[Dict[str, str]] = []
    for claim in claims:
        refs = list(claim.refs) or ([implicit.ref] if implicit is not None else [])
        missing_map = [index for index in claim.citation_ids
                       if index not in citation_map]
        if missing_map:
            reason = f"引用编号 {missing_map[0]} 未在来源清单中给出可核验地址"
            gaps.append({"claim_id": claim.claim_id, "text": claim.text,
                         "reason": reason, "source": ""})
            counts["unverified"] += 1
            continue
        if not refs:
            if claim.kind == "data":
                source = _best_source_for_numbers(claim.text, usable)
                if source is not None:
                    links.append(EvidenceLink(
                        claim.claim_id, source.ref, "supports", True, "",
                        title=source.title, published_at=source.published_at,
                        excerpt=_excerpt_for_claim(claim.text, source.text),
                    ))
                    counts["supported"] += 1
                    continue
                reason = "关键数字没有来源引用，无法核验"
                gaps.append({"claim_id": claim.claim_id, "text": claim.text,
                             "reason": reason, "source": ""})
                counts["unsupported"] += 1
            else:
                counts["unverified"] += 1
            continue
        claim_gap = False
        for ref in refs:
            source = by_key.get(_ref_key(ref))
            local_echo = False
            if source is None:
                # 跨轮引用：本轮读取的本地资料（上一轮报告）中若包含该地址，
                # 用它作为转述来源，按“部分支持”处理而不是判为未读取。
                source = next(
                    (item for item in usable
                     if item.tool in _READ_TOOLS and str(ref) in item.text),
                    None,
                )
                local_echo = source is not None
            if source is None:
                reason = "引用来源未在本次工具账本中读取"
                gaps.append({"claim_id": claim.claim_id, "text": claim.text,
                             "reason": reason, "source": ref})
                claim_gap = True
                links.append(EvidenceLink(claim.claim_id, ref, "unrelated", False, reason))
                continue
            relation, reason = _support_relation(claim.text, source.text)
            if local_echo and relation != "unrelated":
                relation = "partially_supports"
                reason = "引用地址来自本轮读取的本地资料（跨轮转述）"
            links.append(EvidenceLink(
                claim.claim_id, ref, relation, relation != "unrelated", reason,
                title=source.title, published_at=source.published_at,
                excerpt=_excerpt_for_claim(claim.text, source.text),
            ))
            if relation == "unrelated":
                gaps.append({"claim_id": claim.claim_id, "text": claim.text,
                             "reason": reason, "source": ref})
                claim_gap = True
            elif relation == "partially_supports":
                counts["partial"] += 1
            else:
                counts["supported"] += 1
            # 来源过时：结论用“当前/最新/今年”描述时，旧来源必须披露
            if _CURRENT_CLAIM.search(claim.text) and source.published_at:
                year_match = _DATE_RE.search(source.published_at)
                if (year_match and int(year_match.group(1))
                        < datetime.utcnow().year - 2):
                    stale_reason = (
                        f"来源发布时间 {source.published_at} 早于当前状态描述，"
                        "不能直接代表最新情况"
                    )
                    gaps.append({"claim_id": claim.claim_id, "text": claim.text,
                                 "reason": stale_reason, "source": ref})
                    counts["stale"] += 1
                    claim_gap = True
        if claim_gap:
            counts["unsupported"] += 1
    return {
        "applicable": True, "claims": [
            {"claim_id": claim.claim_id, "text": claim.text, "kind": claim.kind,
             "citation_ids": claim.citation_ids, "refs": claim.refs}
            for claim in claims
        ],
        "links": [link.__dict__ for link in links],
        "counts": counts, "critical_gaps": gaps,
        "checked_sources": len(usable),
    }
