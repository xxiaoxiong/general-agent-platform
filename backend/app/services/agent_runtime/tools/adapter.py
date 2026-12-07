"""
业务工具桥接：BUILTIN_TOOLS 注册表 -> LangChain StructuredTool。

- 由 tools 注册表的 parameters/required 动态生成 pydantic 参数模型
- 执行前过 ToolPolicy 授权/SSRF/路径/沙箱检查
- 执行经原 ToolExecutor 路由（SYNC/ASYNC/DB/AGENT + 自定义 HTTP）
- 工具生命周期事件写入 run 级 EventBus

Phase 3（FR-05 / P0-03）Tool Execution Ledger 接入：
- InjectedToolCallId 注入稳定 tool_call_id（禁止 args_hash 兼当调用 ID）
- 副作用先登记（prepared）-> 执行（executing）-> 确认（succeeded/failed/unknown）
- 全部账本写入携带 RunExecutionLease 无条件校验执行权（§5.2 A）；
  begin 命中已有记录必须比对 tool_name/args_hash/idempotency_key，
  任何不一致抛 ToolCallIdentityConflict（§5.2 B）
- 崩溃重放治理：succeeded 返回缓存结果；结果未知时按副作用等级决策
  （read_only 重试 / external_idempotent 复用同一幂等键重试 / 其余禁止重放）；
  重入执行（非 prepared 源状态）唯一来源是 replay_action == REPLAY_RETRY
  的副作用等级判定（reentry=True，§5.2 C）
- 账本写入失败/状态迁移被拒必须被 Adapter 感知：抛异常停止 Graph，
  不发布 TOOL_COMPLETED，不降级为普通工具错误（§5.2 D）
- 幂等能力由工具契约显式声明（§6.2 B）：仅声明下游支持幂等去重的工具注入
  Idempotency-Key（run_id + tool_call_id 摘要），重试复用同一键；未声明的
  HTTP POST 按 non_idempotent 处理，结果未知即禁止重放

Phase 5（P0-05）统一 ToolResult（§7.2）：
- executor.execute 结果统一归一化为 ToolResult（str 兜底 succeeded）
- succeeded -> mark_succeeded + TOOL_COMPLETED；
  failed -> mark_failed + TOOL_FAILED（不得伪装成功）；
  unknown -> mark_unknown + TOOL_FAILED（结果未知，禁止重复发起）
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
import uuid
from contextlib import AsyncExitStack
from datetime import datetime
from typing import (
    TYPE_CHECKING, Annotated, Any, Callable, Coroutine, Dict, List, Optional, Type,
)

from langchain_core.tools import InjectedToolCallId, StructuredTool
from langgraph.errors import GraphBubbleUp
from pydantic import BaseModel, Field, create_model

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.services.sandbox.common import SandboxError
from app.services.tools.result import (
    STATUS_FAILED,
    STATUS_SUCCEEDED,
    ToolResult,
    normalize,
)

from ..context import RuntimeContext
from ..events import (
    TOOL_COMPLETED,
    TOOL_FAILED,
    TOOL_STARTED,
    RUN_RETRYING,
    EventBus,
    RuntimeEvent,
    redact_secrets,
)
from ..lifecycle import RunExecutionLease
from ..repositories import PersistenceError, ToolExecutionRepository
from ..repositories.errors import IllegalTransition, RunLeaseLost
from ..source_bindings import DATABASE_TOOLS, read_bound_database
from ..repositories.tool_execution_repository import (
    TOOL_EXEC_NEEDS_RECONCILIATION,
    TOOL_EXEC_PREPARED,
    TOOL_EXEC_SUCCEEDED,
)
from ..telemetry import telemetry
from .classification import (
    CLASS_READ_ONLY,
    REPLAY_BLOCK,
    REPLAY_CACHED,
    RETRY_SAFE,
    SideEffectContract,
    get_side_effect_contract,
    replay_action,
    register_side_effect_contract,
    tool_outcome_class,
)
from .policy import BudgetExceededError, ToolPolicy, ToolPolicyError

if TYPE_CHECKING:  # 延迟导入：避免 tools 包初始化时经 research_tools 形成环
    from app.services.tools import ToolExecutor

# 运行期惰性绑定：tools/__init__ 尚未定义 ToolExecutor 时先留空，首次执行再导入；
# 测试可继续 monkeypatch 本模块的 ToolExecutor。
ToolExecutor: Any = None

_TYPE_MAP: Dict[str, Type] = {
    "string": str,
    "str": str,
    "integer": int,
    "int": int,
    "number": float,
    "float": float,
    "boolean": bool,
    "bool": bool,
    "array": list,
    "object": dict,
}

# 本地确定性错误（未触达外部副作用）-> failed；其余异常对副作用工具按结果未知处理。
# SandboxError 及其子类（配额不足、无权限、项目缺失、启动失败等）都在提交任何
# 外部操作之前被拒绝，属确定性失败；按 unknown 记账会让完成门禁误判为“未核对
# 的外部副作用”，模型也会反复重试同一个注定失败的调用（L1-03 实录）。
_DEFINITIVE_ERRORS = (
    ToolPolicyError, SandboxError,
    TypeError, KeyError, ValueError, LookupError, ArithmeticError,
)

_RESULT_PAYLOAD_LIMIT = 8000

# SSRF 统一入口（§15.2 B）：工具名 -> 网络出口参数名。
# 所有会触达外部网络的目标参数（HTTP url / Webhook url / SMTP host）
# 必须经由 ToolPolicy.check_url 同一策略校验。
_NET_TARGET_PARAMS: Dict[str, tuple] = {
    "http_get": ("url",),
    "http_post": ("url",),
    "http_request": ("url",),
    "fetch_webpage": ("url",),
    "research_read_source": ("url",),
    "webhook_notify": ("webhook_url",),
    "send_email_tool": ("smtp_host",),   # SMTP 目标按 URL 形式过同一策略
    # Browser 初始导航 / 跳转同样过 ToolPolicy URL 检查（域名/内网/Scheme）
    "browser_open": ("url",),
    "browser_navigate": ("url",),
}

# P4-04（AG-06）：进入模型上下文的单次工具输出上限（字符）。
# 超限输出整体卸载到会话工作区（tool-outputs/），上下文只留预览 + 文件路径。
_TOOL_CONTEXT_LIMIT = 8_000
_TOOL_PREVIEW_CHARS = 2_000
# Browser Snapshot 是结构化元素表（受服务端元素数/正文长度双重限制），
# 上限放宽到 20k；普通工具仍为 8k。
_TOOL_CONTEXT_LIMITS = {
    "browser_search": 20_000,
    "browser_open": 20_000,
    "browser_snapshot": 20_000,
    "browser_tabs": 8_000,
}
# 浏览器工具入账本上限：需容纳页面正文 + search_results（来源核验依据）。
# 不能直接截断 JSON 字符串，否则会变成非法 JSON，Claim 核验只能退化读结构噪声。
_BROWSER_LEDGER_LIMIT = 16_000


def _browser_ledger_payload(text: str) -> str:
    """浏览器工具结果 → 账本可核验载荷（去掉 elements，保证 JSON 完整）。

    elements 只服务模型当前这轮动作（已由工具结果返回），长期入账没有价值；
    保留 url / title / text_excerpt / search_results 供引用与 Claim 核验。
    """
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return text[:_RESULT_PAYLOAD_LIMIT]
    if not isinstance(data, dict):
        return text[:_RESULT_PAYLOAD_LIMIT]
    keep = {key: value for key, value in data.items() if key != "elements"}
    if isinstance(keep.get("text_excerpt"), str):
        keep["text_excerpt"] = keep["text_excerpt"][:4000]
    results: List[dict] = []
    if isinstance(keep.get("search_results"), list):
        for item in keep["search_results"][:8]:
            if not isinstance(item, dict):
                continue
            results.append({
                "title": str(item.get("title") or "")[:200],
                "url": str(item.get("url") or "")[:2048],
                "snippet": str(item.get("snippet") or "")[:240],
            })
        keep["search_results"] = results
    encoded = json.dumps(keep, ensure_ascii=False)
    while len(encoded) > _BROWSER_LEDGER_LIMIT and results:
        results.pop()
        keep["search_results"] = results
        encoded = json.dumps(keep, ensure_ascii=False)
    if len(encoded) > _BROWSER_LEDGER_LIMIT:
        keep.pop("search_results", None)
        keep["text_excerpt"] = str(keep.get("text_excerpt") or "")[:3000]
        encoded = json.dumps(keep, ensure_ascii=False)
    return encoded[:_BROWSER_LEDGER_LIMIT]


def limit_for_context(
    text: str,
    *,
    ctx: "RuntimeContext",
    tool_name: str,
    limit: int = _TOOL_CONTEXT_LIMIT,
) -> str:
    """P4-04：大输出受限进上下文（AG-06）。

    - 未超限：原样返回；
    - 超限：完整输出卸载到会话工作区 ``tool-outputs/{tool}-{hash}.txt``
      （用户/Agent/会话隔离），回传预览 + 卸载路径，模型按需用 read_file 读取。
    账本 result_payload 仍存完整文本的脱敏截断（事件侧另有 2000 上限）。
    """
    if len(text) <= limit:
        return text
    try:
        from ..backends import workspace_root

        root = workspace_root(ctx.scope.user_id, ctx.agent_id, ctx.session_id or 0)
        out_dir = os.path.join(root, "tool-outputs")
        os.makedirs(out_dir, exist_ok=True)
        digest = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:16]
        fname = f"{tool_name}-{digest}.txt"
        with open(os.path.join(out_dir, fname), "w", encoding="utf-8") as f:
            f.write(text)
        rel = f"tool-outputs/{fname}"
        preview = text[:_TOOL_PREVIEW_CHARS]
        return (
            f"{preview}\n\n...[输出过长已卸载：共 {len(text)} 字符，"
            f"来源工具 {tool_name}，sha256:{digest}。"
            f"完整内容见工作区文件 {rel}，可用 read_file 读取]"
        )
    except Exception:  # noqa: BLE001 卸载失败不得阻断工具结果交付
        return text[:limit] + f"...[输出已截断，共 {len(text)} 字符]"


async def limit_for_context_async(
    text: str,
    *,
    ctx: "RuntimeContext",
    tool_name: str,
    limit: int = _TOOL_CONTEXT_LIMIT,
) -> str:
    """项目会话把超长工具输出卸载到 Sandbox /workspace，保证 read_file 能读到。"""
    if len(text) <= limit:
        return text
    if not (ctx.project_id and settings.SANDBOX_ENABLED):
        return await asyncio.to_thread(
            limit_for_context, text, ctx=ctx, tool_name=tool_name, limit=limit,
        )
    try:
        from app.services.sandbox import agent_client
        from app.services.sandbox.common import SandboxError
        from app.services.tools.sandbox_tools import resolve_sandbox

        ref = await resolve_sandbox(
            int(ctx.project_id), user_id=ctx.scope.user_id,
            min_role="viewer", wait_seconds=15.0,
            run_id=getattr(ctx, "run_id", None),
        )
        digest = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:16]
        name = f"tool-outputs/{tool_name}-{digest}.txt"
        await agent_client.write_file(ref.sandbox_id, f"/workspace/{name}", text)
        preview = text[:_TOOL_PREVIEW_CHARS]
        return (
            f"{preview}\n\n...[输出过长已卸载：共 {len(text)} 字符，"
            f"来源工具 {tool_name}，sha256:{digest}。"
            f"完整内容见工作区文件 {name}，可用 read_file 读取]"
        )
    except SandboxError:
        # Sandbox 不可用时不把内容写到宿主机会话目录（文件工具读不到），直接截断
        return text[:limit] + f"...[输出已截断，共 {len(text)} 字符]"
    except Exception:  # noqa: BLE001 卸载失败不得阻断工具结果交付
        return text[:limit] + f"...[输出已截断，共 {len(text)} 字符]"


def browser_budget_hint(name: str, text: str, ctx: "RuntimeContext") -> str:
    """浏览器任务接近时间 / 工具预算时提醒模型收口（不设固定搜索次数）。

    预算由整体 `BROWSER_TASK_MAX_SECONDS` / `BROWSER_TASK_MAX_TOOL_CALLS` 决定；
    剩余不足 25%（时间至少 45 秒、工具至少 8 次）时在工具结果末尾追加提醒，
    避免模型一直打开来源、到限时还没有最终回答。
    """
    if not name.startswith("browser_"):
        return text
    # 只有纯浏览器任务套用了 240 秒/40 次预算；文档或文件交付任务按 Run 自身预算，
    # 不能在这里误报“浏览器预算即将耗尽”。
    if not (getattr(ctx, "agent_config", {}) or {}).get("_browser_budget_applied"):
        return text
    notices: list[str] = []
    total = float(getattr(settings, "BROWSER_TASK_MAX_SECONDS", 0) or 0)
    if total > 0:
        deadline = getattr(ctx, "budget_deadline_at", None)
        if deadline is not None:
            try:
                remaining = (deadline - datetime.utcnow()).total_seconds()
            except (TypeError, ValueError):
                remaining = total - float(getattr(ctx, "elapsed", 0.0) or 0.0)
        else:
            remaining = total - float(getattr(ctx, "elapsed", 0.0) or 0.0)
        if 0 < remaining <= max(45.0, total * 0.25):
            notices.append(
                f"[TIME_BUDGET] 本轮浏览器任务剩余约 {int(remaining)} 秒。"
                "请立即停止继续搜索或打开新来源，基于已读取的页面内容给出最终回答；"
                "信息不足的部分如实说明缺口。"
            )
    max_tools = int(getattr(settings, "BROWSER_TASK_MAX_TOOL_CALLS", 0) or 0)
    if max_tools > 0:
        remaining_tools = max_tools - int(getattr(ctx, "tool_calls", 0) or 0)
        if remaining_tools <= max(8, int(max_tools * 0.25)):
            notices.append(
                f"[TOOL_BUDGET] 本轮浏览器任务剩余约 {max(0, remaining_tools)} 次工具调用。"
                "请停止扩展来源，立即整理最终回答；不要继续 browser_search / browser_open。"
            )
    if not notices:
        return text
    return f"{text}\n\n" + "\n".join(notices)


def browser_tool_budget_error(ctx: "RuntimeContext", name: str) -> str:
    """浏览器工具总量限流：文档任务不限制总时长，但研究步骤不能无限开页面。"""
    if not name.startswith("browser_"):
        return ""
    config = getattr(ctx, "agent_config", {}) or {}
    limit = int(config.get("_browser_tool_call_limit") or 0)
    if limit <= 0:
        return ""
    used = int(config.get("_browser_tool_calls_used") or 0)
    if used >= limit:
        return (
            f"本轮浏览器工具调用已达上限（{limit} 次）。请停止 browser_search / browser_open "
            "等浏览器操作，基于已读取的页面与搜索结果整理本步骤结果；不要重复调用。"
        )
    config["_browser_tool_calls_used"] = used + 1
    return ""


class ToolLedgerError(PersistenceError, GraphBubbleUp):
    """工具执行账本持久化失败：中止本次 Run。

    继承 GraphBubbleUp 以穿透 ToolNode 的通用异常吞噬（ToolNode 对
    GraphBubbleUp 一律重新抛出），保证关键持久化失败不会被降级为
    工具错误消息继续带病执行（R-12 / 任务书 §0.7）。
    """


# 确定性本地错误（未触达外部副作用）→ 不重试（重试无意义）
# 账本/执行权/状态机异常 → 不重试（必须由外层感知并中止）
_NO_RETRY_ERRORS = _DEFINITIVE_ERRORS + (PersistenceError, RunLeaseLost, IllegalTransition)


async def execute_with_retry(
    name: str,
    args: Dict[str, Any],
    executor: ToolExecutor,
    *,
    bus: "EventBus",
    run_id: str,
    contract: SideEffectContract,
) -> Any:
    """P4-03：工具瞬态失败按风险策略有限重试（§9 工具失败按风险策略处理）。

    - ``safe_retry``（read_only 无副作用）：瞬态失败（retryable 结果或网络类
      未知异常）有限重试，线性退避；
    - ``idempotent_key`` / ``none``：**运行内不自动重试**——结果未知的写操作
      不盲目重发；idempotent_key 工具的重试走账本重放层（REPLAY_RETRY），
      复用同一幂等键由下游去重（T-05 基线语义）；
    - 确定性本地错误（参数/策略/账本/执行权）不重试，直接上抛；
    - 每次重试发出 ``run.retrying`` 结构化事件（§7.1）。
    """
    import asyncio as _asyncio

    max_retries = max(0, int(getattr(settings, "AGENT_TOOL_MAX_RETRIES", 2)))
    per_call_timeout = max(1.0, float(getattr(settings, "AGENT_TOOL_TIMEOUT_SECONDS", 120.0)))

    async def _call_once() -> Any:
        # P4-05：单次工具执行超时（挂死工具不再拖到整轮 run_timeout）
        return await _asyncio.wait_for(
            executor.execute(name, args, raise_on_error=True),
            timeout=per_call_timeout,
        )

    if contract.retry_policy != RETRY_SAFE or max_retries == 0:
        return await _call_once()

    backoff = max(0.0, float(getattr(settings, "AGENT_TOOL_RETRY_BACKOFF_SECONDS", 0.5)))
    attempt = 0
    while True:
        attempt += 1
        try:
            result = await _call_once()
        except _NO_RETRY_ERRORS:
            raise
        except Exception as e:  # noqa: BLE001 瞬态/未知异常：按策略重试
            if attempt > max_retries:
                raise
            await bus.publish(RuntimeEvent(
                type=RUN_RETRYING, run_id=run_id,
                data={
                    "tool": name, "attempt": attempt, "max_retries": max_retries,
                    "reason": redact_secrets(str(e))[:200],
                },
            ))
            await _asyncio.sleep(backoff * attempt)
            continue

        tr = normalize(result)
        if tr.status == STATUS_FAILED and getattr(tr, "retryable", False) and attempt <= max_retries:
            await bus.publish(RuntimeEvent(
                type=RUN_RETRYING, run_id=run_id,
                data={
                    "tool": name, "attempt": attempt, "max_retries": max_retries,
                    "reason": redact_secrets(tr.error or tr.text)[:200],
                },
            ))
            await _asyncio.sleep(backoff * attempt)
            continue
        return result


def build_args_model(name: str, spec: Dict[str, Any]) -> Type[BaseModel]:
    """由注册表 parameters/required 生成 pydantic v2 参数模型。"""
    params = spec.get("parameters") or {}
    required = set(spec.get("required") or [])
    fields: Dict[str, Any] = {}
    for pname, pspec in params.items():
        pspec = pspec or {}
        ptype = _TYPE_MAP.get(pspec.get("type", "string"), str)
        desc = pspec.get("description", "")
        if pname in required:
            fields[pname] = (ptype, Field(description=desc))
        else:
            default = pspec.get("default")
            fields[pname] = (
                ptype if default is not None else Optional[ptype],
                Field(default=default, description=desc),
            )
    # 稳定工具调用身份：LangGraph ToolNode 运行时注入（对模型 schema 隐藏）
    fields["tool_call_id"] = (
        Annotated[Optional[str], InjectedToolCallId],
        Field(default=None, description="工具调用 ID（运行时注入）"),
    )
    model = create_model(f"{_camel(name)}Args", **fields)
    return model


def _camel(s: str) -> str:
    return "".join(p.title() for p in s.replace("-", "_").split("_"))


def _args_hash(args: Dict[str, Any]) -> str:
    canonical = json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _idempotency_key(run_id: str, tool_call_id: str) -> str:
    """稳定外部幂等键：run_id + tool_call_id 的摘要（重试复用同一键）。"""
    return hashlib.sha256(f"{run_id}:{tool_call_id}".encode("utf-8")).hexdigest()


class ToolAdapterFactory:
    """按运行上下文构造 LangChain 工具集。"""

    def __init__(self, ctx: RuntimeContext, policy: ToolPolicy, bus: EventBus):
        self.ctx = ctx
        self.policy = policy
        self.bus = bus
        # 同工具同参调用计数（重复防护，key = 工具名 + 参数指纹）
        self._same_call_counts: Dict[str, int] = {}
        # 同工具连续失败计数（误用熔断：参数各不相同的连续失败也拦，如拿 calculator 跑 shell）
        self._consecutive_failures: Dict[str, int] = {}
        # 浏览器动作必须串行：模型会并行发起多个 browser_* 调用，同一 Chromium
        # 上下文并发导航会互相打断（Navigation ... interrupted by another navigation），
        # 恢复会话时也会互相覆盖。同一 Run 的浏览器工具统一排队执行。
        self._browser_lock = asyncio.Lock()

    def _event_data(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Work Orchestrator：工具事件携带步骤归属（供步骤级验收与前端归组）。"""
        if self.ctx.work_step_id:
            data = {**data, "work_step_id": self.ctx.work_step_id}
        return data

    def build(self, tool_specs: List[Dict[str, Any]], *, source: Optional[str] = None) -> List[StructuredTool]:
        """构建工具集。``source`` 为子代理名时，工具事件带 subagent 归属标记。"""
        tools: List[StructuredTool] = []
        for spec in tool_specs:
            name = spec["name"]
            if name not in self.policy.allowed_tools:
                continue
            # 幂等能力由工具配置声明（§6.2 B）：spec 携带 side_effect_contract 时
            # 登记契约；未声明的工具按默认 non_idempotent 处理
            contract_cfg = spec.get("side_effect_contract")
            if isinstance(contract_cfg, dict):
                register_side_effect_contract(
                    SideEffectContract(tool_name=name, **contract_cfg)
                )
            tools.append(self._make_tool(spec, source))
        return tools

    def _make_tool(self, spec: Dict[str, Any], source: Optional[str] = None) -> StructuredTool:
        name = spec["name"]
        args_model = build_args_model(name, spec)
        description = spec.get("description") or spec.get("display_name") or name

        async def _coroutine(**kwargs: Any) -> str:
            return await self._execute(name, kwargs, source)

        return StructuredTool(
            name=name,
            description=description,
            args_schema=args_model,
            coroutine=_coroutine,
        )

    async def _execute(self, name: str, args: Dict[str, Any], source: Optional[str] = None) -> str:
        if name.startswith("browser_"):
            async with self._browser_lock:
                return await self._execute_inner(name, args, source)
        return await self._execute_inner(name, args, source)

    async def _execute_inner(
        self, name: str, args: Dict[str, Any], source: Optional[str] = None,
    ) -> str:
        args = dict(args)
        # 稳定调用身份（InjectedToolCallId 运行时注入；直接调用时兜底生成）
        tool_call_id = args.pop("tool_call_id", None) or uuid.uuid4().hex
        idempotency_key = _idempotency_key(self.ctx.run_id, tool_call_id)

        # 同工具同参重复防护（对齐旧引擎 AGENT_MAX_SAME_TOOL_CALLS）：完全相同的
        # (工具, 参数指纹) 超过阈值视为疑似执行死循环，返回明确错误终止该调用，
        # 避免模型复读同一调用直到烧完预算；阈值 <=0 不防护
        max_same = int(getattr(settings, "AGENT_MAX_SAME_TOOL_CALLS", 3))
        if max_same > 0:
            fp = hashlib.sha256(
                json.dumps(args, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
            ).hexdigest()[:16]
            count_key = f"{name}:{fp}"
            self._same_call_counts[count_key] = self._same_call_counts.get(count_key, 0) + 1
            if self._same_call_counts[count_key] > max_same:
                return (
                    f"错误：工具 '{name}' 以完全相同参数已连续调用 "
                    f"{self._same_call_counts[count_key]} 次（上限 {max_same}），"
                    "疑似执行循环，已拒绝本次调用。请改变参数或直接给出最终回答。"
                )

        # 同工具连续失败熔断（防误用死循环，如拿 calculator 执行 shell 脚本）：
        # 参数各不相同的连续失败同样计数；任一次成功即清零
        max_fail = int(getattr(settings, "AGENT_TOOL_MAX_CONSECUTIVE_FAILURES", 6))
        if max_fail > 0 and self._consecutive_failures.get(name, 0) >= max_fail:
            return (
                f"错误：工具 '{name}' 已连续失败 {self._consecutive_failures[name]} 次，"
                f"疑似用法不对（如用 calculator 执行 shell 代码、用错参数格式），已熔断拒绝继续调用。"
                f"请改用正确的工具完成任务，或直接向用户说明此路不通。"
            )

        # 1) 授权 + 策略检查
        try:
            self.policy.check_tool_allowed(name)
            self.policy.check_exec_allowed(name)
            # SSRF 统一入口（§15.2 B）：所有网络出口参数过同一 URL Policy
            # （http/fetch 的 url、webhook 的 webhook_url、SMTP 的 smtp_host）
            for pname in _NET_TARGET_PARAMS.get(name, ()):
                raw = args.get(pname)
                if not raw:
                    continue
                if pname == "smtp_host":
                    # SMTP 目标转 URL 形式走同一策略（allowlist / 内网拦截）
                    host = str(raw).strip()
                    port = args.get("smtp_port")
                    target = f"http://{host}:{port}" if port else f"http://{host}"
                else:
                    target = str(raw)
                try:
                    if name == "browser_open":
                        from app.services.browser.policy import preview_token

                        if preview_token(target):
                            # 平台项目预览地址：由 tool_open 校验 Grant 有效期与项目 ACL，
                            # 并按 preview 模式创建会话；不能走 Agent 公网 URL 策略
                            # （否则 *.localhost / *.preview.internal 会被拒绝）。
                            continue
                    self.policy.check_url(target)
                except ToolPolicyError as exc:
                    if not name.startswith("browser_"):
                        # 其它网络工具保持原语义：策略拒绝终止 Run（webhook/http 等）
                        raise
                    # 浏览器 URL 被策略拒绝属于“本次目标不可用”，不应终止整个 Run：
                    # 模型可以改选搜索结果中的其他公网地址或重新 browser_search。
                    message = (
                        f"错误：目标 URL 被安全策略拒绝：{exc}。"
                        "请改用其他可公开访问的 URL，或使用 browser_search 重新检索；"
                        "不要重复提交同一地址。"
                    )
                    await self.bus.publish(RuntimeEvent(
                        type=TOOL_FAILED,
                        run_id=self.ctx.run_id,
                        data=self._event_data({
                            "tool": name, "tool_call_id": tool_call_id,
                            "error": f"策略拒绝: {exc}",
                        }),
                    ))
                    telemetry.record_tool(
                        self.ctx.to_log_fields(), tool=name, status="rejected", error=str(exc),
                    )
                    return message
            if name in ("write_file", "edit_file", "read_file", "delete_file", "delete"):
                self.policy.check_path(str(args.get("path") or args.get("file_path") or ""))
            if name == "db_query" and args.get("sql"):
                self.policy.check_sql_readonly(str(args["sql"]))
            if name in ("db_count", "db_aggregate") and (self.ctx.db_info or {}).get("bound_database"):
                for field in ("condition", "column", "group_by"):
                    if args.get(field):
                        self.policy.check_sql_readonly(f"SELECT {args[field]}")
        except ToolPolicyError as e:
            await self.bus.publish(RuntimeEvent(
                type=TOOL_FAILED,
                run_id=self.ctx.run_id,
                data=self._event_data(
                    {"tool": name, "tool_call_id": tool_call_id, "error": f"策略拒绝: {e}"}),
            ))
            telemetry.record_tool(
                self.ctx.to_log_fields(), tool=name, status="rejected", error=str(e),
            )
            raise

        if budget_error := browser_tool_budget_error(self.ctx, name):
            await self.bus.publish(RuntimeEvent(
                type=TOOL_FAILED,
                run_id=self.ctx.run_id,
                data=self._event_data({
                    "tool": name, "tool_call_id": tool_call_id, "error": budget_error,
                }),
            ))
            telemetry.record_tool(
                self.ctx.to_log_fields(), tool=name, status="rejected", error=budget_error,
            )
            return budget_error

        # 2) 工具生命周期开始 + 执行预算记账（FR-10.7：预算超限显式终止）
        #    工具输入是执行证据（评测交付物采集来源）：只脱敏不截断（§15.2 E），
        #    持久化统一按事件类型截断，SSE 线缆仍由 LegacyEventAdapter 截断预览
        started_data = {"tool": name, "tool_call_id": tool_call_id, "input": redact_secrets(args)}
        if source:
            # 子代理归属标记：前端据此把工具步骤归入子代理分组展示
            started_data["subagent"] = source
        await self.bus.publish(RuntimeEvent(
            type=TOOL_STARTED,
            run_id=self.ctx.run_id,
            data=self._event_data(started_data),
        ))
        self.ctx.tool_calls += 1
        reason = self.ctx.budget.exhausted_reason(
            self.ctx.steps, self.ctx.tool_calls, self.ctx.model_calls,
            tokens=self.ctx.tokens_generated + self.ctx.input_tokens,
        )
        if reason:
            await self.bus.publish(RuntimeEvent(
                type=TOOL_FAILED,
                run_id=self.ctx.run_id,
                data=self._event_data(
                    {"tool": name, "tool_call_id": tool_call_id, "error": reason}),
            ))
            raise BudgetExceededError(f"执行预算超限: {reason}")

        # 3) 账本登记：prepared（执行权无条件校验 + 调用身份一致性）
        #    同 (run_id, tool_call_id) 已有记录且 tool_name/args_hash/idempotency_key
        #    不一致时抛 ToolCallIdentityConflict 显式中止（§5.2 B）
        started = time.monotonic()
        rec, created = await self._ledger_begin(
            run_id=self.ctx.run_id,
            tool_call_id=tool_call_id,
            tool_name=name,
            args_hash=_args_hash(args),
            args_snapshot=redact_secrets(dict(args)),
            idempotency_key=idempotency_key,
        )

        if not created:
            # 崩溃恢复重放决策（副作用等级判定，classification.py）
            action = replay_action(rec.status, name)
            if action == REPLAY_CACHED:
                return await self._replay_cached(name, rec, started)
            if action == REPLAY_BLOCK:
                # 结果未知/人工核对中：禁止自动重放，转入 needs_reconciliation 供核对
                if rec.status != TOOL_EXEC_NEEDS_RECONCILIATION:
                    await self._ledger_mark(
                        rec.id,
                        "needs_reconciliation",
                        error=f"恢复发现结果未知（{rec.status}），禁止自动重放",
                    )
                return await self._refuse_replay(name, rec, started)
            # REPLAY_RETRY：进入重入执行判定

        # 4) 进入执行态：prepared->executing 是一次性原子翻转（并发唯一执行者）；
        #    executing/failed/unknown 残留重入必须 reentry=True（副作用等级判定，
        #    唯一来源是上面的 replay_action == REPLAY_RETRY 分支，§5.2 C）
        reentry = rec.status != TOOL_EXEC_PREPARED
        if not await self._ledger_mark_executing(rec.id, reentry=reentry):
            # 竞态落败（并发同一 tool_call_id / 状态刚被迁移）：不执行、优雅拒绝
            fresh, _ = await self._ledger_begin(
                run_id=self.ctx.run_id,
                tool_call_id=tool_call_id,
                tool_name=name,
                args_hash=_args_hash(args),
                args_snapshot=redact_secrets(dict(args)),
                idempotency_key=idempotency_key,
            )
            if fresh.status == TOOL_EXEC_SUCCEEDED:
                return await self._replay_cached(name, fresh, started)
            return await self._refuse_replay(name, fresh, started)

        # 5) 外部副作用注入稳定幂等键：仅当工具契约**声明**下游支持幂等去重
        #    （§6.2 B：未声明的 HTTP POST 按 non_idempotent 处理，不注入、不自动重试）；
        #    重试复用同一键（run_id + tool_call_id 摘要），下游按幂等键去重
        contract = get_side_effect_contract(name)
        if contract.downstream_idempotency_supported and contract.idempotency_key_header:
            headers = dict(args.get("headers") or {})
            headers.setdefault(contract.idempotency_key_header, idempotency_key)
            args["headers"] = headers

        # 6) 执行（在非 async 线程池跑 sync handler，不阻塞事件循环）
        #    P4-03：瞬态失败按风险策略有限重试（非幂等 retry_policy=none 不重试）
        #    Browser 工具需要稳定 tool_call_id 对齐 Tool Ledger 的 action_id
        exec_args = dict(args)
        if name.startswith("browser_"):
            exec_args["_tool_call_id"] = tool_call_id
        try:
            async with AsyncExitStack() as stack:
                db_info = self.ctx.db_info or {}
                db = db_info.get("session")
                connection = db_info.get("bound_database")
                if name in DATABASE_TOOLS and connection is not None:
                    db = await stack.enter_async_context(read_bound_database(connection))
                # ToolExecutor 保持 (db, agent_config) 既有构造签名（测试注入 fake
                # executor 兼容）；Run Context 通过属性传入，供 Sandbox 工具使用。
                global ToolExecutor
                if ToolExecutor is None:
                    from app.services.tools import ToolExecutor as _ToolExecutor

                    ToolExecutor = _ToolExecutor
                executor = ToolExecutor(db, self.ctx.agent_config)
                executor.ctx = self.ctx
                result = await execute_with_retry(
                    name, exec_args, executor,
                    bus=self.bus, run_id=self.ctx.run_id,
                    contract=get_side_effect_contract(name),
                )
            tr: ToolResult = normalize(result)
            duration_ms = int((time.monotonic() - started) * 1000)

            if tr.status == STATUS_SUCCEEDED:
                self._consecutive_failures.pop(name, None)  # 成功即清零连续失败计数
                # 远端/本地已确认成功：只有账本确认写入成功后才宣告成功（§5.2 D）
                # §15.2 E：工具输出统一脱敏后再入账本/事件/回传
                text = redact_secrets(tr.text)
                # 结构化来源（如 web_search）必须进入账本证据：正文后的页面摘要会占用
                # result_payload 配额，若只存文本，尾部来源 URL 会被截断，导致引用核对
                # 把真实引用误判为未核对（研究任务被错误返工）。
                payload = (
                    _browser_ledger_payload(text)
                    if name.startswith("browser_")
                    else text[:_RESULT_PAYLOAD_LIMIT]
                )
                source_urls = [
                    str(source.get("url") or "")
                    for source in (tr.metadata.get("sources") or [])
                    if source.get("url")
                ]
                if source_urls:
                    tail = "\n[SOURCE_URLS]\n" + "\n".join(dict.fromkeys(source_urls))
                    payload = payload[:max(0, _RESULT_PAYLOAD_LIMIT - len(tail))] + tail
                await self._ledger_mark(
                    rec.id,
                    "succeeded",
                    result_payload=payload,
                    external_operation_id=tr.external_operation_id,
                )
                event_data = {"tool": name, "tool_call_id": tool_call_id, "output": text[:2000]}
                if source:
                    event_data["subagent"] = source
                if tr.metadata.get("sources"):
                    # 结构化来源（如 web_search）：随事件透传，供前端引用卡片/来源区使用
                    event_data["sources"] = tr.metadata["sources"]
                await self.bus.publish(RuntimeEvent(
                    type=TOOL_COMPLETED,
                    run_id=self.ctx.run_id,
                    data=self._event_data(event_data),
                ))
                telemetry.record_tool(
                    self.ctx.to_log_fields(), tool=name, status="completed",
                    duration_ms=float(duration_ms),
                )
                # P4-04（AG-06）：大输出卸载，上下文只留预览 + 路径
                context_text = await limit_for_context_async(
                    text, ctx=self.ctx, tool_name=name,
                    limit=_TOOL_CONTEXT_LIMITS.get(name, _TOOL_CONTEXT_LIMIT),
                )
                return browser_budget_hint(name, context_text, self.ctx)

            if tr.status == STATUS_FAILED:
                self._consecutive_failures[name] = self._consecutive_failures.get(name, 0) + 1
                if tr.metadata.get("control_paused"):
                    # 用户接管导致的暂停不是有效浏览器操作：归还预算，
                    # 交还后 Agent 仍可继续调研，而不是被接管消耗掉全部额度。
                    config = getattr(self.ctx, "agent_config", {}) or {}
                    used = int(config.get("_browser_tool_calls_used") or 0)
                    config["_browser_tool_calls_used"] = max(0, used - 1)
                # 业务错误不得伪装成功字符串（§7.2 C）：标记 failed 并回传失败文本
                # §15.2 E：错误信息统一脱敏后再入账本/事件/日志
                err_text = redact_secrets(tr.error or tr.text)[:_RESULT_PAYLOAD_LIMIT]
                await self._ledger_mark(rec.id, "failed", error=err_text)
                await self.bus.publish(RuntimeEvent(
                    type=TOOL_FAILED,
                    run_id=self.ctx.run_id,
                    data=self._event_data(
                        {"tool": name, "tool_call_id": tool_call_id, "error": err_text[:500]}),
                ))
                telemetry.record_tool(
                    self.ctx.to_log_fields(), tool=name, status="failed",
                    duration_ms=float(duration_ms), error=err_text[:500],
                )
                return tr.text

            # STATUS_UNKNOWN：无法确认外部操作是否已生效（§7.2 A）
            self._consecutive_failures[name] = self._consecutive_failures.get(name, 0) + 1
            err_text = redact_secrets(tr.error or tr.text)[:_RESULT_PAYLOAD_LIMIT]
            await self._ledger_mark(rec.id, "unknown", error=err_text)
            await self.bus.publish(RuntimeEvent(
                type=TOOL_FAILED,
                run_id=self.ctx.run_id,
                data={"tool": name, "tool_call_id": tool_call_id, "error": err_text[:500]},
            ))
            telemetry.record_tool(
                self.ctx.to_log_fields(), tool=name, status="unknown",
                duration_ms=float(duration_ms), error=err_text[:500],
            )
            return (
                f"工具 {name} 执行结果未知：{err_text[:500]}。"
                "无法确认远端操作是否已生效，禁止重复发起同一操作，需人工核对。"
            )

        except (PersistenceError, RunLeaseLost, IllegalTransition):
            # 账本持久化 / 执行权 / 状态机异常必须被 Adapter 感知（§5.2 D）：
            # 原样冒泡停止 Graph，绝不降级为普通工具错误文本继续带病执行
            raise
        except Exception as e:
            duration_ms = int((time.monotonic() - started) * 1000)
            self._consecutive_failures[name] = self._consecutive_failures.get(name, 0) + 1
            is_definitive = isinstance(e, _DEFINITIVE_ERRORS)
            status = (
                "failed" if is_definitive or tool_outcome_class(name) == CLASS_READ_ONLY else "unknown"
            )
            # §15.2 E：异常文本统一脱敏后再入账本/事件/日志
            err_text = redact_secrets(str(e))[:_RESULT_PAYLOAD_LIMIT]
            # 账本写入失败时 ToolLedgerError 会向上冒泡，不会走到 return
            await self._ledger_mark(rec.id, status, error=err_text)
            await self.bus.publish(RuntimeEvent(
                type=TOOL_FAILED,
                run_id=self.ctx.run_id,
                data={"tool": name, "tool_call_id": tool_call_id, "error": err_text[:500]},
            ))
            telemetry.record_tool(
                self.ctx.to_log_fields(), tool=name, status=status,
                duration_ms=float(duration_ms), error=err_text[:500],
            )
            return f"工具执行错误: {e}"

    async def _replay_cached(self, name: str, rec, started: float) -> str:
        """FR-05：已 succeeded 的调用返回已存结果，不重复执行。"""
        payload = rec.result_payload
        text = payload if isinstance(payload, str) else json.dumps(
            payload, ensure_ascii=False, default=str
        )
        await self.bus.publish(RuntimeEvent(
            type=TOOL_COMPLETED,
            run_id=self.ctx.run_id,
            data=self._event_data(
                {"tool": name, "tool_call_id": getattr(rec, "tool_call_id", "") or "",
                 "output": text[:2000], "replay": "cached"}),
        ))
        telemetry.record_tool(self.ctx.to_log_fields(), tool=name, status="cached", duration_ms=0.0)
        return text

    async def _refuse_replay(self, name: str, rec, started: float) -> str:
        """结果未知/禁止重放：绝不重复发起副作用，交由恢复流程/人工核对。"""
        await self.bus.publish(RuntimeEvent(
            type=TOOL_FAILED,
            run_id=self.ctx.run_id,
            data=self._event_data({
                "tool": name,
                "tool_call_id": getattr(rec, "tool_call_id", "") or "",
                "error": f"结果未知（{rec.status}），阻止自动重放",
            }),
        ))
        telemetry.record_tool(self.ctx.to_log_fields(), tool=name, status="refused", duration_ms=0.0)
        return (
            f"工具 {name} 上次执行结果未知（{rec.status}），"
            f"为避免重复副作用已阻止自动重放，请人工核对后再决定。"
        )

    # ── Ledger bridge（run_id/tool_call_id 稳定身份 + 持久化失败必须被感知）──

    def _execution_lease(self) -> RunExecutionLease:
        """执行权身份（§5.2 A）：Ledger 全部写入的强制校验依据。

        ctx 缺少 worker_id / lease_version 时不得假装拥有执行权，
        直接抛 ToolLedgerError 拒绝写入（不降级为普通工具错误）。
        """
        if not self.ctx.worker_id or not self.ctx.lease_version:
            raise ToolLedgerError(
                f"run {self.ctx.run_id} 缺少执行权身份（worker_id/lease_version），"
                "拒绝 Tool Ledger 写入"
            )
        return RunExecutionLease(
            run_id=self.ctx.run_id,
            worker_id=self.ctx.worker_id,
            lease_version=int(self.ctx.lease_version),
        )

    async def _ledger_op(
        self,
        op: Callable[[Any], Coroutine[Any, Any, Any]],
    ) -> Any:
        """账本操作执行器：执行权校验与条件写入在同一事务内提交。

        持久化失败必须被 Adapter 感知（§5.2 D）：
        - RunLeaseLost / IllegalTransition / ToolCallIdentityConflict 原样抛出
          （均为 GraphBubbleUp，穿透 ToolNode 吞噬，不得降级为普通工具错误）；
        - 其他数据库异常包装为 ToolLedgerError 中止 Graph；
        - 账本未提交不得宣告成功（succeeded 确认写入失败即抛异常）。
        """
        async with AsyncSessionLocal() as s:
            try:
                result = await op(s)
                await s.commit()
                return result
            except (PersistenceError, RunLeaseLost, IllegalTransition):
                raise
            except Exception as e:
                await s.rollback()
                raise ToolLedgerError(f"工具执行账本写入失败: {e}") from e

    async def _ledger_begin(
        self,
        *,
        run_id: str,
        tool_call_id: str,
        tool_name: str,
        args_hash: Optional[str],
        args_snapshot: Optional[Dict[str, Any]],
        idempotency_key: Optional[str],
    ):
        lease = self._execution_lease()

        async def _op(s):
            return await ToolExecutionRepository(s).begin(
                run_id=run_id,
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                args_hash=args_hash,
                args_snapshot=args_snapshot,
                idempotency_key=idempotency_key,
                work_step_id=self.ctx.work_step_id,
                lease=lease,
            )

        return await self._ledger_op(_op)

    async def _ledger_mark_executing(self, exec_id: int, *, reentry: bool = False) -> bool:
        lease = self._execution_lease()

        async def _op(s):
            return await ToolExecutionRepository(s).mark_executing(
                exec_id, lease=lease, reentry=reentry
            )

        return await self._ledger_op(_op)

    async def _ledger_mark(
        self,
        exec_id: int,
        target: str,
        *,
        error: Optional[str] = None,
        result_payload: Optional[Any] = None,
        external_operation_id: Optional[str] = None,
    ) -> bool:
        lease = self._execution_lease()

        async def _op(s):
            repo = ToolExecutionRepository(s)
            if target == "succeeded":
                return await repo.mark_succeeded(
                    exec_id,
                    result_payload=result_payload,
                    external_operation_id=external_operation_id,
                    lease=lease,
                )
            if target == "failed":
                return await repo.mark_failed(exec_id, error=error, lease=lease)
            if target == "unknown":
                return await repo.mark_unknown(exec_id, error=error, lease=lease)
            return await repo.mark_needs_reconciliation(exec_id, error=error, lease=lease)

        return await self._ledger_op(_op)


# tools 包完成初始化后绑定真实 ToolExecutor；若本模块是在环中被导入的，
# 这里会 ImportError，保留 None 由第一次 execute 惰性导入。
try:
    from app.services.tools import ToolExecutor as _ToolExecutor

    ToolExecutor = _ToolExecutor
except ImportError:  # pragma: no cover - 仅循环导入的初始化顺序
    pass
