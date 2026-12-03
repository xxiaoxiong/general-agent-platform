"""Context Policy：模型上下文窗口 / 输出预留 / 分级阈值（任务书 §5.1.1）。

口径必须严格区分：

- ``context_length``：模型总窗口（输入 + 输出）；
- ``max_tokens``：单次输出上限，不等于窗口；
- ``input_budget``：``context_length - reserved_output - safety_margin``。

模型未配置窗口时使用明确保守默认值，并标记 ``source="fallback"``；
禁止静默假定所有模型窗口相同。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from app.core.config import settings

logger = logging.getLogger("ai_plat.context_manager")

MIN_CONTEXT_LENGTH = 2048


@dataclass(frozen=True)
class ContextPolicy:
    """一次 Run 的上下文策略（由模型配置服务端推导，模型不可修改）。"""

    model_name: str
    context_length: int
    max_output_tokens: int          # 模型配置的单次输出上限
    reserved_output_tokens: int     # 实际为输出预留的窗口
    safety_margin_tokens: int       # 估算误差 / 系统开销安全余量
    input_budget: int               # 实际可用输入预算
    tokenizer: str = "approx"
    source: str = "model_config"    # model_config | fallback
    provider: str = ""

    # 分级阈值（按输入预算使用率）
    warning_ratio: float = 0.75
    compact_ratio: float = 0.85
    emergency_ratio: float = 0.92
    # 压缩后保留的最近消息数
    keep_recent_messages: int = 8
    # 工具输出预览长度（外置后模型可见部分）
    tool_preview_chars: int = 1200
    # 记忆/历史注入上限（占输入预算比例）
    memory_token_ratio: float = 0.15
    history_token_ratio: float = 0.12

    # ── 阈值换算 ────────────────────────────────────────────────────────

    @property
    def warning_tokens(self) -> int:
        return int(self.input_budget * self.warning_ratio)

    @property
    def compact_tokens(self) -> int:
        return int(self.input_budget * self.compact_ratio)

    @property
    def emergency_tokens(self) -> int:
        return int(self.input_budget * self.emergency_ratio)

    @property
    def memory_token_cap(self) -> int:
        return max(128, int(self.input_budget * self.memory_token_ratio))

    @property
    def history_token_cap(self) -> int:
        return max(128, int(self.input_budget * self.history_token_ratio))

    def level(self, used_tokens: int) -> str:
        """按使用量返回 ok / warning / compact / emergency。

        ``used_tokens`` 为完整输入估算（System + 工具 Schema + 消息）。
        """
        if used_tokens >= self.emergency_tokens:
            return "emergency"
        if used_tokens >= self.compact_tokens:
            return "compact"
        if used_tokens >= self.warning_tokens:
            return "warning"
        return "ok"

    def as_dict(self) -> dict[str, Any]:
        return {
            "model": self.model_name,
            "provider": self.provider,
            "context_length": self.context_length,
            "max_output_tokens": self.max_output_tokens,
            "reserved_output_tokens": self.reserved_output_tokens,
            "safety_margin_tokens": self.safety_margin_tokens,
            "input_budget": self.input_budget,
            "tokenizer": self.tokenizer,
            "source": self.source,
            "warning_tokens": self.warning_tokens,
            "compact_tokens": self.compact_tokens,
            "emergency_tokens": self.emergency_tokens,
            "keep_recent_messages": self.keep_recent_messages,
        }

    # ── 构造 ────────────────────────────────────────────────────────────

    @classmethod
    def from_model_config(
        cls,
        model_config: Optional[Mapping[str, Any]],
        *,
        provider_name: str = "",
        run_id: str = "",
    ) -> "ContextPolicy":
        cfg = dict(model_config or {})
        name = str(cfg.get("name") or "unknown")
        raw_window = cfg.get("context_length")
        source = "model_config"
        try:
            context_length = int(raw_window) if raw_window is not None else 0
        except (TypeError, ValueError):
            context_length = 0
        if context_length <= 0:
            context_length = int(getattr(settings, "CONTEXT_DEFAULT_WINDOW", 32768) or 32768)
            source = "fallback"
            logger.warning(
                "模型 %s 未配置 context_length，使用保守默认窗口 %s（run=%s）",
                name, context_length, run_id or "-",
            )
        if context_length < MIN_CONTEXT_LENGTH:
            logger.warning(
                "模型 %s context_length=%s 低于安全下限 %s，按下限执行（run=%s）",
                name, context_length, MIN_CONTEXT_LENGTH, run_id or "-",
            )
            context_length = MIN_CONTEXT_LENGTH

        raw_output = cfg.get("max_tokens")
        try:
            max_output = int(raw_output) if raw_output is not None else 0
        except (TypeError, ValueError):
            max_output = 0
        if max_output <= 0:
            max_output = int(
                getattr(settings, "CONTEXT_DEFAULT_OUTPUT_TOKENS", 4096) or 4096
            )
            # 输出上限缺省同样标记 fallback（不影响窗口本身是否来自配置）
            if source == "model_config":
                source = "model_config_output_fallback"

        output_cap = max(
            256, int(context_length * float(getattr(
                settings, "CONTEXT_OUTPUT_RESERVE_RATIO_CAP", 0.25) or 0.25))
        )
        reserved_output = min(max_output, output_cap, max(256, context_length // 2))

        margin_ratio = float(getattr(settings, "CONTEXT_SAFETY_MARGIN_RATIO", 0.05) or 0.05)
        margin_min = int(getattr(settings, "CONTEXT_SAFETY_MARGIN_MIN", 512) or 512)
        safety_margin = max(margin_min, int(context_length * margin_ratio))
        input_budget = max(1024, context_length - reserved_output - safety_margin)
        if input_budget <= 0:  # 理论不可达（上面已保证 >= 1024）
            input_budget = max(1024, context_length // 2)

        tokenizer = str(cfg.get("tokenizer") or "approx")
        extra = cfg.get("extra_params") if isinstance(cfg.get("extra_params"), dict) else {}
        if "tokenizer" in extra:
            tokenizer = str(extra.get("tokenizer") or tokenizer)

        warning_ratio = min(0.9, max(0.5, float(
            getattr(settings, "CONTEXT_WARNING_RATIO", 0.75) or 0.75)))
        compact_ratio = min(0.95, max(warning_ratio + 0.01, float(
            getattr(settings, "CONTEXT_COMPACT_RATIO", 0.85) or 0.85)))
        emergency_ratio = min(0.99, max(compact_ratio + 0.01, float(
            getattr(settings, "CONTEXT_EMERGENCY_RATIO", 0.92) or 0.92)))

        return cls(
            model_name=name,
            context_length=context_length,
            max_output_tokens=max_output,
            reserved_output_tokens=reserved_output,
            safety_margin_tokens=safety_margin,
            input_budget=input_budget,
            tokenizer=tokenizer,
            source=source,
            provider=provider_name,
            warning_ratio=warning_ratio,
            compact_ratio=compact_ratio,
            emergency_ratio=emergency_ratio,
            keep_recent_messages=max(
                2, int(getattr(settings, "CONTEXT_KEEP_RECENT_MESSAGES", 8) or 8)
            ),
            tool_preview_chars=max(
                200, int(getattr(settings, "CONTEXT_TOOL_PREVIEW_CHARS", 1200) or 1200)
            ),
            memory_token_ratio=float(
                getattr(settings, "CONTEXT_MEMORY_TOKEN_RATIO", 0.15) or 0.15
            ),
            history_token_ratio=float(
                getattr(settings, "CONTEXT_HISTORY_TOKEN_RATIO", 0.12) or 0.12
            ),
        )


def context_manager_enabled() -> bool:
    return bool(getattr(settings, "CONTEXT_MANAGER_ENABLED", True))
