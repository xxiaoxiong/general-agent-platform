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

    async def _create(session_id, *, mode, url, width, height, allowed_origins=None,
                      persistent=False, ttl_seconds=0):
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

    async def _console_entries(session_id, *, tab_id: str = "", limit: int = 100):
        return {
            "session_id": session_id, "tab_id": tab_id or "tab_1",
            "total": 1, "error_count": 1,
            "entries": [{
                "seq": 1, "tab_id": "tab_1", "kind": "pageerror", "level": "error",
                "text": "Uncaught SyntaxError: Unexpected token '<'", "at": 0,
            }],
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
    monkeypatch.setattr(browser_client, "console_entries", _console_entries)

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
async def test_browser_console_surfaces_page_errors(env):
    """点击无反应时必须能读控制台错误（L1-03：script.js 语法错误）。"""
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "tools_console")
    ctx = await _ctx(user.id)
    await browser_tools.browser_open(ctx, {"url": "https://example.com", "_tool_call_id": "c1"})
    result = await browser_tools.browser_console(ctx, {"_tool_call_id": "c2"})
    assert result.status == STATUS_SUCCEEDED
    assert "SyntaxError" in result.text
    assert '"error_count": 1' in result.text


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


def test_compact_snapshot_keeps_layout_metrics():
    """Snapshot 必须保留视口与布局尺寸，供响应式/横向溢出验收。"""
    from app.services.browser.session_service import _compact_snapshot

    result = _compact_snapshot({
        "session_id": "s1", "tab_id": "tab_1", "snapshot_id": "snap_1",
        "url": "http://example/", "title": "示例", "elements": [], "element_count": 0,
        "text_excerpt": "", "truncated": False,
        "content_kind": "untrusted_web_content",
        "viewport": {"width": 390, "height": 844, "dpr": 1.5},
        "layout": {"scroll_width": 390, "client_width": 390,
                   "scroll_height": 2000, "client_height": 844,
                   "horizontal_overflow": False},
    })
    assert result["viewport"]["width"] == 390
    assert result["viewport"]["dpr"] == 1.5
    assert result["layout"]["horizontal_overflow"] is False


def test_continuation_message_inherits_browser_requirement():
    """“继续完成刚才的任务”必须继承原任务的内置浏览器验收要求。"""
    from app.services.agent_runtime.service.stream import _CONTINUE_ONLY

    assert _CONTINUE_ONLY.fullmatch("继续完成刚才的任务")
    assert _CONTINUE_ONLY.fullmatch("继续")
    assert not _CONTINUE_ONLY.fullmatch("继续实现一个登录页面并验证")


def test_preview_session_must_be_app_page():
    """目录列表/空白标题不能算作真实应用验收页面。"""
    from app.services.agent_runtime.completion import _preview_session_usable

    assert _preview_session_usable("ready", "多步骤表单", "http://x.preview.internal:8081/")
    assert not _preview_session_usable(
        "ready", "Directory listing for /", "http://x.preview.internal:8081/")
    assert not _preview_session_usable("ready", "Index of /app", "http://x/")
    assert not _preview_session_usable("failed", "多步骤表单", "http://x/")
    assert not _preview_session_usable("ready", "", "http://x/")


def test_browser_console_records_errors_and_bounds():
    """Manager 控制台日志：记录 console/pageerror，错误计数与上限裁剪。"""
    from types import SimpleNamespace

    from app.browser_service.manager import BrowserManager

    manager = BrowserManager()
    session = SimpleNamespace(
        closed=False, id="br-console", active_tab_id="tab_1",
        console_log=[], console_seq=0, network_log=[], network_seq=0,
    )
    manager._record_console(
        session, "tab_1",
        SimpleNamespace(
            text="Uncaught SyntaxError: Unexpected token '<'", type="error",
            location=SimpleNamespace(url="http://x/app.js", line_number=10,
                                     column_number=2),
        ),
    )
    manager._record_console(session, "tab_1", ValueError("boom"), error=True)
    manager._record_console(
        session, "tab_2", SimpleNamespace(text="hello", type="log"),
    )
    manager._record_network(
        session, "tab_1",
        SimpleNamespace(url="http://api/expenses", method="GET",
                        failure=lambda: "net::ERR_BLOCKED_BY_CLIENT"),
    )
    data = manager.console(session)
    assert data["total"] == 3 and data["error_count"] == 2
    assert "SyntaxError" in data["entries"][0]["text"]
    assert data["entries"][0]["location"]["url"] == "http://x/app.js"
    assert data["failed_request_count"] == 1
    assert data["failed_requests"][0]["url"] == "http://api/expenses"
    only_tab = manager.console(session, tab_id="tab_2")
    assert only_tab["total"] == 1 and only_tab["entries"][0]["text"] == "hello"
    for index in range(400):
        manager._record_console(
            session, "tab_1", SimpleNamespace(text=f"m{index}", type="log"),
        )
    assert len(session.console_log) == 300


