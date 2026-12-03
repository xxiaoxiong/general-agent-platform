"""Token 估算：确定性近似计量，明确标注“估算”来源（任务书 §5.1.2）。

精确 Tokenizer 不可得时使用 ``knowledge.tokens.count_tokens``：它按 CJK 字符、
拉丁词与标点折算，只用于预算与裁剪判断，不用于计费，也不伪装成真实 usage。
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Mapping

from app.services.knowledge.tokens import count_tokens

# 每条消息的角色/分隔/结构开销（保守估计）
MESSAGE_OVERHEAD_TOKENS = 6
TOOL_SCHEMA_OVERHEAD_TOKENS = 8
ESTIMATOR_NAME = "approx:knowledge.count_tokens"


def estimate_text(text: Any) -> int:
    if text is None:
        return 0
    return int(count_tokens(str(text)))


def _content_text(content: Any) -> str:
    """把 LangChain / 平台消息的富内容压成可计量的文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, Mapping):
                block_type = str(block.get("type") or "")
                if block_type in {"text", "input_text"}:
                    parts.append(str(block.get("text") or ""))
                elif block_type in {"image_url", "input_image", "image"}:
                    # 图片按固定占位估算（真实视觉 Token 由供应商决定，无法本地精确）
                    parts.append("[image]")
                else:
                    parts.append(json.dumps(block, ensure_ascii=False, default=str))
            else:
                parts.append(str(block))
        return "\n".join(parts)
    if isinstance(content, Mapping):
        return json.dumps(content, ensure_ascii=False, default=str)
    return str(content)


def _tool_calls_text(tool_calls: Any) -> str:
    if not tool_calls:
        return ""
    if isinstance(tool_calls, list):
        return json.dumps(tool_calls, ensure_ascii=False, default=str)
    return str(tool_calls)


def content_text(content: Any) -> str:
    """公开的消息内容文本化入口（供压缩/裁剪复用）。"""
    return _content_text(content)


def estimate_message(message: Any) -> int:
    """估算单条消息（含工具调用参数与结果）。"""
    if isinstance(message, Mapping):
        content = message.get("content")
        tool_calls = message.get("tool_calls")
        extra = message.get("additional_kwargs") or {}
    else:
        content = getattr(message, "content", "")
        tool_calls = getattr(message, "tool_calls", None)
        extra = getattr(message, "additional_kwargs", None) or {}
    tokens = estimate_text(_content_text(content))
    if tool_calls:
        tokens += estimate_text(_tool_calls_text(tool_calls))
    if extra:
        # 只计量有实际体积的扩展字段（reasoning / 结构化输出等）
        try:
            tokens += estimate_text(json.dumps(extra, ensure_ascii=False, default=str))
        except Exception:  # noqa: BLE001 不可序列化扩展字段不阻断估算
            pass
    return tokens + MESSAGE_OVERHEAD_TOKENS


def estimate_messages(messages: Iterable[Any]) -> int:
    return sum(estimate_message(item) for item in (messages or []))


def estimate_tools(tools: Iterable[Any]) -> int:
    """估算工具 Schema 占用的输入 Token。"""
    total = 0
    for tool in tools or []:
        payload: dict[str, Any]
        if isinstance(tool, Mapping):
            payload = dict(tool)
        else:
            payload = {
                "name": getattr(tool, "name", ""),
                "description": getattr(tool, "description", ""),
                "args": getattr(tool, "args", {}) or {},
            }
        try:
            text = json.dumps(payload, ensure_ascii=False, default=str)
        except Exception:  # noqa: BLE001
            text = str(payload)
        total += estimate_text(text) + TOOL_SCHEMA_OVERHEAD_TOKENS
    return total
