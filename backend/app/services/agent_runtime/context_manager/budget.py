"""Token 预算与分段配额（任务书 §5.1.2 / §5.1.3）。

``input_budget = context_length - reserved_output - safety_margin`` 由 Policy 计算；
本模块负责把预算分配给不同优先级的上下文 Section：

- P0（系统规则 / 原始目标 / 硬约束 / 未决副作用）不可压缩，超出即 Overflow；
- P1（计划 / 已验证事实 / 最近对话）优先保留；
- P2（项目记忆 / 用户记忆 / 历史会话）按上限注入；
- P3（旧对话 / 冗长工具输出）优先压缩、外置或按需二次读取。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Mapping

from .policy import ContextPolicy


class Priority(str, Enum):
    P0 = "P0"
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"


# 各优先级在输入预算中的基准配额比例（P0 不受限，只受总预算约束）
_PRIORITY_RATIOS: Mapping[Priority, float] = {
    Priority.P1: 0.40,
    Priority.P2: 0.22,
    Priority.P3: 0.20,
}

# P2 内部细分：记忆 / 历史
_SECTION_RATIOS: Mapping[str, float] = {
    "recent_messages": 0.40,
    "plan": 0.12,
    "verified_facts": 0.12,
    "decisions": 0.08,
    "project_memory": 0.10,
    "user_memory": 0.05,
    "episodic_history": 0.12,
    "tool_outputs": 0.08,
    "old_history": 0.06,
}


@dataclass
class SectionPlan:
    """一个上下文 Section 的预算分配结果。"""

    key: str
    priority: Priority
    tokens: int                     # 原始估算
    cap: int                        # 该 Section 的硬上限
    allowed: int                    # 实际可注入 Token
    dropped: bool = False
    reason: str = ""

    @property
    def truncated(self) -> bool:
        return self.allowed < self.tokens

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "priority": self.priority.value,
            "tokens": self.tokens,
            "cap": self.cap,
            "allowed": self.allowed,
            "dropped": self.dropped,
            "truncated": self.truncated,
            "reason": self.reason,
        }


@dataclass
class BudgetPlan:
    """一次完整输入预算分配结果。"""

    input_budget: int
    used: int
    level: str
    overflow: bool = False
    gaps: list[dict[str, Any]] = field(default_factory=list)
    dropped_keys: list[str] = field(default_factory=list)
    sections: list[SectionPlan] = field(default_factory=list)

    @property
    def usage_ratio(self) -> float:
        return round(self.used / self.input_budget, 4) if self.input_budget else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "input_budget": self.input_budget,
            "used": self.used,
            "usage_ratio": self.usage_ratio,
            "level": self.level,
            "overflow": self.overflow,
            "gaps": self.gaps[:8],
            "dropped": self.dropped_keys[:12],
            "sections": [item.as_dict() for item in self.sections],
        }


class ContextOverflowError(RuntimeError):
    """P0 保护区（目标 / 硬约束 / 未决副作用）无法放入预算。

    不得静默截断：调用方必须显式停止并要求重新规划，或明确提示用户。
    """

    def __init__(self, message: str, *, gaps: Iterable[Mapping[str, Any]] = ()) -> None:
        super().__init__(message)
        self.gaps = [dict(item) for item in gaps]


class ContextBudget:
    """基于 ContextPolicy 的预算分配器。"""

    def __init__(self, policy: ContextPolicy) -> None:
        self.policy = policy
        self.input_budget = policy.input_budget

    # ── 配额 ────────────────────────────────────────────────────────────

    def cap_for(self, key: str, priority: Priority) -> int:
        if priority is Priority.P0:
            return self.input_budget
        if key in {"project_memory", "persistent_memory"}:
            return min(
                int(self.input_budget * _PRIORITY_RATIOS[Priority.P2]),
                self.policy.memory_token_cap,
            )
        if key == "user_memory":
            return min(
                int(self.input_budget * _PRIORITY_RATIOS[Priority.P2] * 0.5),
                max(128, self.policy.memory_token_cap // 2),
            )
        if key == "episodic_history":
            return min(
                int(self.input_budget * _PRIORITY_RATIOS[Priority.P2]),
                self.policy.history_token_cap,
            )
        if key == "tool_outputs":
            return int(self.input_budget * _PRIORITY_RATIOS[Priority.P3])
        # 已知 Section 走细分比例
        ratio = _SECTION_RATIOS.get(key)
        if ratio is not None:
            return max(64, int(self.input_budget * ratio))
        return max(64, int(self.input_budget * _PRIORITY_RATIOS.get(priority, 0.1)))

    def level(self, used: int) -> str:
        return self.policy.level(used)

    # ── 分配 ────────────────────────────────────────────────────────────

    def allocate(
        self,
        sections: Iterable[tuple[str, Priority, int]],
    ) -> BudgetPlan:
        """按优先级分配预算。

        入参 ``(key, priority, tokens)``；返回每段允许注入的 Token。
        P0 全部保留；若 P0 总量超出输入预算，标记 overflow 并给出缺口，
        由调用方显式处理（ContextOverflowError），不得静默裁剪。
        """
        items = list(sections)
        plans: list[SectionPlan] = []
        p0_used = 0
        for key, priority, tokens in items:
            if priority is Priority.P0:
                p0_used += max(0, int(tokens))

        overflow = p0_used > self.input_budget
        gaps: list[dict[str, Any]] = []
        if overflow:
            for key, priority, tokens in items:
                if priority is Priority.P0:
                    gaps.append({
                        "key": key,
                        "priority": priority.value,
                        "tokens": int(tokens),
                        "reason": "P0 内容超出输入预算，不能静默截断",
                    })

        remaining = max(0, self.input_budget - (p0_used if not overflow else self.input_budget))
        for key, priority, tokens in items:
            tokens = max(0, int(tokens))
            if priority is Priority.P0:
                plans.append(SectionPlan(
                    key=key, priority=priority, tokens=tokens,
                    cap=self.input_budget,
                    allowed=tokens if not overflow else tokens,
                    dropped=False,
                    reason="P0 必须保留" if not overflow else "P0 超限（缺口已记录）",
                ))
                continue
            cap = self.cap_for(key, priority)
            allowed = min(tokens, cap, remaining)
            remaining = max(0, remaining - allowed)
            plans.append(SectionPlan(
                key=key, priority=priority, tokens=tokens, cap=cap,
                allowed=allowed,
                dropped=(tokens > 0 and allowed <= 0),
                reason=(
                    "" if allowed >= tokens
                    else ("预算不足，按上限截断" if allowed > 0 else "预算不足，整段丢弃")
                ),
            ))

        used = sum(item.allowed for item in plans)
        # used 可能因 P0 溢出而大于预算：level 统一按 emergency 处理
        level = "emergency" if (overflow or used >= self.policy.emergency_tokens) else self.level(used)
        return BudgetPlan(
            input_budget=self.input_budget,
            used=used,
            level=level,
            overflow=overflow,
            gaps=gaps,
            dropped_keys=[item.key for item in plans if item.dropped],
            sections=plans,
        )
