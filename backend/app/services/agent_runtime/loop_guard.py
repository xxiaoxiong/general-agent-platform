"""内部工具重复调用熔断。

DeepAgents 自带的文件/子代理工具（write_file、edit_file、task、write_todos 等）
不经过 ``ToolAdapterFactory``，因此 ``AGENT_MAX_SAME_TOOL_CALLS`` 之前只覆盖
平台工具。模型在缺少命令执行能力时，可能反复用完全相同的参数写同一个脚本
文件（把“写文件”误当“执行文件”），直到 Run 超时。

本中间件在主代理与全部子代理之间共享调用指纹计数：同一工具 + 完全相同的
参数超过阈值后直接返回错误 ToolMessage，不再真正执行工具，迫使模型改变
策略或结束本轮。
"""
from __future__ import annotations

import hashlib
import json
import uuid
from typing import Awaitable, Callable, Dict

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage

from app.core.config import settings


class InternalToolLoopGuard(AgentMiddleware):
    """同一 (工具名, 参数) 重复调用超过阈值即拒绝执行。"""

    def __init__(self, limit: int | None = None) -> None:
        super().__init__()
        configured = (
            int(getattr(settings, "AGENT_MAX_SAME_TOOL_CALLS", 3))
            if limit is None else int(limit)
        )
        self.limit = max(0, configured)
        self._counts: Dict[str, int] = {}

    def _fingerprint(self, request: object) -> tuple[str, str, dict]:
        call = getattr(request, "tool_call", None) or {}
        if not isinstance(call, dict):
            call = dict(call) if hasattr(call, "items") else {}
        name = str(call.get("name") or "")
        args = call.get("args") if isinstance(call.get("args"), dict) else {}
        try:
            digest = hashlib.sha256(
                json.dumps(args, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
            ).hexdigest()[:16]
        except (TypeError, ValueError):
            digest = uuid.uuid4().hex[:16]
        return name, f"{name}:{digest}", call

    async def awrap_tool_call(
        self,
        request: object,
        handler: Callable[[object], Awaitable[object]],
    ) -> object:
        if self.limit <= 0:
            return await handler(request)
        name, key, call = self._fingerprint(request)
        count = self._counts.get(key, 0) + 1
        self._counts[key] = count
        if count <= self.limit:
            return await handler(request)
        return ToolMessage(
            content=(
                f"错误：工具 '{name}' 以完全相同参数已连续调用 {count} 次"
                f"（上限 {self.limit}），已拒绝本次执行。请立即停止重复调用："
                "改变参数、换用其它工具，或直接给出最终回答。"
                "如果本会话没有命令执行能力，不要通过写脚本文件来间接执行命令。"
            ),
            tool_call_id=str(call.get("id") or f"loop-{uuid.uuid4().hex[:12]}"),
            name=name or None,
            status="error",
        )
