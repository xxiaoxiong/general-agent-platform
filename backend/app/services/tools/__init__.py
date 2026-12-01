"""
tools 包 - 只保留 LLM 自身无法完成的工具（实时数据 / 精确计算 / 真实 I/O）

  datetime_tools.py  📅 时间日期（datetime_now）
  math_tools.py      🔢 计算数学（calculator）
  network_tools.py   🌐 网络请求（http_get, http_post）
  database_tools.py  🗄️ 数据库  （db_query, db_count, db_aggregate）
  knowledge_tools.py 🔍 知识检索（knowledge_search）
  notify_tools.py    📧 通知推送（send_email_tool, webhook_notify）
  web_tools.py       🔎 网络增强（web_search, fetch_webpage, weather）
  code_tools.py      🐍 代码执行（python_exec）
"""
import json
from typing import Dict, Any, List

from .result import ToolResult, normalize

from app.services.mcp.registry import MCP_TOOL_PREFIX, parse_mcp_tool_name

from . import (
    datetime_tools,
    math_tools,
    network_tools,
    database_tools,
    text_tools,
    knowledge_tools,
    analysis_tools,
    system_tools,
    notify_tools,
    web_tools,
    code_tools,
    sandbox_tools,
    research_tools,
    browser_tools,
)

# ── 汇总所有工具注册表 ────────────────────────────────────────────────────────

# 网络检索工具集（联网检索开关 web_enabled=false 时整体收窄禁用）
WEB_RETRIEVAL_TOOLS = {"web_search", "fetch_webpage", "http_get", "http_request"}

BUILTIN_TOOLS: List[Dict[str, Any]] = (
    datetime_tools.TOOLS
    + math_tools.TOOLS
    + network_tools.TOOLS
    + database_tools.TOOLS
    + text_tools.TOOLS
    + knowledge_tools.TOOLS
    + analysis_tools.TOOLS
    + system_tools.TOOLS
    + notify_tools.TOOLS
    + web_tools.TOOLS
    + code_tools.TOOLS
)

# Workspace Sandbox 工具（仅在 SANDBOX_ENABLED 且会话绑定项目时注入）
SANDBOX_TOOLS: List[Dict[str, Any]] = sandbox_tools.TOOLS
SANDBOX_TOOL_NAMES = sandbox_tools.SANDBOX_TOOL_NAMES

# Deep Research 工具（仅在目标模式研究类任务中注入）
RESEARCH_TOOLS: List[Dict[str, Any]] = research_tools.TOOLS
RESEARCH_TOOL_NAMES = research_tools.RESEARCH_TOOL_NAMES

# Browser Automation 工具（仅在用户显式开启 / 能力包授权时注入）
BROWSER_TOOLS: List[Dict[str, Any]] = browser_tools.TOOLS
BROWSER_TOOL_NAMES = browser_tools.BROWSER_TOOL_NAMES

# ── 工具路由表 ────────────────────────────────────────────────────────────────
# 按调用签名分类（handler 返回 str | ToolResult，execute 边界统一归一化）：
#   SYNC    : handler(params) -> str | ToolResult
#   ASYNC   : async handler(params) -> str | ToolResult
#   DB      : async handler(db, params) -> str | ToolResult
#   AGENT   : async handler(db, agent_config, params) -> str | ToolResult

_SYNC_HANDLERS: Dict[str, Any] = {
    **datetime_tools.HANDLERS,
    **math_tools.HANDLERS,
    **code_tools.HANDLERS,
}

_ASYNC_HANDLERS: Dict[str, Any] = {
    **network_tools.HANDLERS,
    **notify_tools.HANDLERS,
    **web_tools.HANDLERS,
}

_DB_HANDLERS: Dict[str, Any] = {
    **database_tools.HANDLERS,
}

_AGENT_HANDLERS: Dict[str, Any] = {
    **knowledge_tools.HANDLERS,
}

