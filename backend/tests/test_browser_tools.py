"""Browser Agent Tools：稳定 Action ID、HITL 拦截、上传/下载、批量限制。"""
from __future__ import annotations

import hashlib
import os
import uuid

import pytest
import pytest_asyncio

from app.core.config import settings
from app.core.database import AsyncSessionLocal, init_db
from app.models.user import User
from app.services.agent_runtime.context import RunScope, RuntimeContext
from app.services.browser import browser_client
from app.services.browser.policy import BrowserUrlPolicy
from app.services.tools import browser_tools
from app.services.tools.result import STATUS_FAILED, STATUS_SUCCEEDED, STATUS_UNKNOWN


async def _make_user(db, name: str) -> User:
    user = User(
        username=f"{name}_{uuid.uuid4().hex[:8]}",
        email=f"{name}_{uuid.uuid4().hex[:8]}@example.com",
        hashed_password="x",
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


@pytest_asyncio.fixture
async def env(monkeypatch):
    await init_db()
    monkeypatch.setattr(settings, "BROWSER_AGENT_ENABLED", True)
    monkeypatch.setattr(browser_client, "browser_available", lambda: True)

    async def _no_dns(self, url: str) -> None:
        return None

    monkeypatch.setattr(BrowserUrlPolicy, "check_navigation", _no_dns)
    actions: list[dict] = []

    async def _create(session_id, *, mode, url, width, height, allowed_origins=None):
        return {"id": session_id, "url": url, "title": "示例页面", "tab_id": "tab_1"}

    async def _get(session_id):
        return {"id": session_id, "tabs": [{"tab_id": "tab_1", "url": "https://example.com",
                                            "title": "示例页面", "active": True}]}

    async def _delete(session_id):
        return None

    async def _snapshot(session_id, *, tab_id: str = ""):
        return {
            "session_id": session_id, "tab_id": "tab_1", "snapshot_id": "snap_1",
            "url": "https://example.com/login", "title": "登录",
            "elements": [
                {"element_id": "e1", "role": "textbox", "name": "Email"},
                {"element_id": "e2", "role": "button", "name": "Sign in"},
                {"element_id": "e9", "role": "button", "name": "删除账号"},
            ],
            "element_count": 3, "text_excerpt": "示例页", "truncated": False,
            "content_kind": "untrusted_web_content",
        }

    async def _search_results(session_id, *, tab_id: str = "", wait_ms: int = 6000):
        return {
            "url": "https://search.example.com/?q=agent+swarm",
            "title": "搜索结果",
            "results": [
                {"title": "Agent Swarm 官方", "url": "https://example.com/agent-swarm",
                 "host": "example.com"},
            ],
        }

    async def _action(session_id, payload):
        actions.append(payload)
        base = {
            "action_id": payload.get("action_id"), "tab_id": payload.get("tab_id") or "tab_1",
            "action": payload.get("action"), "status": "succeeded", "error_type": "",
            "message": "", "duration_ms": 8, "url_before": "https://example.com/login",
            "url_after": "https://example.com/login", "title_after": "登录",
            "navigated": False, "snapshot_valid": True, "needs_snapshot": False,
            "element_state": {},
        }
        if payload.get("element_id") == "e9" and not payload.get("allow_dangerous"):
            base.update(
                status="blocked", error_type="confirmation_required",
                message="高风险动作需要人工确认",
                risk={"dangerous": True, "reasons": ["目标文本包含删除语义"]},
            )
        return base

    async def _tabs(session_id):
        return {"active_tab_id": "tab_1", "tabs": [{"tab_id": "tab_1", "active": True}]}

    async def _tab_action(session_id, payload):
        return {"status": "succeeded", "active_tab_id": payload.get("tab_id") or "tab_1",
                "tabs": [{"tab_id": "tab_1", "active": True}]}

    async def _screenshot(session_id, *, tab_id="", full_page=False):
        return b"\x89PNG\r\n\x1a\nbinary"

    async def _upload(session_id, payload):
        return {
            "action_id": payload.get("action_id"), "tab_id": "tab_1", "action": "upload",
            "status": "succeeded", "message": "已上传", "element_state": {},
        }

    async def _downloads(session_id):
        return {"downloads": [{
            "download_id": "d1", "filename": "report.csv", "size": 5,
            "sha256": hashlib.sha256(b"a,b\n1").hexdigest(), "mime": "text/csv",
            "error": "",
        }]}

    async def _download_bytes(session_id, download_id):
        return b"a,b\n1", {"filename": "report.csv", "mime": "text/csv"}

    monkeypatch.setattr(browser_client, "create_session", _create)
    monkeypatch.setattr(browser_client, "get_session", _get)
    monkeypatch.setattr(browser_client, "delete_session", _delete)
    monkeypatch.setattr(browser_client, "snapshot", _snapshot)
    monkeypatch.setattr(browser_client, "search_results", _search_results)

    async def _web_search(params):
        from app.services.tools.result import ToolResult

        return ToolResult.succeeded(
            "搜索结果",
            metadata={
                "engine": "test",
                "sources": [{
                    "title": "Agent Swarm 官方",
                    "url": "https://example.com/agent-swarm",
                    "desc": "Agent Swarm 资料",
                    "published": "2026-01-01",
                }],
            },
        )

    monkeypatch.setattr("app.services.tools.web_tools.execute_web_search", _web_search)
    monkeypatch.setattr(browser_client, "action", _action)
    monkeypatch.setattr(browser_client, "tabs", _tabs)
    monkeypatch.setattr(browser_client, "tab_action", _tab_action)
    monkeypatch.setattr(browser_client, "screenshot", _screenshot)
    monkeypatch.setattr(browser_client, "upload", _upload)
    monkeypatch.setattr(browser_client, "downloads", _downloads)
    monkeypatch.setattr(browser_client, "download_bytes", _download_bytes)
    return actions


async def _ctx(user_id: int, *, run_id: str = "", session_id: int | None = 7001) -> RuntimeContext:
    return RuntimeContext(
        scope=RunScope(user_id=user_id),
        run_id=run_id or f"run-{uuid.uuid4().hex[:8]}",
        thread_id="thread-browser",
        agent_id=1,
        session_id=session_id,
    )


@pytest.mark.asyncio
async def test_open_creates_run_bound_session_and_returns_snapshot(env):
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "tools_open")
    ctx = await _ctx(user.id)
    result = await browser_tools.browser_open(ctx, {"url": "https://example.com", "_tool_call_id": "c1"})
    assert result.status == STATUS_SUCCEEDED
    assert "snap_1" in result.text
    assert "untrusted_web_content" in result.text