def test_click_risk_only_submit_buttons_inside_form():
    """非表单内的 <button>（el.type 默认 submit）不能按提交按钮强制确认。"""
    from app.browser_service.manager import _click_risk_reasons

    assert _click_risk_reasons(
        {"tag": "button", "type": "submit", "has_form": False}
    ) == []
    assert _click_risk_reasons(
        {"tag": "button", "type": "submit", "has_form": True}
    ) == ["目标为表单提交按钮", "按钮可能提交表单"]
    assert _click_risk_reasons(
        {"tag": "button", "type": "button", "has_form": True}
    ) == []


def test_browser_dialog_auto_accepted_and_recorded():
    """原生 confirm/alert 必须被自动接受并记录，否则页面删除/确认逻辑不执行。"""
    import asyncio
    from types import SimpleNamespace

    from app.browser_service.manager import BrowserManager

    manager = BrowserManager()
    session = SimpleNamespace(
        closed=False, id="br-dialog", active_tab_id="tab_1",
        console_log=[], console_seq=0, network_log=[], network_seq=0,
        dialog_log=[], dialog_seq=0, dialog_responses=[],
    )
    accepted: list[str] = []

    class _Dialog:
        type = "confirm"
        message = "确定要删除这条记录吗？"

        async def accept(self) -> None:
            accepted.append(self.message)

    asyncio.run(manager._handle_dialog(session, "tab_1", _Dialog()))
    assert accepted == ["确定要删除这条记录吗？"]
    data = manager.console(session)
    assert data["dialog_count"] == 1
    assert data["dialogs"][0]["type"] == "confirm"
    assert data["dialogs"][0]["accepted"] is True


def test_browser_dialog_prompt_response_and_dismiss():
    """预置 prompt 文本/取消必须只作用于下一次弹窗，并记录实际响应。"""
    import asyncio
    from types import SimpleNamespace

    from app.browser_service.manager import BrowserManager

    manager = BrowserManager()
    session = SimpleNamespace(
        closed=False, id="br-dialog-2", active_tab_id="tab_1",
        console_log=[], console_seq=0, network_log=[], network_seq=0,
        dialog_log=[], dialog_seq=0, dialog_responses=[],
    )
    accepted: list[str] = []
    dismissed: list[str] = []

    class _Dialog:
        def __init__(self, kind: str, message: str) -> None:
            self.type = kind
            self.message = message

        async def accept(self, text: str = "") -> None:
            accepted.append(text)

        async def dismiss(self) -> None:
            dismissed.append(self.message)

    queued = manager.queue_dialog_response(
        session, action="accept", prompt_text="买牛奶和面包",
    )
    assert queued["queued"] == 1
    asyncio.run(manager._handle_dialog(
        session, "tab_1", _Dialog("prompt", "编辑待办"),
    ))
    assert accepted == ["买牛奶和面包"]
    assert session.dialog_responses == []

    manager.queue_dialog_response(session, action="dismiss")
    asyncio.run(manager._handle_dialog(
        session, "tab_1", _Dialog("confirm", "确定删除？"),
    ))
    assert dismissed == ["确定删除？"]
    data = manager.console(session)
    assert data["dialogs"][0]["prompt_text"] == "买牛奶和面包"
    assert data["dialogs"][1]["accepted"] is False


def test_browser_verification_requires_preview_and_action():
    """仅有 HTTP 200 / 代码检查 / 无页面变化的点击不能算浏览器验收通过。"""
    from app.services.agent_runtime.completion import (
        _browser_state_changed, _browser_verification_gap,
    )

    assert _browser_verification_gap(True, True, True) == ""
    assert "没有可用的项目浏览器会话" in _browser_verification_gap(False, True, True)
    assert "没有成功的页面操作" in _browser_verification_gap(True, False, True)
    assert "没有任何可观察变化" in _browser_verification_gap(True, True, False)
    assert "没有任何可见文本" in _browser_verification_gap(True, True, True, blank_final=True)
    assert _browser_state_changed(["第 1 步", "第 1 步"]) is False
    assert _browser_state_changed(["第 1 步", "第 2 步"]) is True
    assert _browser_state_changed(["第 1 步", "第 2 步", ""]) is False
    assert _browser_state_changed(["第 1 步", "第 2 步", "第 2 步"]) is True
    assert _browser_state_changed([]) is False


