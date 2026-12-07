"""Agent / User 浏览器控制租约（Fencing / 接管 / 交还 / 过期）。"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import pytest
import pytest_asyncio

from app.core.config import settings
from app.core.database import AsyncSessionLocal, init_db
from app.models.browser import BrowserSession
from app.models.user import User
from app.services.browser import browser_client, control_lease, session_service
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
async def session_row(monkeypatch):
    await init_db()
    monkeypatch.setattr(settings, "BROWSER_AGENT_ENABLED", True)
    monkeypatch.setattr(browser_client, "browser_available", lambda: True)

    async def _no_dns(self, url: str) -> None:
        return None

    monkeypatch.setattr(BrowserUrlPolicy, "check_navigation", _no_dns)

    async def _create(session_id, *, mode, url, width, height, allowed_origins=None,
                      persistent=False, ttl_seconds=0):
        return {"id": session_id, "url": url, "title": "", "tab_id": "tab_1"}

    async def _get(session_id):
        return {"id": session_id, "tabs": []}

    async def _delete(session_id):
        return None

    monkeypatch.setattr(browser_client, "create_session", _create)
    monkeypatch.setattr(browser_client, "get_session", _get)
    monkeypatch.setattr(browser_client, "delete_session", _delete)
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "lease_user")
        row = await session_service.create_session(
            db, user_id=user.id, url="https://example.com", mode="agent",
        )
        yield db, row, user


@pytest.mark.asyncio
async def test_agent_acquire_increments_version(session_row):
    db, row, _user = session_row
    version = await control_lease.acquire(db, row.id, owner="agent")
    await db.refresh(row)
    assert version == 1
    assert row.control_owner == "agent"
    assert row.status == "agent_running"
    second = await control_lease.acquire(db, row.id, owner="agent")
    assert second == 2


@pytest.mark.asyncio
async def test_user_takeover_blocks_agent(session_row):
    db, row, user = session_row
    await control_lease.acquire(db, row.id, owner="agent")
    version = await control_lease.takeover(db, row.id)
    assert version == 2
    with pytest.raises(control_lease.BrowserLeaseConflict):
        await control_lease.acquire(db, row.id, owner="agent")


@pytest.mark.asyncio
async def test_stale_lease_version_is_rejected(session_row):
    db, row, _user = session_row
    first = await control_lease.acquire(db, row.id, owner="agent")
    second = await control_lease.acquire(db, row.id, owner="agent")
    assert second == first + 1
    with pytest.raises(control_lease.BrowserStaleLease):
        await control_lease.verify(db, row.id, owner="agent", lease_version=first)


@pytest.mark.asyncio
async def test_expired_lease_can_be_reacquired(session_row):
    db, row, _user = session_row
    await control_lease.acquire(db, row.id, owner="agent")
    row.control_lease_expires_at = datetime.utcnow() - timedelta(seconds=5)
    await db.commit()
    version = await control_lease.acquire(db, row.id, owner="user")
    assert version == 2
    await db.refresh(row)
    assert row.control_owner == "user"


@pytest.mark.asyncio
async def test_user_release_allows_agent_resume(session_row):
    db, row, _user = session_row
    await control_lease.acquire(db, row.id, owner="agent")
    version = await control_lease.takeover(db, row.id)
    released = await control_lease.release(
        db, row.id, owner="user", lease_version=version,
    )
    assert released == version + 1
    await db.refresh(row)
    assert row.control_owner == "none"
    resume = await control_lease.acquire(db, row.id, owner="agent")
    assert resume == released + 1


@pytest.mark.asyncio
async def test_release_with_wrong_owner_is_rejected(session_row):
    db, row, _user = session_row
    version = await control_lease.acquire(db, row.id, owner="agent")
    with pytest.raises(control_lease.BrowserLeaseConflict):
        await control_lease.release(db, row.id, owner="user", lease_version=version)


@pytest.mark.asyncio
async def test_closed_session_rejects_lease(session_row):
    db, row, _user = session_row
    row.status = "closed"
    await db.commit()
    with pytest.raises(control_lease.BrowserSessionClosed):
        await control_lease.acquire(db, row.id, owner="agent")


@pytest.mark.asyncio
async def test_user_release_syncs_browser_service_and_is_idempotent(session_row, monkeypatch):
    """交还必须同步 Browser Service；前端旧版本/重复点击不能把用户永久留在接管中。"""
    db, row, user = session_row
    calls: list[tuple[str, str, int]] = []

    async def _set_control(session_id, *, control_owner, control_lease_version):
        calls.append((session_id, control_owner, int(control_lease_version)))
        return {"id": session_id, "control_owner": control_owner,
                "control_lease_version": control_lease_version}

    monkeypatch.setattr(browser_client, "set_control", _set_control)
    await control_lease.acquire(db, row.id, owner="agent")
    version = await control_lease.takeover(db, row.id)

    view = await session_service.user_release(db, row, user, lease_version=0)
    assert view["control_owner"] == "none"
    assert view["control_lease_version"] == version + 1
    assert calls[-1] == (row.id, "none", version + 1)

    again = await session_service.user_release(db, row, user, lease_version=0)
    assert again["control_owner"] == "none"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_user_takeover_syncs_browser_service(session_row, monkeypatch):
    db, row, user = session_row
    calls: list[tuple[str, str, int]] = []

    async def _set_control(session_id, *, control_owner, control_lease_version):
        calls.append((session_id, control_owner, int(control_lease_version)))
        return {"id": session_id, "control_owner": control_owner,
                "control_lease_version": control_lease_version}

    monkeypatch.setattr(browser_client, "set_control", _set_control)
    await control_lease.acquire(db, row.id, owner="agent")
    view = await session_service.user_takeover(db, row, user)
    assert calls[-1] == (row.id, "user", view["control_lease_version"])


@pytest.mark.asyncio
async def test_touch_extends_user_lease_without_bumping_version(session_row):
    db, row, _user = session_row
    version = await control_lease.takeover(db, row.id)
    row.control_lease_expires_at = datetime.utcnow() + timedelta(seconds=5)
    await db.commit()

    assert await control_lease.touch(db, row.id, owner="user") is True
    await db.refresh(row)
    assert row.control_lease_version == version
    assert row.control_lease_expires_at > datetime.utcnow() + timedelta(seconds=60)


@pytest.mark.asyncio
async def test_agent_lease_waits_for_user_handover(session_row, monkeypatch):
    """用户短暂接管后交还：在途浏览器工具应继续，而不是立刻失败。"""
    db, row, _user = session_row
    monkeypatch.setattr(settings, "BROWSER_USER_TAKEOVER_WAIT_SECONDS", 1.0)
    calls = {"n": 0}
    real_acquire = control_lease.acquire

    async def _acquire(db_arg, session_id, *, owner, ttl_seconds=180, expected_version=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise control_lease.BrowserLeaseConflict("用户接管中", owner="user")
        return await real_acquire(
            db_arg, session_id, owner=owner, ttl_seconds=ttl_seconds,
            expected_version=expected_version,
        )

    monkeypatch.setattr(control_lease, "acquire", _acquire)
    version = await session_service._ensure_agent_lease(db, row, None)
    assert version >= 1
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_agent_lease_pauses_after_wait_timeout(session_row, monkeypatch):
    db, row, _user = session_row
    monkeypatch.setattr(settings, "BROWSER_USER_TAKEOVER_WAIT_SECONDS", 0.0)

    async def _acquire(db_arg, session_id, *, owner, ttl_seconds=180, expected_version=None):
        raise control_lease.BrowserLeaseConflict("用户接管中", owner="user")

    monkeypatch.setattr(control_lease, "acquire", _acquire)
    with pytest.raises(session_service.BrowserConfirmationRequired):
        await session_service._ensure_agent_lease(db, row, None)


@pytest.mark.asyncio
async def test_active_session_for_run(session_row):
    db, row, _user = session_row
    row.run_id = "run-lease"
    await db.commit()
    found = await control_lease.active_session_for_run(db, "run-lease")
    assert found is not None and found.id == row.id