@pytest.mark.asyncio
async def test_browser_search_builds_server_side_search_url(env, monkeypatch):
    """浏览器内搜索由服务端模板生成 URL，模型不能自行猜/复用旧网址。"""
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "tools_search")
    monkeypatch.setattr(
        settings, "BROWSER_SEARCH_URL_TEMPLATE",
        "https://search.example.com/?q={query}",
    )
    ctx = await _ctx(user.id)
    result = await browser_tools.browser_search(
        ctx, {"query": "agent swarm", "_tool_call_id": "c1"},
    )
    assert result.status == STATUS_SUCCEEDED
    assert '"search_query": "agent swarm"' in result.text
    assert '"search_url": "https://search.example.com/?q=agent+swarm"' in result.text
    assert '"search_result_count": 1' in result.text
    assert "https://example.com/agent-swarm" in result.text
    empty = await browser_tools.browser_search(ctx, {"query": "  "})
    assert empty.status == STATUS_FAILED


@pytest.mark.asyncio
async def test_click_uses_stable_action_id_from_tool_call(env):
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "tools_action")
    ctx = await _ctx(user.id, run_id="run-stable")
    await browser_tools.browser_open(ctx, {"url": "https://example.com", "_tool_call_id": "c1"})
    result = await browser_tools.browser_click(ctx, {
        "snapshot_id": "snap_1", "element_id": "e2", "_tool_call_id": "call-xyz",
    })
    assert result.status == STATUS_SUCCEEDED
    expected = "click-" + hashlib.sha256(f"{ctx.run_id}:call-xyz".encode()).hexdigest()[:24]
    assert env[-1]["action_id"] == expected


@pytest.mark.asyncio
async def test_dangerous_click_is_blocked_and_confirm_executes(env):
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "tools_danger")
    ctx = await _ctx(user.id)
    await browser_tools.browser_open(ctx, {"url": "https://example.com", "_tool_call_id": "c1"})
    blocked = await browser_tools.browser_click(ctx, {
        "snapshot_id": "snap_1", "element_id": "e9", "_tool_call_id": "danger-1",
    })
    assert blocked.status == STATUS_FAILED
    assert "browser_confirm_action" in blocked.text
    assert blocked.metadata.get("confirmation_required") is True
    confirmed = await browser_tools.browser_confirm_action(ctx, {})
    assert confirmed.status == STATUS_SUCCEEDED
    assert env[-1].get("allow_dangerous") is True


