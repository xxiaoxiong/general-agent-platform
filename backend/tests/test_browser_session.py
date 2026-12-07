"""Browser Session 生命周期、ACL、配额、恢复与会话持久化。"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.config import settings
from app.core.database import AsyncSessionLocal, init_db
from app.models.browser import BrowserSession
from app.models.user import User
from app.services.browser import browser_client, session_service
from app.services.browser.policy import BrowserUrlPolicy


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
    monkeypatch.setattr(settings, "BROWSER_AGENT_MAX_SESSIONS_PER_USER", 2)
    monkeypatch.setattr(browser_client, "browser_available", lambda: True)

    async def _no_dns(self, url: str) -> None:
        return None

    monkeypatch.setattr(BrowserUrlPolicy, "check_navigation", _no_dns)
    created: list[dict] = []

    async def _create(session_id: str, *, mode: str, url: str, width: int, height: int,
                      allowed_origins=None, persistent=False, ttl_seconds=0):
        created.append({
            "id": session_id, "mode": mode, "url": url,
            "ttl_seconds": ttl_seconds,
        })
        return {"id": session_id, "url": url, "title": "示例页面", "tab_id": "tab_1"}

    async def _get(session_id: str):
        if not any(item["id"] == session_id for item in created):
            raise browser_client.BrowserServiceError("不存在", status_code=404)
        return {"id": session_id, "tabs": [{"tab_id": "tab_1", "url": "https://example.com",
                                            "title": "示例页面", "active": True}]}

    async def _delete(session_id: str):
        created[:] = [item for item in created if item["id"] != session_id]

    monkeypatch.setattr(browser_client, "create_session", _create)
    monkeypatch.setattr(browser_client, "get_session", _get)
    monkeypatch.setattr(browser_client, "delete_session", _delete)
    return created


@pytest.mark.asyncio
async def test_create_session_persists_and_returns_view(env):
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "browser_owner")
        row = await session_service.create_session(
            db, user_id=user.id, agent_id=1, run_id="run-1",
            url="https://example.com", mode="agent",
        )
        assert row.id.startswith("br")
        assert row.status == "ready"
        assert row.active_tab_id == "tab_1"
        assert row.browser_service_session_id == row.id
        view = await session_service.session_view(db, row)
        assert view["status"] == "ready"
        assert view["tabs"][0]["tab_id"] == "tab_1"
        assert view["content_kind"] == "untrusted_web_content"
        assert env[0]["mode"] == "agent"


@pytest.mark.asyncio
async def test_agent_session_without_project_binds_default_project(env, monkeypatch):
    """ADR-06：未显式选择项目的 Agent 会话必须挂接默认项目，不能产生无 Computer 会话。"""
    from app.models.sandbox import Project, Workspace

    monkeypatch.setattr(settings, "COMPUTER_RUNTIME_ENABLED", True)
    monkeypatch.setattr(settings, "SANDBOX_ENABLED", True)
    monkeypatch.setattr(settings, "SANDBOX_ROLLOUT_USER_IDS", "")
    monkeypatch.setattr(settings, "SANDBOX_ROLLOUT_PROJECT_IDS", "")
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "browser_auto_bind")
        row = await session_service.create_session(
            db, user_id=user.id, agent_id=1, run_id="run-auto-bind",
            url="https://example.com", mode="agent",
        )
        assert row.project_id is not None
        project = await db.get(Project, row.project_id)
        assert project is not None and project.owner_id == user.id
        workspace = (await db.execute(
            select(Workspace).where(Workspace.project_id == row.project_id)
        )).scalars().first()
        assert workspace is not None


@pytest.mark.asyncio
async def test_session_cannot_be_read_by_other_user(env):
    async with AsyncSessionLocal() as db:
        owner = await _make_user(db, "browser_owner2")
        other = await _make_user(db, "browser_other")
        row = await session_service.create_session(
            db, user_id=owner.id, url="https://example.com", mode="agent",
        )
        with pytest.raises(session_service.BrowserSessionNotFound):
            await session_service.authorize_user(db, row, other, min_role="viewer")
        assert await session_service.authorize_user(db, row, owner) == "operator"


@pytest.mark.asyncio
async def test_user_quota_is_enforced(env, monkeypatch):
    monkeypatch.setattr(settings, "BROWSER_AGENT_MAX_SESSIONS_PER_USER", 1)
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "browser_quota")
        await session_service.create_session(
            db, user_id=user.id, url="https://example.com", mode="agent",
        )
        with pytest.raises(session_service.BrowserQuotaExceeded):
            await session_service.create_session(
                db, user_id=user.id, url="https://example.com", mode="agent",
            )


@pytest.mark.asyncio
async def test_expired_session_is_closed_not_faked(env):
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "browser_expired")
        row = await session_service.create_session(
            db, user_id=user.id, url="https://example.com", mode="agent",
        )
        row.expires_at = datetime.utcnow() - timedelta(seconds=1)
        await db.commit()
        with pytest.raises(session_service.BrowserSessionExpired):
            await session_service.session_view(db, row)
        refreshed = await db.get(BrowserSession, row.id)
        assert refreshed.status == "expired"


@pytest.mark.asyncio
async def test_close_run_sessions_respects_keep_open(env):
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "browser_close")
        first = await session_service.create_session(
            db, user_id=user.id, run_id="run-close", url="https://example.com", mode="agent",
        )
        await session_service.create_session(
            db, user_id=user.id, run_id="run-close", url="https://example.com",
            mode="agent", keep_open=True, check_quota=False,
        )
        closed = await session_service.close_run_sessions("run-close", db=db)
        assert closed == 1
        refreshed = await db.get(BrowserSession, first.id)
        assert refreshed.status == "closed"


@pytest.mark.asyncio
async def test_release_agent_control_keeps_session_open(env):
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "browser_release")
        row = await session_service.create_session(
            db, user_id=user.id, run_id="run-release", url="https://example.com", mode="agent",
        )
        from app.services.browser import control_lease

        await control_lease.acquire(db, row.id, owner="agent")
        released = await session_service.release_agent_control("run-release", db=db)
        assert released == 1
        refreshed = await db.get(BrowserSession, row.id)
        assert refreshed.status == "ready"
        assert refreshed.control_owner == "none"
        assert refreshed.status != "closed"


@pytest.mark.asyncio
async def test_browser_service_restart_marks_interrupted(env, monkeypatch):
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "browser_restart")
        row = await session_service.create_session(
            db, user_id=user.id, url="https://example.com", mode="agent",
        )
        env.clear()  # 模拟 Browser Service 重启后会话丢失

        async def _missing(session_id: str):
            raise browser_client.BrowserServiceError("不存在", status_code=404)

        monkeypatch.setattr(browser_client, "get_session", _missing)
        with pytest.raises(session_service.BrowserSessionInterrupted):
            await session_service.ensure_remote_alive(db, row)
        refreshed = await db.get(BrowserSession, row.id)
        assert refreshed.status == "interrupted"


@pytest.mark.asyncio
async def test_recovery_recreates_page_without_claiming_state(env):
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "browser_recover")
        row = await session_service.create_session(
            db, user_id=user.id, url="https://example.com", mode="agent",
        )
        row.status = "interrupted"
        await db.commit()
        recovered = await session_service.recover_session(db, row)
        assert recovered.status == "ready"
        assert recovered.generation == 2
        assert "不保证保留" in (recovered.checkpoint_json or {}).get("recovery_note", "")


@pytest.mark.asyncio
async def test_list_sessions_filters_by_conversation(env):
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "browser_list")
        await session_service.create_session(
            db, user_id=user.id, chat_session_id=88, url="https://example.com",
            mode="agent",
        )
        await session_service.create_session(
            db, user_id=user.id, chat_session_id=99, url="https://example.com",
            mode="agent",
        )
        views = await session_service.list_user_sessions(db, user.id, chat_session_id=88)
        assert len(views) == 1
        rows = (await db.execute(
            select(BrowserSession).where(BrowserSession.user_id == user.id)
        )).scalars().all()
        assert len(rows) == 2


def test_agent_bound_preview_session_is_not_idle_reaped():
    """Agent 绑定的 preview 会话在 Run 结束后保留，不能按无观看端 120s 回收。"""
    from types import SimpleNamespace

    from app.browser_service.manager import BrowserManager

    manager = BrowserManager.__new__(BrowserManager)
    manager.session_ttl = 1800
    manager.idle_timeout = 120
    now = 1000.0
    session = SimpleNamespace(
        mode="preview", persistent=True, created_at=now - 600,
        clients=set(), last_active=now - 600,
    )
    assert manager._should_reap(session, now) is False
    session.persistent = False
    assert manager._should_reap(session, now) is True


def test_should_reap_respects_session_ttl_override():
    """Backend 的 DB TTL 必须覆盖容器默认 30 分钟 TTL。"""
    from types import SimpleNamespace

    from app.browser_service.manager import BrowserManager

    manager = BrowserManager.__new__(BrowserManager)
    manager.session_ttl = 1800
    manager.idle_timeout = 120
    now = 1000.0
    session = SimpleNamespace(
        mode="local", persistent=False, created_at=now - 2400,
        clients=set(), last_active=now - 2400, ttl_seconds=3600,
    )
    assert manager._should_reap(session, now) is False
    session.created_at = now - 3601
    assert manager._should_reap(session, now) is True


def test_stream_profile_degrades_quality_and_resolution():
    """P4：弱网自适应必须逐级降低码率/分辨率，且保留可辨认下限。"""
    from app.browser_service.manager import BrowserManager

    manager = BrowserManager.__new__(BrowserManager)
    manager.frame_quality = 80
    manager.device_scale_factor = 1.5
    profiles = [manager._stream_profile(level) for level in range(5)]
    assert profiles[0] == (80, 1.5)
    qualities = [item[0] for item in profiles]
    scales = [item[1] for item in profiles]
    assert qualities == sorted(qualities, reverse=True)
    assert scales == sorted(scales, reverse=True)
    assert len(set(qualities)) == 5
    assert len(set(scales)) == 5
    assert profiles[-1][0] >= 25
    assert profiles[-1][1] >= 0.3


@pytest.mark.asyncio
async def test_stream_stats_degrades_to_slowest_client(monkeypatch):
    """多观看端时按最差帧率/帧龄降级，且不要求控制租约。"""
    from types import SimpleNamespace

    from app.browser_service.manager import BrowserManager

    manager = BrowserManager.__new__(BrowserManager)
    session = SimpleNamespace(
        id="stream-test", closed=False, stream_level=0, stream_stats={},
        stream_good_since=0.0, last_stream_level_change=0.0,
    )
    changes: list[int] = []

    async def _set(_session, level, **_kwargs):
        changes.append(level)
        _session.stream_level = level
        _session.stream_stats.clear()
        _session.last_stream_level_change = 100.0

    manager._set_stream_level = _set
    monkeypatch.setattr(
        "app.browser_service.manager.time.monotonic", lambda: 100.0,
    )
    fast, slow = object(), object()
    await manager.apply_stream_stats(session, fast, {"fps": 30, "age_ms": 30})
    assert changes == []
    await manager.apply_stream_stats(session, slow, {"fps": 8, "age_ms": 300})
    assert changes == [1]
    # 静态页面只有点击才出帧：低 fps 但帧龄正常时不能继续降级
    await manager.apply_stream_stats(session, slow, {"fps": 1, "age_ms": 20})
    assert changes == [1]

