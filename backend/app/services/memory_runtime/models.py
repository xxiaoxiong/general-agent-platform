"""结构化长期记忆的类型、作用域与严格 Schema 校验（任务书 §5.3.1）。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Sequence

SCOPE_USER = "user"
SCOPE_PROJECT = "project"
SCOPES = (SCOPE_USER, SCOPE_PROJECT)

TYPE_PREFERENCE = "preference"
TYPE_CONSTRAINT = "constraint"
TYPE_PROJECT_FACT = "project_fact"
TYPE_DECISION = "decision"
TYPE_TECHNICAL_FINDING = "technical_finding"
TYPE_PENDING_TASK = "pending_task"
TYPE_MILESTONE = "milestone"
MEMORY_TYPES = (
    TYPE_PREFERENCE, TYPE_CONSTRAINT, TYPE_PROJECT_FACT, TYPE_DECISION,
    TYPE_TECHNICAL_FINDING, TYPE_PENDING_TASK, TYPE_MILESTONE,
)
USER_TYPES = (TYPE_PREFERENCE, TYPE_CONSTRAINT)
PROJECT_TYPES = (
    TYPE_PROJECT_FACT, TYPE_DECISION, TYPE_CONSTRAINT,
    TYPE_TECHNICAL_FINDING, TYPE_PENDING_TASK, TYPE_MILESTONE,
)

STATUS_CANDIDATE = "candidate"
STATUS_ACTIVE = "active"
STATUS_SUPERSEDED = "superseded"
STATUS_REJECTED = "rejected"
STATUS_EXPIRED = "expired"
STATUSES = (
    STATUS_CANDIDATE, STATUS_ACTIVE, STATUS_SUPERSEDED,
    STATUS_REJECTED, STATUS_EXPIRED,
)

# 来源类型：只有后两类（显式用户表达 / 可核验回执）才可能直接进入 Active
SOURCE_USER_EXPLICIT = "user_explicit"
SOURCE_RUN_FINAL = "run_final"
SOURCE_TOOL_RECEIPT = "tool_receipt"
SOURCE_TEST_RECEIPT = "test_receipt"
SOURCE_CODE = "code"
SOURCE_CONFIG = "config"
SOURCE_CONVERSATION = "conversation"
SOURCE_KINDS = (
    SOURCE_USER_EXPLICIT, SOURCE_RUN_FINAL, SOURCE_TOOL_RECEIPT,
    SOURCE_TEST_RECEIPT, SOURCE_CODE, SOURCE_CONFIG, SOURCE_CONVERSATION,
)
_VERIFIABLE_SOURCES = {
    SOURCE_USER_EXPLICIT, SOURCE_TOOL_RECEIPT, SOURCE_TEST_RECEIPT,
    SOURCE_CODE, SOURCE_CONFIG,
}

MAX_CONTENT_CHARS = 2000
MAX_ITEMS_PER_EXTRACTION = 8

# 明显凭据形态：默认拒绝进入长期记忆（宁可漏记，不落敏感信息）
_SECRET_PATTERN = re.compile(
    r"(?i)(?:api[_-]?key|access[_-]?key|secret|password|passwd|token)\s*[:=]\s*\S{6,}"
    r"|sk-[A-Za-z0-9]{16,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"
)


class MemorySchemaError(ValueError):
    """提取结果不符合严格 Schema（整条拒绝，不做静默修补）。"""


def contains_secret(text: str) -> bool:
    """疑似凭据/密钥：默认不进入长期记忆（迁移与提取共用同一判定）。"""
    return bool(_SECRET_PATTERN.search(str(text or "")))


@dataclass
class MemoryCandidate:
    scope: str
    memory_type: str
    content: str
    confidence: float = 0.6
    title: str = ""
    source_kind: str = SOURCE_RUN_FINAL
    source_message_ids: List[str] = field(default_factory=list)
    source_artifact_refs: List[str] = field(default_factory=list)
    evidence_refs: List[str] = field(default_factory=list)
    user_stated: bool = False
    supersedes_memory_id: int | None = None
    valid_from: Any = None
    valid_to: Any = None
    extra: Dict[str, Any] = field(default_factory=dict)

    @property
    def has_evidence(self) -> bool:
        # 用户明确表达本身就是来源证据（服务端从用户消息判定 user_stated）
        return bool(
            self.user_stated
            or self.source_message_ids
            or self.source_artifact_refs
            or self.evidence_refs
        )


def _require_str(value: Any, field_name: str, *, max_len: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MemorySchemaError(f"{field_name} 必须是非空字符串")
    text = value.strip()
    if len(text) > max_len:
        raise MemorySchemaError(f"{field_name} 超过 {max_len} 字符")
    return text


def _optional_str_list(value: Any, field_name: str) -> List[str]:
    if value in (None, ""):
        return []
    if not isinstance(value, list):
        raise MemorySchemaError(f"{field_name} 必须是字符串数组")
    out: List[str] = []
    for item in value[:12]:
        if not isinstance(item, (str, int)):
            raise MemorySchemaError(f"{field_name} 只能包含字符串")
        text = str(item).strip()[:160]
        if text:
            out.append(text)
    return out


def parse_extraction_payload(
    payload: Any,
    *,
    user_stated: bool = False,
    source_kind: str = SOURCE_RUN_FINAL,
    source_message_ids: Sequence[str] = (),
    evidence_refs: Sequence[str] = (),
) -> List[MemoryCandidate]:
    """把模型输出解析为严格校验后的候选记忆。

    任何一条不合法都会抛 ``MemorySchemaError``（宁可整批重试，不写入半真半假
    的记忆）。
    """
    if isinstance(payload, Mapping):
        items = payload.get("memories")
    else:
        items = payload
    if not isinstance(items, list):
        raise MemorySchemaError("提取结果必须是 {\"memories\": [...]} 结构")
    out: List[MemoryCandidate] = []
    for index, item in enumerate(items[:MAX_ITEMS_PER_EXTRACTION]):
        if not isinstance(item, Mapping):
            raise MemorySchemaError(f"第 {index + 1} 条记忆不是对象")
        scope = str(item.get("scope") or "").strip().lower()
        if scope not in SCOPES:
            raise MemorySchemaError(f"第 {index + 1} 条 scope 非法：{scope}")
        memory_type = str(item.get("type") or "").strip().lower()
        if memory_type not in MEMORY_TYPES:
            raise MemorySchemaError(f"第 {index + 1} 条 type 非法：{memory_type}")
        if scope == SCOPE_USER and memory_type not in USER_TYPES:
            raise MemorySchemaError(
                f"第 {index + 1} 条 User Scope 只允许 {USER_TYPES}"
            )
        if scope == SCOPE_PROJECT and memory_type not in PROJECT_TYPES:
            raise MemorySchemaError(
                f"第 {index + 1} 条 Project Scope 只允许 {PROJECT_TYPES}"
            )
        content = _require_str(item.get("content"), "content", max_len=MAX_CONTENT_CHARS)
        if contains_secret(content):
            raise MemorySchemaError(
                f"第 {index + 1} 条记忆疑似包含凭据/密钥，拒绝进入长期记忆"
            )
        try:
            confidence = float(item.get("confidence", 0.6))
        except (TypeError, ValueError) as exc:
            raise MemorySchemaError(f"第 {index + 1} 条 confidence 非法") from exc
        if not 0.0 <= confidence <= 1.0:
            raise MemorySchemaError(f"第 {index + 1} 条 confidence 必须在 0~1")
        title = str(item.get("title") or "").strip()[:200]
        supersedes = item.get("supersedes_memory_id")
        if supersedes is not None:
            try:
                supersedes = int(supersedes)
            except (TypeError, ValueError) as exc:
                raise MemorySchemaError(
                    f"第 {index + 1} 条 supersedes_memory_id 非法"
                ) from exc
        extra: Dict[str, Any] = {}
        if reason := item.get("reason"):
            extra["reason"] = _require_str(reason, "reason", max_len=500)
        alternatives = _optional_str_list(item.get("alternatives"), "alternatives")
        if alternatives:
            extra["alternatives"] = alternatives[:6]
        if version := item.get("applies_to_version"):
            extra["applies_to_version"] = _require_str(
                version, "applies_to_version", max_len=80,
            )
        out.append(MemoryCandidate(
            scope=scope,
            memory_type=memory_type,
            content=content,
            title=title,
            confidence=confidence,
            source_kind=source_kind,
            source_message_ids=list(dict.fromkeys([
                *[str(x) for x in source_message_ids],
                *_optional_str_list(item.get("source_message_ids"), "source_message_ids"),
            ])),
            source_artifact_refs=_optional_str_list(
                item.get("source_artifact_refs"), "source_artifact_refs",
            ),
            evidence_refs=list(dict.fromkeys([
                *[str(x) for x in evidence_refs],
                *_optional_str_list(item.get("evidence_refs"), "evidence_refs"),
            ])),
            user_stated=bool(user_stated),
            supersedes_memory_id=supersedes,
            extra=extra,
        ))
    return out


def memory_render_header(memory: Any) -> str:
    """注入模型时的单条记忆头（明确 scope/type/状态/置信度/来源）。"""
    kind = getattr(memory, "memory_type", "")
    status = getattr(memory, "status", "")
    confidence = getattr(memory, "confidence", 0.0)
    refs = []
    if getattr(memory, "source_run_id", None):
        refs.append(f"run:{memory.source_run_id}")
    if getattr(memory, "source_conversation_id", None):
        refs.append(f"session:{memory.source_conversation_id}")
    for item in (getattr(memory, "evidence_refs", None) or [])[:3]:
        refs.append(str(item))
    return (
        f"[{kind}/{status}/conf={float(confidence):.2f}]"
        + (f"（来源：{'、'.join(refs)}）" if refs else "（来源：未标注）")
    )


def is_verifiable_source(source_kind: str) -> bool:
    return str(source_kind or "") in _VERIFIABLE_SOURCES


def allowed_types_for_scope(scope: str) -> Iterable[str]:
    return USER_TYPES if scope == SCOPE_USER else PROJECT_TYPES