@pytest.mark.asyncio
async def test_unknown_action_result_is_not_success(env, monkeypatch):
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "tools_unknown")
    ctx = await _ctx(user.id)
    await browser_tools.browser_open(ctx, {"url": "https://example.com", "_tool_call_id": "c1"})

    async def _unknown(session_id, payload):
        return {"action_id": payload.get("action_id"), "status": "unknown",
                "message": "导航超时，结果未确认"}

    monkeypatch.setattr(browser_client, "action", _unknown)
    result = await browser_tools.browser_navigate(ctx, {
        "url": "https://example.com/next", "_tool_call_id": "nav-1",
    })
    assert result.status == STATUS_UNKNOWN


@pytest.mark.asyncio
async def test_batch_rejects_high_risk_actions(env):
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "tools_batch")
    ctx = await _ctx(user.id)
    await browser_tools.browser_open(ctx, {"url": "https://example.com", "_tool_call_id": "c1"})
    result = await browser_tools.browser_batch(ctx, {
        "actions": [{"action": "upload", "element_id": "e1", "snapshot_id": "snap_1"}],
    })
    assert result.status == STATUS_FAILED
    result = await browser_tools.browser_batch(ctx, {
        "actions": [{"action": "click", "element_id": "e1", "snapshot_id": "snap_1",
                     "value": "立即支付"}],
    })
    assert result.status == STATUS_FAILED


@pytest.mark.asyncio
async def test_upload_reads_only_workspace_relative_file(env):
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "tools_upload")
    ctx = await _ctx(user.id)
    await browser_tools.browser_open(ctx, {"url": "https://example.com", "_tool_call_id": "c1"})
    from app.services.agent_runtime.backends import workspace_root

    root = workspace_root(user.id, ctx.agent_id, ctx.session_id)
    os.makedirs(os.path.join(root, "uploads"), exist_ok=True)
    with open(os.path.join(root, "uploads", "a.txt"), "w", encoding="utf-8") as handle:
        handle.write("hello")
    ok = await browser_tools.browser_upload(ctx, {
        "snapshot_id": "snap_1", "element_id": "e1", "path": "uploads/a.txt",
        "_tool_call_id": "up-1",
    })
    assert ok.status == STATUS_SUCCEEDED
    bad = await browser_tools.browser_upload(ctx, {
        "snapshot_id": "snap_1", "element_id": "e1", "path": "../../etc/passwd",
        "_tool_call_id": "up-2",
    })
    assert bad.status == STATUS_FAILED


@pytest.mark.asyncio
async def test_download_saves_artifact_to_workspace(env):
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "tools_download")
    ctx = await _ctx(user.id)
    await browser_tools.browser_open(ctx, {"url": "https://example.com", "_tool_call_id": "c1"})
    result = await browser_tools.browser_download(ctx, {"_tool_call_id": "dl-1"})
    assert result.status == STATUS_SUCCEEDED
    assert "browser-downloads/report.csv" in result.text
    from app.services.agent_runtime.backends import workspace_root

    path = os.path.join(workspace_root(user.id, ctx.agent_id, ctx.session_id),
                        "browser-downloads", "report.csv")
    assert os.path.isfile(path)


@pytest.mark.asyncio
async def test_screenshot_saved_as_artifact(env):
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "tools_shot")
    ctx = await _ctx(user.id)
    await browser_tools.browser_open(ctx, {"url": "https://example.com", "_tool_call_id": "c1"})
    result = await browser_tools.browser_screenshot(ctx, {"full_page": True})
    assert result.status == STATUS_SUCCEEDED
    assert "screenshot-" in result.text



