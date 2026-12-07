"""Browser 恢复语义：会话中断不伪造成功、可恢复页面地址、旧元素引用失效。"""
from __future__ import annotations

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
from app.services.tools.result import STATUS_FAILED, STATUS_SUCCEEDED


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
    alive = {"value": True}

    async def _create(session_id, *, mode, url, width, height, allowed_origins=None,
                      persistent=False, ttl_seconds=0):
        alive["value"] = True
        return {"id": session_id, "url": url, "title": "恢复页", "tab_id": "tab_1"}

    async def _get(session_id):
        if not alive["value"]:
            raise browser_client.BrowserServiceError("不存在", status_code=404)
        return {"id": session_id, "tabs": [{"tab_id": "tab_1", "active": True}]}

    async def _delete(session_id):
        return None

    async def _snapshot(session_id, *, tab_id: str = ""):
        return {
            "session_id": session_id, "tab_id": "tab_1", "snapshot_id": "snap_9",
            "url": "https://example.com/", "title": "恢复页",
            "elements": [{"element_id": "e1", "role": "link", "name": "首页"}],
            "element_count": 1, "text_excerpt": "", "truncated": False,
        }

    async def _action(session_id, payload):
        if payload.get("snapshot_id") == "snap_old":
            return {
                "action_id": payload.get("action_id"), "status": "failed",
                "error_type": "stale_element_ref", "message": "元素引用已失效",
                "needs_snapshot": True,
            }
        return {
            "action_id": payload.get("action_id"), "status": "succeeded",
            "url_after": "https://example.com/login", "title_after": "登录页",
            "needs_snapshot": True,
        }

    monkeypatch.setattr(browser_client, "create_session", _create)
    monkeypatch.setattr(browser_client, "get_session", _get)
    monkeypatch.setattr(browser_client, "delete_session", _delete)
    monkeypatch.setattr(browser_client, "snapshot", _snapshot)
    monkeypatch.setattr(browser_client, "action", _action)
    return alive


def _ctx(user_id: int) -> RuntimeContext:
    return RuntimeContext(
        scope=RunScope(user_id=user_id),
        run_id=f"run-{uuid.uuid4().hex[:8]}",
        thread_id="thread-recovery",
        agent_id=1,
        session_id=7100,
    )


@pytest.mark.asyncio
async def test_snapshot_after_service_restart_reports_interrupted(env):
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "recover_user")
    ctx = _ctx(user.id)
    opened = await browser_tools.browser_open(ctx, {"url": "https://example.com", "_tool_call_id": "o1"})
    assert opened.status == STATUS_SUCCEEDED
    env["value"] = False
    result = await browser_tools.browser_snapshot(ctx, {"_tool_call_id": "s1"})
    assert result.status == STATUS_FAILED
    assert "中断" in result.text


@pytest.mark.asyncio
async def test_browser_open_recovers_interrupted_session(env):
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "recover_user2")
    ctx = _ctx(user.id)
    await browser_tools.browser_open(ctx, {"url": "https://example.com", "_tool_call_id": "o1"})
    env["value"] = False
    recovered = await browser_tools.browser_open(ctx, {
        "url": "https://example.com/login", "_tool_call_id": "o2",
    })
    assert recovered.status == STATUS_SUCCEEDED
    assert env["value"] is True


@pytest.mark.asyncio
async def test_concurrent_recovery_existing_session_counts_as_recovered(env, monkeypatch):
    """多个工具并发发现会话丢失时，只有一个能重建；其余收到 409 也必须按已恢复处理。"""
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "recover_race")
    ctx = _ctx(user.id)
    await browser_tools.browser_open(ctx, {"url": "https://example.com", "_tool_call_id": "o1"})

    calls = {"n": 0}

    async def _get_race(session_id):
        calls["n"] += 1
        if calls["n"] <= 1:
            raise browser_client.BrowserServiceError("不存在", status_code=404)
        return {"id": session_id, "url": "https://example.com/", "active_tab_id": "tab_1"}

    async def _create_exists(session_id, *, mode, url, width, height,
                                 allowed_origins=None, persistent=False, ttl_seconds=0):
        raise browser_client.BrowserServiceError("浏览器会话已存在", status_code=409)

    monkeypatch.setattr(browser_client, "get_session", _get_race)
    monkeypatch.setattr(browser_client, "create_session", _create_exists)
    recovered = await browser_tools.browser_open(ctx, {
        "url": "https://example.com/", "_tool_call_id": "o2",
    })
    assert recovered.status == STATUS_SUCCEEDED
    assert calls["n"] >= 2


@pytest.mark.asyncio
async def test_stale_snapshot_reference_is_not_success(env):
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "recover_user3")
    ctx = _ctx(user.id)
    await browser_tools.browser_open(ctx, {"url": "https://example.com", "_tool_call_id": "o1"})
    result = await browser_tools.browser_click(ctx, {
        "snapshot_id": "snap_old", "element_id": "e1", "_tool_call_id": "c1",
    })
    assert result.status == STATUS_FAILED
    assert "stale_element_ref" in result.text

