"""Context Compiler：上下文的收集、排序、去重与组装（任务书 §5.1.3）。

Compiler 只处理“平台自己注入的 Section”（System 附加块 / Goal / Working
Context / Memory / History）。DeepAgents 的消息通道与摘要由
``compressor.PlatformSummarizationMiddleware`` 在同一策略下控制，二者共用
``ContextPolicy`` / ``ContextBudget``，不形成第二套相互竞争的预算系统。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from app.services.knowledge.tokens import count_tokens

from .budget import BudgetPlan, ContextBudget, ContextOverflowError, Priority


@dataclass
class ContextSection:
    """一个可注入的上下文 Section。"""

    key: str
    priority: Priority
    content: str
    source: str = ""
    trust: str = "derived"       # authoritative / derived / untrusted
    # 估算 Token（由 compiler 统一计算，调用方不必填）
    tokens: int = 0

    def __post_init__(self) -> None:
        self.content = str(self.content or "")
        if self.tokens <= 0 and self.content:
            self.tokens = int(count_tokens(self.content))

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.content.encode("utf-8")).hexdigest()


@dataclass
class CompiledSection:
    key: str
    priority: Priority
    content: str
    source: str
    trust: str
    tokens: int
    original_tokens: int
    truncated: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "priority": self.priority.value,
            "source": self.source,
            "trust": self.trust,
            "tokens": self.tokens,
            "original_tokens": self.original_tokens,
            "truncated": self.truncated,
        }


@dataclass
class CompiledContext:
    sections: list[CompiledSection] = field(default_factory=list)
    plan: BudgetPlan | None = None
    deduplicated: list[str] = field(default_factory=list)

    @property
    def total_tokens(self) -> int:
        return sum(item.tokens for item in self.sections)

    @property
    def level(self) -> str:
        return self.plan.level if self.plan else "ok"

    @property
    def overflow(self) -> bool:
        return bool(self.plan and self.plan.overflow)

    @property
    def gaps(self) -> list[dict[str, Any]]:
        return list(self.plan.gaps) if self.plan else []

    @property
    def dropped_keys(self) -> list[str]:
        return list(self.plan.dropped_keys) if self.plan else []

    def render(self, *, keys: Iterable[str] | None = None) -> str:
        wanted = set(keys) if keys is not None else None
        chunks = [
            item.content.strip()
            for item in self.sections
            if item.content.strip() and (wanted is None or item.key in wanted)
        ]
        return "\n\n".join(chunks)

    def telemetry(self) -> dict[str, Any]:
        payload = {
            "level": self.level,
            "total_tokens": self.total_tokens,
            "sections": [item.as_dict() for item in self.sections],
        }
        if self.plan is not None:
            payload.update({
                "input_budget": self.plan.input_budget,
                "usage_ratio": self.plan.usage_ratio,
                "overflow": self.plan.overflow,
                "gaps": self.plan.gaps[:8],
                "dropped": self.plan.dropped_keys[:12],
            })
        if self.deduplicated:
            payload["deduplicated"] = self.deduplicated[:12]
        return payload


class ContextCompiler:
    """把 Section 列表编译为受预算约束的上下文。"""

    def __init__(self, budget: ContextBudget) -> None:
        self.budget = budget

    def compile(self, sections: Sequence[ContextSection]) -> CompiledContext:
        deduped: list[ContextSection] = []
        seen_hashes: set[str] = set()
        seen_keys: set[str] = set()
        duplicated: list[str] = []
        for section in sections:
            if not section.content.strip():
                continue
            digest = section.content_hash
            if digest in seen_hashes:
                duplicated.append(section.key)
                continue
            if section.key in seen_keys:
                duplicated.append(section.key)
                continue
            seen_hashes.add(digest)
            seen_keys.add(section.key)
            deduped.append(section)

        # 稳定排序：优先级升序（P0 最前），同优先级保持调用方顺序
        order = {Priority.P0: 0, Priority.P1: 1, Priority.P2: 2, Priority.P3: 3}
        deduped.sort(key=lambda item: order[item.priority])

        plan = self.budget.allocate(
            [(item.key, item.priority, item.tokens) for item in deduped]
        )
        allowed_by_key = {item.key: item for item in plan.sections}
        compiled: list[CompiledSection] = []
        for section in deduped:
            allocation = allowed_by_key.get(section.key)
            if allocation is None:
                continue
            allowed = allocation.allowed
            if allowed <= 0 and section.content.strip():
                continue
            content = section.content
            truncated = False
            if allowed < section.tokens:
                content = truncate_to_tokens(content, allowed)
                truncated = True
            compiled.append(CompiledSection(
                key=section.key,
                priority=section.priority,
                content=content,
                source=section.source,
                trust=section.trust,
                tokens=int(count_tokens(content)) if content else 0,
                original_tokens=section.tokens,
                truncated=truncated,
            ))
        return CompiledContext(sections=compiled, plan=plan, deduplicated=duplicated)

    @staticmethod
    def raise_if_overflow(compiled: CompiledContext) -> None:
        """P0 超出预算时显式失败（调用方映射为 limit_exceeded / 重新规划）。"""
        if not compiled.overflow:
            return
        summary = "；".join(
            f"{item.get('key')}={item.get('tokens')}"
            for item in compiled.gaps[:6]
        )
        raise ContextOverflowError(
            "上下文保护区（原始目标 / 硬约束 / 未决副作用）超出模型输入预算，"
            "不能静默截断；请缩减输入或重新规划后重试。"
            + (f" 缺口：{summary}" if summary else ""),
            gaps=compiled.gaps,
        )


def truncate_to_tokens(text: str, max_tokens: int) -> str:
    """按估算 Token 截断文本（二分字符长度，保留前缀）。"""
    text = str(text or "")
    max_tokens = int(max_tokens)
    if max_tokens <= 0:
        return ""
    if count_tokens(text) <= max_tokens:
        return text
    marker = "\n…（内容按上下文预算截断，完整内容见来源记录）"
    marker_tokens = count_tokens(marker)
    budget = max(1, max_tokens - marker_tokens)
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if count_tokens(text[:mid]) <= budget:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip() + marker