def test_browser_tool_limit_only_for_pure_browser_tasks():
    """项目会话的浏览器验收不受 40 次浏览器工具上限约束。"""
    from app.services.agent_runtime.service.stream import _browser_tool_limit_applies

    assert _browser_tool_limit_applies({"_browser_required": True}) is True
    assert _browser_tool_limit_applies(
        {"_browser_required": True, "_project_id": 3}) is False
    assert _browser_tool_limit_applies({"_project_id": 3}) is False


def test_browser_project_session_keeps_sandbox_files(monkeypatch):
    """项目会话要求内置浏览器验收时，文件工具仍必须落到 Sandbox /workspace。

    L1-03 实录：退回 StateBackend 后 write_file 报 “Updated file”，但沙箱目录
    为空，http.server 只能返回 Directory listing，文件工具与命令工具分叉。
    """
    from types import SimpleNamespace

    from app.core.config import settings
    from app.services.agent_runtime.factory import uses_sandbox_files

    monkeypatch.setattr(settings, "SANDBOX_ENABLED", True)
    project_ctx = SimpleNamespace(
        project_id=35, agent_config={"_browser_required": True},
    )
    assert uses_sandbox_files(project_ctx) is True
    plain_ctx = SimpleNamespace(project_id=None, agent_config={"_browser_required": True})
    assert uses_sandbox_files(plain_ctx) is False
    monkeypatch.setattr(settings, "SANDBOX_ENABLED", False)
    assert uses_sandbox_files(project_ctx) is False


def test_work_plan_task_is_not_capped_by_browser_budget():
    """带 WorkPlan 的工程任务不能被纯浏览器 240 秒总时限截断。"""
    from app.services.agent_runtime.service.stream import _browser_budget_applies

    config = {"_browser_required": True}
    work_plan = {"work_plan": {"plan": {"steps": [
        {"id": "impl", "executor_profile": "coding"},
        {"id": "verify", "executor_profile": "browser_automation"},
    ]}}}
    assert _browser_budget_applies(config, work_plan, False) is False
    assert _browser_budget_applies(config, {}, False) is True
    assert _browser_budget_applies({**config, "_project_id": 3}, {}, False) is False
    assert _browser_budget_applies(config, work_plan, True) is False
    assert _browser_budget_applies(
        {"_browser_required": True, "_deliverable": {"format": "zip"}}, work_plan, False,
    ) is False
    assert _browser_budget_applies({}, work_plan, False) is False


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


async def _preview_fixture(db, user, *, name: str = "预览项目"):
    """构造真实 Preview Grant（Sandbox 就绪 + 服务运行中）。"""
    from app.models.sandbox import (
        PreviewGrant, Project, SandboxInstance, Workspace, WorkspaceService,
    )
    from app.services.sandbox.common import new_id, new_token, sha256_text

    project = Project(name=name, owner_id=user.id)
    db.add(project)
    await db.flush()
    workspace = Workspace(
        project_id=project.id, owner_user_id=user.id,
        volume_id=f"vol-{uuid.uuid4().hex}", status="ready",
    )
    db.add(workspace)
    await db.flush()
    sandbox = SandboxInstance(
        workspace_id=workspace.id, generation=1, observed_state="ready",
        container_name=f"sbx-{uuid.uuid4().hex[:10]}",
    )
    db.add(sandbox)
    await db.flush()
    service = WorkspaceService(
        workspace_id=workspace.id, sandbox_id=sandbox.id, name="web",
        command="python -m http.server 3000", port=3000,
        desired_state="running", observed_state="running",
    )
    db.add(service)
    await db.flush()
    token = new_token(24).lower()
    grant = PreviewGrant(
        id=new_id(), workspace_id=workspace.id, sandbox_id=sandbox.id,
        service_id=service.id, port=3000, token_hash=sha256_text(token),
        created_by_user_id=user.id,
    )
    db.add(grant)
    await db.commit()
    return project, workspace, token


