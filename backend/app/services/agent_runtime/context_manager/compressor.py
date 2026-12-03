"""Context Compressor：显式摘要配置 + 紧急安全裁剪（任务书 §5.1.4）。

关键约束：

1. **不叠加两个互相竞争的摘要中间件**：本模块的
   ``PlatformSummarizationMiddleware`` 继承 DeepAgents 的
   ``SummarizationMiddleware`` 并沿用其 public name（按名替换基栈默认实现），
   全栈只保留一个摘要中间件；
2. 摘要触发阈值由平台 ``ContextPolicy`` 计算（模型窗口 - 输出预留 - 安全余量），
   不再依赖模型 profile 缺失时的 170k 固定阈值；
3. 紧急档（默认 92%）只做确定性安全裁剪：把旧工具输出替换为预览（P3），
   P0（系统规则 / 原始目标 / 硬约束 / 未决副作用）永不裁剪；
4. 压缩前后消息数、Token 估算、触发原因、摘要事件与失败原因全部可观察。

DeepAgents 的摘要把被淘汰历史写入 Backend（``/conversation_history/*.md``），
模型可再用 ``read_file`` 二次读取；这是“外置而非丢失”，平台保留该行为。
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Iterable, Optional

from langchain.agents.middleware.types import (
    ExtendedModelResponse,
    ModelRequest,
    ModelResponse,
)
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from ..context import RuntimeContext
from ..events import EventBus, RuntimeEvent
from .estimator import content_text, estimate_messages, estimate_text, estimate_tools
from .policy import ContextPolicy

logger = logging.getLogger("ai_plat.context_manager")

# 平台摘要中间件沿用 DeepAgents 的 public name，确保按名替换默认中间件
PUBLIC_MIDDLEWARE_NAME = "SummarizationMiddleware"
# 摘要事件版本：版本不一致或游标失效时从权威消息重建，不沿用旧摘要
SUMMARY_EVENT_VERSION = "platform-summary/v1"


def platform_token_counter(
    messages: Iterable[Any],
    *,
    tools: Any = None,
) -> int:
    """摘要中间件使用的 Token 计数（与平台预算同一口径）。"""
    total = estimate_messages(messages)
    if tools:
        total += estimate_tools(tools)
    return total


def build_platform_summarization_middleware(
    model: Any,
    backend: Any,
    *,
    policy: ContextPolicy,
    ctx: Optional[RuntimeContext] = None,
    bus: Optional[EventBus] = None,
) -> "PlatformSummarizationMiddleware":
    from deepagents.middleware.summarization import SummarizationMiddleware

    return PlatformSummarizationMiddleware(
        model,
        backend=backend,
        policy=policy,
        ctx=ctx,
        bus=bus,
        base_cls=SummarizationMiddleware,
    )


class PlatformSummarizationMiddleware:
    """工厂包装：延迟继承，避免模块导入期依赖 deepagents 内部实现。"""

    def __new__(  # noqa: D102 - 工厂语义
        cls,
        model: Any,
        *,
        backend: Any,
        policy: ContextPolicy,
        ctx: Optional[RuntimeContext] = None,
        bus: Optional[EventBus] = None,
        base_cls: Any = None,
    ):
        from deepagents.middleware.summarization import SummarizationMiddleware

        base = base_cls or SummarizationMiddleware

        class _Impl(base):  # type: ignore[misc, valid-type]
            """DeepAgents 摘要中间件的平台策略实现（单实例，按名替换）。"""

            @property
            def name(self) -> str:  # noqa: D102 - 与基栈同名替换
                return PUBLIC_MIDDLEWARE_NAME

            def __init__(self) -> None:
                super().__init__(
                    model=model,
                    backend=backend,
                    trigger=("tokens", max(256, policy.compact_tokens)),
                    keep=("messages", max(2, policy.keep_recent_messages)),
                    token_counter=platform_token_counter,
                    # 旧消息里超大工具参数先截断，避免一次 write_file 参数长期占满窗口
                    truncate_args_settings={
                        "trigger": ("tokens", max(256, policy.warning_tokens)),
                        "keep": ("messages", max(4, policy.keep_recent_messages)),
                        "max_length": 2000,
                        "truncation_text": "…(argument truncated)",
                    },
                )
                self._platform_ctx = ctx
                self._platform_bus = bus
                self._policy = policy

            # ── 状态更新 / 事件 ──────────────────────────────────────

            def _summary_event_invalid_reason(self, messages, event) -> str:
                """摘要事件失效原因（版本变化 / 游标丢失 / 源消息变化）。"""
                if not isinstance(event, dict):
                    return "event_not_mapping"
                if event.get("platform_summary_version") != SUMMARY_EVENT_VERSION:
                    return "summary_version_mismatch"
                if event.get("summary_message") is None:
                    return "missing_summary"
                cutoff_id = event.get("cutoff_message_id")
                if cutoff_id:
                    if not any(
                        getattr(item, "id", None) == cutoff_id for item in messages
                    ):
                        return "cutoff_message_missing"
                    return ""
                cutoff = event.get("cutoff_index")
                if not isinstance(cutoff, int) or cutoff < 0 or cutoff > len(messages):
                    return "cutoff_out_of_range"
                return ""

            def _mark_event_invalid(self, reason: str) -> None:
                self._record(last_compaction_event_invalid=reason)

            def _apply_event_to_messages(self, messages, event):
                """摘要后重新注入首条用户消息（原始目标），P0 不得被摘要覆盖。

                摘要事件版本变化或游标失效时从权威消息重建，避免沿用与当前
                state 不一致的旧摘要。
                """
                if event is None:
                    return list(messages)
                invalid = self._summary_event_invalid_reason(messages, event)
                if invalid:
                    self._mark_event_invalid(invalid)
                    return list(messages)
                result = base._apply_event_to_messages(messages, event)
                goal = next(
                    (item for item in messages if isinstance(item, HumanMessage)),
                    None,
                )
                if goal is None:
                    return result
                goal_id = getattr(goal, "id", None)
                present = any(
                    (goal_id and getattr(item, "id", None) == goal_id)
                    or item is goal
                    for item in result
                )
                if not present:
                    result.insert(0, goal)
                return result

            def _compute_state_cutoff(self, event, effective_cutoff, messages=None):
                """有效消息列表额外注入了原始目标时，修正状态游标偏移。"""
                result = base._compute_state_cutoff(event, effective_cutoff, messages)
                if event is None or not messages:
                    return result
                goal = next(
                    (item for item in messages if isinstance(item, HumanMessage)),
                    None,
                )
                prior = event.get("cutoff_index")
                if goal is None or not isinstance(prior, int):
                    return result
                cutoff_id = event.get("cutoff_message_id")
                if cutoff_id:
                    for index, item in enumerate(messages):
                        if getattr(item, "id", None) == cutoff_id:
                            prior = index
                            break
                goal_id = getattr(goal, "id", None)
                goal_index = next(
                    (
                        index for index, item in enumerate(messages)
                        if item is goal or (
                            goal_id and getattr(item, "id", None) == goal_id
                        )
                    ),
                    None,
                )
                if goal_index is not None and goal_index < prior:
                    # 有效列表为 [goal, summary, ...state[cutoff:]]，多了一条
                    result = max(0, result - 1)
                return result

            def _partition_messages(self, conversation_messages, cutoff_index):
                """摘要时把原始目标移到保留区，确保首次压缩后仍原样可见。"""
                to_summarize, preserved = base._partition_messages(
                    self, conversation_messages, cutoff_index,
                )
                goal = next(
                    (item for item in conversation_messages
                     if isinstance(item, HumanMessage)),
                    None,
                )
                if goal is None or cutoff_index <= 0:
                    return to_summarize, preserved
                goal_id = getattr(goal, "id", None)
                already = any(
                    (goal_id and getattr(item, "id", None) == goal_id)
                    or item is goal
                    for item in preserved
                )
                if already:
                    return to_summarize, preserved
                to_summarize = [
                    item for item in to_summarize
                    if not (
                        (goal_id and getattr(item, "id", None) == goal_id)
                        or item is goal
                    )
                ]
                return to_summarize, [goal, *preserved]

            @staticmethod
            def _observe_input(snapshot: dict[str, Any]) -> None:
                try:
                    from app.observability import metrics

                    metrics.observe_context_input(
                        int(snapshot.get("estimated_input_tokens") or 0),
                        level=str(snapshot.get("level") or "ok"),
                    )
                except Exception:  # noqa: BLE001
                    pass

            def _record(self, **values: Any) -> None:
                ctx_obj = self._platform_ctx
                if ctx_obj is None:
                    return
                stats = getattr(ctx_obj, "context_stats", None)
                if not isinstance(stats, dict):
                    stats = {}
                    ctx_obj.context_stats = stats
                stats.update(values)

            async def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
                bus = self._platform_bus
                if bus is None:
                    return
                try:
                    await bus.publish(RuntimeEvent(
                        type=event_type,
                        run_id=getattr(self._platform_ctx, "run_id", ""),
                        data=payload,
                    ))
                except Exception:  # noqa: BLE001 事件失败不影响模型调用
                    logger.warning("上下文事件 %s 发布失败", event_type, exc_info=True)

            def _snapshot_request(self, request: ModelRequest) -> dict[str, Any]:
                messages = list(request.messages or [])
                system_tokens = 0
                system = request.system_message
                if isinstance(system, SystemMessage):
                    system_tokens = estimate_text(content_text(system.content))
                elif system is not None:
                    system_tokens = estimate_text(content_text(system))
                tool_tokens = estimate_tools(request.tools or [])
                message_tokens = estimate_messages(messages)
                total = system_tokens + tool_tokens + message_tokens
                return {
                    "messages": len(messages),
                    "system_tokens": system_tokens,
                    "tool_schema_tokens": tool_tokens,
                    "message_tokens": message_tokens,
                    "estimated_input_tokens": total,
                    "level": self._policy.level(total),
                    "input_budget": self._policy.input_budget,
                    "context_length": self._policy.context_length,
                    "model": self._policy.model_name,
                    "tokenizer": self._policy.tokenizer,
                    "estimator": "approx:knowledge.count_tokens",
                }

            # ── 紧急安全裁剪（模型调用前）────────────────────────────

            async def abefore_model(self, state: Any, runtime: Any):
                messages = list((state or {}).get("messages") or [])
                if not messages:
                    return None
                used = estimate_messages(messages)
                if used < self._policy.emergency_tokens:
                    return None
                replacements, stats = trim_emergency_tool_outputs(
                    messages,
                    keep_recent=self._policy.keep_recent_messages,
                    preview_chars=self._policy.tool_preview_chars,
                )
                if not stats["replaced"]:
                    return None
                self._record(
                    emergency_trimmed_messages=stats["replaced"],
                    emergency_freed_tokens=stats["freed_tokens"],
                    last_context_level="emergency",
                )
                await self._emit("context.compacted", {
                    "trigger": "emergency_trim",
                    "reason": "输入估算超过紧急阈值，外置旧工具输出",
                    "before_messages": len(messages),
                    "after_messages": len(messages),
                    "replaced_tool_outputs": stats["replaced"],
                    "freed_tokens": stats["freed_tokens"],
                    "emergency_tokens": self._policy.emergency_tokens,
                    "input_budget": self._policy.input_budget,
                })
                # 只回写被替换的消息（按消息 ID 原位替换），避免重复追加无 ID 消息
                return {"messages": replacements}

            # ── 同步 / 异步 wrap ─────────────────────────────────────

            @staticmethod
            def _apply_replacements(
                messages: list[Any], replacements: list[Any],
            ) -> list[Any]:
                by_id = {
                    getattr(item, "id", None): item for item in replacements
                    if getattr(item, "id", None)
                }
                return [by_id.get(getattr(item, "id", None), item) for item in messages]

            def _safe_trim_request(self, request: ModelRequest):
                """摘要失败时的确定性降级：只外置旧工具输出，绝不删除 P0。"""
                messages = list(request.messages or [])
                replacements, stats = trim_emergency_tool_outputs(
                    messages,
                    keep_recent=self._policy.keep_recent_messages,
                    preview_chars=self._policy.tool_preview_chars,
                )
                if not stats["replaced"]:
                    return None, stats
                return (
                    request.override(messages=self._apply_replacements(
                        messages, replacements,
                    )),
                    stats,
                )

            def wrap_model_call(
                self,
                request: ModelRequest,
                handler: Callable[[ModelRequest], ModelResponse],
            ) -> ModelResponse | ExtendedModelResponse:
                snapshot = self._snapshot_request(request)
                self._record(**{
                    "last_input_tokens": snapshot["estimated_input_tokens"],
                    "last_context_level": snapshot["level"],
                    "last_message_count": snapshot["messages"],
                    "input_budget": snapshot["input_budget"],
                })
                self._observe_input(snapshot)
                source_hash = _messages_hash(request.messages)
                try:
                    result = super().wrap_model_call(request, handler)
                except Exception as exc:  # noqa: BLE001 摘要失败必须可降级
                    self._record(last_compaction_failed=type(exc).__name__)
                    fallback, stats = self._safe_trim_request(request)
                    if fallback is None:
                        raise
                    self._record(
                        compaction_fallback="safe_trim",
                        fallback_replaced_messages=stats["replaced"],
                        fallback_freed_tokens=stats["freed_tokens"],
                    )
                    result = handler(fallback)
                self._after_model_call(snapshot, result, source_hash)
                return result

            async def awrap_model_call(
                self,
                request: ModelRequest,
                handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
            ) -> ModelResponse | ExtendedModelResponse:
                snapshot = self._snapshot_request(request)
                self._record(**{
                    "last_input_tokens": snapshot["estimated_input_tokens"],
                    "last_context_level": snapshot["level"],
                    "last_message_count": snapshot["messages"],
                    "input_budget": snapshot["input_budget"],
                })
                self._observe_input(snapshot)
                await self._emit("context.assembled", snapshot)
                source_hash = _messages_hash(request.messages)
                try:
                    result = await super().awrap_model_call(request, handler)
                except Exception as exc:  # noqa: BLE001
                    self._record(last_compaction_failed=type(exc).__name__)
                    fallback, stats = self._safe_trim_request(request)
                    if fallback is None:
                        # 无法安全压缩（例如 P0 目标本身超预算）：明确失败
                        await self._emit("context.compacted", {
                            "trigger": "summarization",
                            "status": "failed",
                            "error": type(exc).__name__,
                            "before_messages": snapshot.get("messages"),
                            "before_tokens": snapshot.get("estimated_input_tokens"),
                            "input_budget": self._policy.input_budget,
                        })
                        raise
                    self._record(
                        compaction_fallback="safe_trim",
                        fallback_replaced_messages=stats["replaced"],
                        fallback_freed_tokens=stats["freed_tokens"],
                    )
                    await self._emit("context.compacted", {
                        "trigger": "summarization_fallback",
                        "status": "degraded",
                        "error": type(exc).__name__,
                        "reason": "摘要失败，降级为旧工具输出外置（P0 保留）",
                        "before_messages": snapshot.get("messages"),
                        "before_tokens": snapshot.get("estimated_input_tokens"),
                        "replaced_tool_outputs": stats["replaced"],
                        "freed_tokens": stats["freed_tokens"],
                        "input_budget": self._policy.input_budget,
                    })
                    result = await handler(fallback)
                await self._after_model_call_async(snapshot, result, source_hash)
                return result

            def _after_model_call(
                self, before: dict[str, Any], result: Any,
                source_hash: str = "",
            ) -> None:
                event = _summarization_event(result)
                if event is None:
                    return
                event["platform_summary_version"] = SUMMARY_EVENT_VERSION
                stats = {
                    "compactions": int(
                        (getattr(self._platform_ctx, "context_stats", {}) or {})
                        .get("compactions", 0)
                    ) + 1,
                    "last_compaction_cutoff_index": int(
                        event.get("cutoff_index") or 0
                    ),
                    "last_compaction_before_messages": before.get("messages"),
                    "last_compaction_before_tokens": before.get(
                        "estimated_input_tokens"
                    ),
                    "last_summary_file": str(event.get("file_path") or ""),
                    "last_compaction_source_hash": source_hash,
                    "last_summary_hash": _summary_hash(event),
                    "last_summary_tokens": estimate_text(content_text(
                        getattr(event.get("summary_message"), "content", "")
                    )),
                    "last_summary_created_at": datetime.now(timezone.utc).isoformat(),
                    "summary_prompt_version": "deepagents/0.7.34",
                    "summary_model": self._policy.model_name,
                }
                self._record(**stats)
                _safe_schedule_emit(
                    self, "context.compacted", {
                        "trigger": "summarization",
                        **stats,
                        "compaction_count": stats["compactions"],
                    },
                )

            async def _after_model_call_async(
                self, before: dict[str, Any], result: Any,
                source_hash: str = "",
            ) -> None:
                event = _summarization_event(result)
                if event is None:
                    return
                event["platform_summary_version"] = SUMMARY_EVENT_VERSION
                existing = getattr(self._platform_ctx, "context_stats", {}) or {}
                count = int(existing.get("compactions", 0) or 0) + 1
                summary_hash = _summary_hash(event)
                summary_message = event.get("summary_message")
                stats = {
                    "compactions": count,
                    "last_compaction_cutoff_index": int(
                        event.get("cutoff_index") or 0
                    ),
                    "last_compaction_before_messages": before.get("messages"),
                    "last_compaction_before_tokens": before.get(
                        "estimated_input_tokens"
                    ),
                    "last_summary_file": str(event.get("file_path") or ""),
                    # 摘要可追溯：源内容哈希 + 摘要哈希 + Token + Prompt/模型版本
                    "last_compaction_source_hash": source_hash,
                    "last_summary_hash": summary_hash,
                    "last_summary_tokens": estimate_text(content_text(
                        getattr(summary_message, "content", "")
                    )),
                    "last_summary_created_at": datetime.now(timezone.utc).isoformat(),
                    "summary_prompt_version": "deepagents/0.7.34",
                    "summary_model": self._policy.model_name,
                }
                self._record(**stats)
                try:
                    from app.observability import metrics

                    metrics.observe_context_compaction(
                        "summarization",
                        int(before.get("estimated_input_tokens") or 0),
                    )
                except Exception:  # noqa: BLE001
                    pass
                await self._emit("context.compacted", {
                    "trigger": "summarization",
                    "before_messages": before.get("messages"),
                    "before_tokens": before.get("estimated_input_tokens"),
                    "cutoff_index": stats["last_compaction_cutoff_index"],
                    "summary_file": stats["last_summary_file"],
                    "source_hash": source_hash,
                    "summary_hash": summary_hash,
                    "summary_tokens": stats["last_summary_tokens"],
                    "summary_created_at": stats["last_summary_created_at"],
                    "summary_prompt_version": stats["summary_prompt_version"],
                    "compaction_count": count,
                    "input_budget": self._policy.input_budget,
                })

        return _Impl()


def _messages_hash(messages: Iterable[Any]) -> str:
    """压缩源内容指纹：用于审计摘要基于哪一版消息生成。"""
    import hashlib
    import json

    payload = [
        {
            "type": type(item).__name__,
            "id": getattr(item, "id", None),
            "content": content_text(getattr(item, "content", "")),
        }
        for item in messages or []
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:32]


def _summary_hash(event: dict[str, Any]) -> str:
    import hashlib

    message = event.get("summary_message")
    content = getattr(message, "content", "") if message is not None else ""
    return hashlib.sha256(str(content).encode("utf-8")).hexdigest()[:32]


def _summarization_event(result: Any) -> Optional[dict[str, Any]]:
    if isinstance(result, ExtendedModelResponse):
        command = result.command
        update = getattr(command, "update", None) if command is not None else None
        if isinstance(update, dict) and isinstance(
            update.get("_summarization_event"), dict
        ):
            return update["_summarization_event"]
    return None


def _safe_schedule_emit(instance: Any, event_type: str, payload: dict[str, Any]) -> None:
    """同步路径下的事件发布：有运行中的事件循环才调度协程。"""
    import asyncio

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    try:
        loop.create_task(instance._emit(event_type, payload))
    except Exception:  # noqa: BLE001
        pass


def trim_emergency_tool_outputs(
    messages: list[Any],
    *,
    keep_recent: int,
    preview_chars: int,
) -> tuple[list[Any], dict[str, int]]:
    """把旧 ToolMessage 的冗长输出替换为预览（保留工具名与调用 ID）。

    返回 ``(替换后的消息列表, 统计)``；调用方按消息 ID 原位替换即可。
    只处理最近 ``keep_recent`` 条之前的消息；最近消息保持原样，
    确保模型仍能看到当前步骤的真实工具回执。首个用户消息（原始目标）永不裁剪。
    """
    keep_recent = max(1, int(keep_recent))
    preview_chars = max(200, int(preview_chars))
    if len(messages) <= keep_recent:
        return [], {"replaced": 0, "freed_tokens": 0}

    cutoff = len(messages) - keep_recent
    replaced = 0
    freed = 0
    replacements: list[Any] = []
    original_goal_seen = False
    for index, message in enumerate(messages):
        if index >= cutoff:
            continue
        if isinstance(message, HumanMessage) and not original_goal_seen:
            # P0：首个用户消息承载原始目标，永不裁剪/外置
            original_goal_seen = True
            continue
        if not isinstance(message, ToolMessage):
            continue
        text = content_text(message.content)
        if len(text) <= preview_chars * 2:
            continue
        if not getattr(message, "id", None):
            # 无稳定 ID 的消息无法原位替换：交由摘要中间件处理
            continue
        before_tokens = estimate_text(text)
        preview = (
            text[:preview_chars].rstrip()
            + "\n…[工具输出已按上下文预算外置/截断；完整内容见工作区文件或历史记录，"
            "需要时用文件工具二次读取]"
        )
        freed += max(0, before_tokens - estimate_text(preview))
        replaced += 1
        replacements.append(message.model_copy(update={"content": preview}))
    return replacements, {"replaced": replaced, "freed_tokens": freed}


def trim_messages_to_budget(messages: list[Any], *, max_tokens: int) -> list[Any]:
    """按预算从最旧消息开始丢弃（P3），保留首条用户目标与最近消息。"""
    if max_tokens <= 0:
        return list(messages)
    total = estimate_messages(messages)
    if total <= max_tokens:
        return list(messages)
    # 末尾保留，头部从第二条开始丢弃（首条用户消息通常是原始目标）
    keep_head = 1 if messages else 0
    out = list(messages)
    index = keep_head
    while index < len(out) - 1 and estimate_messages(out) > max_tokens:
        out.pop(index)
    return out


def make_ai_summary_message(summary: str) -> AIMessage:
    """构造可注入的摘要消息（供测试与外部工具复用）。"""
    return AIMessage(content=f"[历史摘要]\n{summary}")