# 需要 Run Context 的工具（Workspace Sandbox / Browser）：handler(ctx, params)
_CONTEXT_HANDLERS: Dict[str, Any] = {
    **sandbox_tools.HANDLERS,
    **browser_tools.HANDLERS,
}


class ToolExecutor:
    """统一工具执行器，自动路由到对应分类模块"""

    def __init__(self, db, agent_config: dict, ctx=None):
        self.db           = db
        self.agent_config = agent_config
        self.ctx          = ctx

    async def execute(
        self, tool_name: str, tool_input: dict, *, raise_on_error: bool = False
    ) -> ToolResult:
        """执行工具并做统一结果归一化（P0-05 §7.2 A / §7.3）。

        - handler 返回 str 时归一化为 succeeded；返回 ToolResult 时原样透传；
        - 未知工具 -> failed；
        - ``raise_on_error=True`` 时异常向上抛（运行时工具账本据异常类型
          区分 failed / unknown）；否则归一化为 ToolResult.failed。
        """
        try:
            if tool_name in _SYNC_HANDLERS:
                return normalize(_SYNC_HANDLERS[tool_name](tool_input))

            if tool_name in _ASYNC_HANDLERS:
                return normalize(await _ASYNC_HANDLERS[tool_name](tool_input))

            if tool_name in _DB_HANDLERS:
                return normalize(await _DB_HANDLERS[tool_name](self.db, tool_input))

            # 知识检索：需要 Run Context 复核用户 ACL（撤销授权立即生效）
            if tool_name == "knowledge_search":
                from .knowledge_tools import execute_knowledge_search

                return normalize(await execute_knowledge_search(
                    self.db, self.agent_config, tool_input, ctx=self.ctx,
                ))

            if tool_name in _AGENT_HANDLERS:
                return normalize(
                    await _AGENT_HANDLERS[tool_name](self.db, self.agent_config, tool_input)
                )

            # Run Context 工具（Workspace Sandbox）：需要 Run 身份与项目作用域
            if tool_name in _CONTEXT_HANDLERS:
                if self.ctx is None:
                    return ToolResult.failed(
                        f"工具 '{tool_name}' 需要 Run 上下文，当前执行环境不支持"
                    )
                return normalize(await _CONTEXT_HANDLERS[tool_name](self.ctx, tool_input))

            # 历史会话检索（Conversation Memory）：需要 Run 身份，ACL 由服务端重算。
            if tool_name in {"search_conversation_history", "get_conversation_source"}:
                if self.ctx is None:
                    return ToolResult.failed(
                        f"工具 '{tool_name}' 需要 Run 上下文，当前执行环境不支持"
                    )
                from app.services.conversation_memory.tools import HANDLERS as HISTORY_HANDLERS

                return normalize(await HISTORY_HANDLERS[tool_name](self.ctx, tool_input))

            # 深度研究工具：研究计划由当前 Run 服务端解析，模型不能指定其他研究范围
            if tool_name.startswith("research_"):
                if self.ctx is None:
                    return ToolResult.failed(
                        f"工具 '{tool_name}' 需要 Run 上下文，当前执行环境不支持"
                    )
                from .research_tools import HANDLERS as RESEARCH_HANDLERS

                handler = RESEARCH_HANDLERS.get(tool_name)
                if handler is None:
                    return ToolResult.failed(f"错误：未知研究工具 '{tool_name}'")
                return normalize(await handler(self.ctx, tool_input))

            # 团队协作工具（Leader/Member）：身份与团队作用域由 team_context 服务端注入
            if tool_name.startswith("team_"):
                if self.ctx is None or not getattr(self.ctx, "team_context", None):
                    return ToolResult.failed(
                        f"工具 '{tool_name}' 仅团队 Leader/Member 执行上下文可用"
                    )
                from app.services.agent_runtime.team.tools.team_tools import HANDLERS as TEAM_HANDLERS

                handler = TEAM_HANDLERS.get(tool_name)
                if handler is None:
                    return ToolResult.failed(f"错误：未知团队工具 '{tool_name}'")
                return normalize(await handler(self.ctx, tool_input))

            # MCP 工具（mcp__<server>__<tool>）：外部 MCP 服务调用
            if tool_name.startswith(MCP_TOOL_PREFIX):
                return await self._mcp_tool(tool_name, tool_input)

            # 自定义 HTTP 工具
            custom = next(
                (t for t in self.agent_config.get("custom_tools", []) if t["name"] == tool_name),
                None,
            )
            if custom:
                return await self._custom_http_tool(custom, tool_input)

            return ToolResult.failed(f"错误：未知工具 '{tool_name}'")

        except Exception as e:
            if raise_on_error:
                # 运行时工具账本需要真实异常区分 failed / unknown，向上抛出
                raise
            return ToolResult.failed(f"工具执行错误: {e}")

    async def _custom_http_tool(self, tool_config: dict, params: dict) -> ToolResult:
        """自定义 HTTP 工具：非 2xx 一律 failed（§7.2 C，不得把错误码当成功）。"""
        import httpx
        url    = tool_config.get("url", "")
        method = tool_config.get("method", "GET").upper()
        for k, v in params.items():
            url = url.replace(f"{{{k}}}", str(v))
        from app.core.config import settings as _settings
        async with httpx.AsyncClient(
            timeout=15, verify=(_settings.AGENT_CA_BUNDLE or _settings.AGENT_TLS_VERIFY),
            proxy=(_settings.AGENT_EGRESS_PROXY or None),
        ) as client:
            resp = await client.get(url) if method == "GET" else await client.post(url, json=params)
        try:
            body = json.dumps(resp.json(), ensure_ascii=False)[:2000]
        except Exception:
            body = resp.text[:2000]
        if not (200 <= resp.status_code < 300):
            return ToolResult.failed(
                f"HTTP {resp.status_code} {method} {url}\n{body}",
                retryable=resp.status_code >= 500,
            )
        return ToolResult.succeeded(body)

    async def _mcp_tool(self, tool_name: str, params: dict) -> ToolResult:
        """MCP 工具执行：按运行时映射调用外部 MCP 服务（未绑定/未授权即拒绝）。

        连接映射由服务端装配期写入 ``agent_config["mcp_runtime"]``（见
        app/services/mcp/registry.load_mcp_runtime）；fail-closed——映射缺失
        一律拒绝，不得回退到任意默认连接。
        """
        from app.services.mcp.client import (
            McpClientError,
            McpConnectionConfig,
            call_tool,
        )

        parsed = parse_mcp_tool_name(tool_name)
        if not parsed:
            return ToolResult.failed(f"错误：非法 MCP 工具名 '{tool_name}'")
        server_name, tool = parsed
        runtime = (self.agent_config.get("mcp_runtime") or {}).get(server_name)
        if not runtime:
            return ToolResult.failed(
                f"错误：MCP 工具 '{tool_name}' 未绑定/未授权给当前 Agent（fail-closed 拒绝）"
            )
        cfg = McpConnectionConfig(**(runtime.get("connection") or {}))
        try:
            result = await call_tool(cfg, tool, params)
        except McpClientError as e:
            return ToolResult.failed(f"MCP 工具 '{tool_name}' 调用失败: {e}")
        if result.is_error:
            return ToolResult.failed(f"MCP 工具 '{tool_name}' 远端返回错误: {result.text}")
        return ToolResult.succeeded(result.text)


def get_tool_by_name(name: str) -> Dict | None:
    """按名查找工具定义：内置 + Sandbox + Research + Browser（子代理同口径）。"""
    for registry in (BUILTIN_TOOLS, SANDBOX_TOOLS, RESEARCH_TOOLS, BROWSER_TOOLS):
        spec = next((t for t in registry if t["name"] == name), None)
        if spec is not None:
            return spec
    return None