async def _cleanup_preview(db, workspace_ids: list[int], project_ids: list[int]) -> None:
    from sqlalchemy import delete

    from app.models.sandbox import (
        PreviewGrant, Project, SandboxInstance, Workspace, WorkspaceService,
    )

    if workspace_ids:
        await db.execute(delete(PreviewGrant).where(
            PreviewGrant.workspace_id.in_(workspace_ids)))
        await db.execute(delete(WorkspaceService).where(
            WorkspaceService.workspace_id.in_(workspace_ids)))
        await db.execute(delete(SandboxInstance).where(
            SandboxInstance.workspace_id.in_(workspace_ids)))
        await db.execute(delete(Workspace).where(Workspace.id.in_(workspace_ids)))
    if project_ids:
        await db.execute(delete(Project).where(Project.id.in_(project_ids)))
    await db.commit()


@pytest.mark.asyncio
async def test_open_preview_url_uses_preview_mode_and_internal_target(env, monkeypatch):
    """项目预览地址必须切到同容器 local 会话并翻译为受权 Origin。"""
    monkeypatch.setattr(settings, "SANDBOX_ENABLED", True)
    monkeypatch.setattr(settings, "COMPUTER_RUNTIME_ENABLED", True)
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "tools_preview")
        project, _workspace, token = await _preview_fixture(db, user)
    created: dict = {}

    async def _create(session_id, *, mode, url, width, height, allowed_origins=None,
                      persistent=False, ttl_seconds=0):
        created.update({"mode": mode, "url": url, "allowed_origins": allowed_origins})
        return {"id": session_id, "url": url, "title": "预览页面", "tab_id": "tab_1"}

    monkeypatch.setattr(browser_client, "create_session", _create)
    ctx = await _ctx(user.id, run_id=f"run-{uuid.uuid4().hex[:10]}")
    ctx.project_id = project.id
    result = await browser_tools.browser_open(ctx, {
        "url": f"http://{token}.localhost:8081/todos?filter=open",
        "_tool_call_id": "c1",
    })
    assert result.status == STATUS_SUCCEEDED, result.text
    # 统一 Computer：浏览器在同一 Sandbox 内直接访问项目服务端口
    assert created["mode"] == "local"
    assert created["url"].startswith("http://127.0.0.1:")
    assert created["url"].endswith("/todos?filter=open")
    assert created["allowed_origins"]
    async with AsyncSessionLocal() as db:
        await _cleanup_preview(db, [_workspace.id], [project.id])


@pytest.mark.asyncio
async def test_preview_viewport_change_resizes_existing_session(env, monkeypatch):
    """复用 preview 会话时 viewport 参数必须真实调整视口（移动端验收）。"""
    monkeypatch.setattr(settings, "SANDBOX_ENABLED", True)
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "tools_preview_viewport")
        project, _workspace, token = await _preview_fixture(db, user)
    resized: dict = {}

    async def _resize(session_id, *, width, height):
        resized.update({"id": session_id, "width": width, "height": height})
        return {"id": session_id, "viewport": {"width": width, "height": height}}

    monkeypatch.setattr(browser_client, "resize_session", _resize)
    ctx = await _ctx(user.id, run_id=f"run-{uuid.uuid4().hex[:10]}")
    ctx.project_id = project.id
    url = f"http://{token}.localhost:8081/"
    first = await browser_tools.browser_open(ctx, {"url": url, "_tool_call_id": "c1"})
    assert first.status == STATUS_SUCCEEDED, first.text
    second = await browser_tools.browser_open(ctx, {
        "url": url, "viewport_width": 390, "viewport_height": 844,
        "_tool_call_id": "c2",
    })
    assert second.status == STATUS_SUCCEEDED, second.text
    assert resized["width"] == 390
    assert resized["height"] == 844
    async with AsyncSessionLocal() as db:
        await _cleanup_preview(db, [_workspace.id], [project.id])


@pytest.mark.asyncio
async def test_preview_url_from_other_project_is_rejected(env, monkeypatch):
    """Grant 不属于当前 Run 的项目时必须拒绝（防止跨项目预览）。"""
    monkeypatch.setattr(settings, "SANDBOX_ENABLED", True)
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "tools_preview_acl")
        own_project, _workspace, _token = await _preview_fixture(db, user, name="自己的项目")
        _other_project, _other_workspace, other_token = await _preview_fixture(
            db, user, name="其他项目",
        )
    ctx = await _ctx(user.id, run_id=f"run-{uuid.uuid4().hex[:10]}")
    ctx.project_id = own_project.id
    result = await browser_tools.browser_open(ctx, {
        "url": f"http://{other_token}.localhost:8081/",
        "_tool_call_id": "c1",
    })
    assert result.status == STATUS_FAILED
    assert "不属于当前项目" in result.text
    async with AsyncSessionLocal() as db:
        await _cleanup_preview(
            db, [_workspace.id, _other_workspace.id],
            [own_project.id, _other_project.id],
        )