@pytest.mark.asyncio
async def test_control_pause_failure_is_marked_recoverable():
    """用户接管导致的暂停必须标记 control_paused（交还后可继续、不消耗预算）。"""
    from app.services.browser.session_service import BrowserConfirmationRequired

    async def _paused(ctx, params):
        raise BrowserConfirmationRequired("用户正在接管浏览器，Agent 操作已暂停")

    paused = await browser_tools._call(_paused, None, {})
    assert paused.status == STATUS_FAILED
    assert paused.metadata.get("control_paused") is True

    async def _conflict(ctx, params):
        raise browser_client.BrowserServiceError(
            "用户正在接管浏览器，Agent 操作已暂停",
            status_code=409, code="browser_control_conflict",
        )

    conflict = await browser_tools._call(_conflict, None, {})
    assert conflict.status == STATUS_FAILED
    assert conflict.metadata.get("control_paused") is True


def test_browser_ledger_payload_drops_elements_and_stays_valid_json():
    import json

    from app.services.agent_runtime.tools.adapter import _browser_ledger_payload

    elements = [
        {"element_id": f"e{index}", "role": "link", "name": "很长的元素名称" * 20}
        for index in range(120)
    ]
    snapshot = {
        "session_id": "br1", "tab_id": "tab_1", "snapshot_id": "snap_1",
        "url": "https://example.com/article", "title": "示例文章",
        "elements": elements, "text_excerpt": "页面正文" * 1000,
    }
    payload = json.loads(_browser_ledger_payload(json.dumps(snapshot, ensure_ascii=False)))
    assert "elements" not in payload
    assert payload["title"] == "示例文章"
    assert payload["url"] == "https://example.com/article"
    assert payload["text_excerpt"]


def test_browser_ledger_payload_keeps_search_results_when_compact():
    import json

    from app.services.agent_runtime.tools.adapter import _browser_ledger_payload

    snapshot = {
        "url": "https://example.com/result", "title": "结果页",
        "elements": [{"element_id": "e1", "role": "link", "name": "x"}],
        "text_excerpt": "正文",
        "search_results": [
            {"title": f"来源 {index}", "url": f"https://example.com/{index}",
             "snippet": "摘要"}
            for index in range(5)
        ],
    }
    payload = json.loads(_browser_ledger_payload(json.dumps(snapshot, ensure_ascii=False)))
    assert len(payload["search_results"]) == 5
    assert payload["search_results"][0]["url"] == "https://example.com/0"


def test_browser_budget_hint_only_near_deadline(monkeypatch):
    from types import SimpleNamespace

    from app.core.config import settings
    from app.services.agent_runtime.tools.adapter import browser_budget_hint

    monkeypatch.setattr(settings, "BROWSER_TASK_MAX_SECONDS", 240.0)
    monkeypatch.setattr(settings, "BROWSER_TASK_MAX_TOOL_CALLS", 40)
    enabled = {"_browser_budget_applied": True}
    early = SimpleNamespace(elapsed=60.0, tool_calls=3, agent_config=enabled)
    late = SimpleNamespace(elapsed=200.0, tool_calls=3, agent_config=enabled)
    near_tools = SimpleNamespace(elapsed=60.0, tool_calls=37, agent_config=enabled)
    document = SimpleNamespace(elapsed=200.0, tool_calls=37, agent_config={})
    assert "TIME_BUDGET" not in browser_budget_hint("browser_open", "ok", early)
    assert "TOOL_BUDGET" not in browser_budget_hint("browser_open", "ok", early)
    assert "TIME_BUDGET" in browser_budget_hint("browser_open", "ok", late)
    assert "TOOL_BUDGET" in browser_budget_hint("browser_open", "ok", near_tools)
    assert "TIME_BUDGET" not in browser_budget_hint("web_search", "ok", late)
    # 文档/文件交付任务不使用浏览器短预算，不显示预算提示
    assert "TIME_BUDGET" not in browser_budget_hint("browser_open", "ok", document)
    assert "TOOL_BUDGET" not in browser_budget_hint("browser_open", "ok", document)


def test_browser_tool_budget_limits_document_task_research(monkeypatch):
    from types import SimpleNamespace

    from app.services.agent_runtime.tools.adapter import browser_tool_budget_error

    config = {"_browser_tool_call_limit": 2, "_browser_tool_calls_used": 0}
    ctx = SimpleNamespace(agent_config=config)
    assert browser_tool_budget_error(ctx, "browser_search") == ""
    assert browser_tool_budget_error(ctx, "browser_open") == ""
    blocked = browser_tool_budget_error(ctx, "browser_open")
    assert "已达上限" in blocked
    # 非浏览器工具不受该限制
    assert browser_tool_budget_error(ctx, "web_search") == ""
