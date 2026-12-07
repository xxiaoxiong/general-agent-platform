"""Browser API：创建 / 列表 / 查询 / 接管 / 令牌 / 关闭 与跨用户隔离。"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.browser import router
from app.api.deps import get_current_user
from app.core.config import settings
from app.core.database import Base, get_db
from app.models.browser import BrowserSession
from app.models.user import User
from app.services.browser import browser_client
from app.services.browser.policy import BrowserUrlPolicy


@pytest.mark.asyncio
async def test_browser_api_create_control_and_isolation(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with sessions.begin() as db:
            owner = User(username="browser_api_owner", email="ba_owner@example.com",
                         hashed_password="x")
            other = User(username="browser_api_other", email="ba_other@example.com",
                         hashed_password="x")
            db.add_all([owner, other])
        async with sessions() as db:
            from sqlalchemy import select

            owner = (await db.execute(
                select(User).where(User.username == "browser_api_owner")
            )).scalar_one()
            other = (await db.execute(
                select(User).where(User.username == "browser_api_other")
            )).scalar_one()

        monkeypatch.setattr(settings, "BROWSER_AGENT_ENABLED", True)
        monkeypatch.setattr(browser_client, "browser_available", lambda: True)

        async def _no_dns(self, url: str) -> None:
            return None

        monkeypatch.setattr(BrowserUrlPolicy, "check_navigation", _no_dns)

        async def _create(session_id, *, mode, url, width, height, allowed_origins=None,
                          persistent=False, ttl_seconds=0):
            return {"id": session_id, "url": url, "title": "示例", "tab_id": "tab_1"}

        async def _get(session_id):
            return {"id": session_id, "tabs": [{"tab_id": "tab_1", "active": True}],
                    "url": "https://example.com", "title": "示例",
                    "active_tab_id": "tab_1"}

        async def _delete(session_id):
            return None

        monkeypatch.setattr(browser_client, "create_session", _create)
        monkeypatch.setattr(browser_client, "get_session", _get)
        monkeypatch.setattr(browser_client, "delete_session", _delete)

        async def isolated_db():
            async with sessions() as db:
                yield db

        app = FastAPI()
        app.include_router(router, prefix="/api/v2")

        async def as_owner():
            return owner

        app.dependency_overrides[get_db] = isolated_db
        app.dependency_overrides[get_current_user] = as_owner

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            created = await client.post("/api/v2/browser/sessions", json={
                "url": "https://example.com", "conversation_id": 0,
            })
            assert created.status_code == 200, created.text
            payload = created.json()
            session_id = payload["id"]
            assert payload["ws_url"].startswith(f"/api/v2/browser/sessions/{session_id}/stream")
            assert payload["control_owner"] == "none"

            listed = await client.get("/api/v2/browser/sessions")
            assert listed.status_code == 200
            assert any(item["id"] == session_id for item in listed.json()["sessions"])

            token = await client.post(
                f"/api/v2/browser/sessions/{session_id}/stream-token",
            )
            assert token.status_code == 200
            assert token.json()["token"]

            takeover = await client.post(
                f"/api/v2/browser/sessions/{session_id}/control",
                json={"action": "takeover"},
            )
            assert takeover.status_code == 200, takeover.text
            assert takeover.json()["control_owner"] == "user"

            release = await client.post(
                f"/api/v2/browser/sessions/{session_id}/control",
                json={"action": "release",
                      "lease_version": takeover.json()["control_lease_version"]},
            )
            assert release.status_code == 200, release.text
            assert release.json()["control_owner"] == "none"

        # 其他用户访问同一会话：404（防 IDOR 枚举）
        async def as_other():
            return other

        app.dependency_overrides[get_current_user] = as_other
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            denied = await client.get(f"/api/v2/browser/sessions/{session_id}")
            assert denied.status_code == 404
            denied_delete = await client.delete(f"/api/v2/browser/sessions/{session_id}")
            assert denied_delete.status_code == 404

        app.dependency_overrides[get_current_user] = as_owner
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            closed = await client.delete(f"/api/v2/browser/sessions/{session_id}")
            assert closed.status_code == 200

        async with sessions() as db:
            row = await db.get(BrowserSession, session_id)
            assert row is not None and row.status == "closed"
    finally:
        await engine.dispose()
