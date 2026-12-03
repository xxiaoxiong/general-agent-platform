"""长期记忆 API：列表/详情/创建/纠正与项目 ACL（任务书 §5.3 / §13）。"""
from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.chat.memory import router
from app.api.deps import get_current_user
from app.core.database import Base, get_db
from app.models.sandbox import Project
from app.models.user import User


@pytest.mark.asyncio
async def test_long_term_memory_api_acl_and_lifecycle(monkeypatch):
    async def _fake_index(memory):
        memory.embedding_status = "degraded"
        return "degraded"

    monkeypatch.setattr(
        "app.services.memory_runtime.writer.index_memory", _fake_index,
    )
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with sessions.begin() as db:
            owner = User(
                username=f"ltm_owner_{uuid.uuid4().hex[:6]}",
                email=f"ltm_owner_{uuid.uuid4().hex[:6]}@example.com",
                hashed_password="x",
            )
            other = User(
                username=f"ltm_other_{uuid.uuid4().hex[:6]}",
                email=f"ltm_other_{uuid.uuid4().hex[:6]}@example.com",
                hashed_password="x",
            )
            db.add_all([owner, other])
            await db.flush()
            own_project = Project(name="LTM 项目A", owner_id=owner.id)
            other_project = Project(name="LTM 项目B", owner_id=other.id)
            db.add_all([own_project, other_project])
            await db.flush()
            owner_id, other_id = owner.id, other.id
            own_project_id, other_project_id = own_project.id, other_project.id

        async def isolated_db():
            async with sessions() as db:
                try:
                    yield db
                except Exception:
                    await db.rollback()
                    raise

        current = {"user": owner}
        app = FastAPI()
        app.include_router(router, prefix="/api/v2")
        app.dependency_overrides[get_db] = isolated_db
        app.dependency_overrides[get_current_user] = lambda: current["user"]

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            created = await client.post("/api/v2/memory/long-term", json={
                "scope": "project", "type": "project_fact",
                "content": "后端使用 FastAPI 与 PostgreSQL",
                "project_id": own_project_id,
            })
            assert created.status_code == 200, created.text
            memory_id = created.json()["memory_id"]
            assert created.json()["status"] == "active"

            listed = await client.get(
                "/api/v2/memory/long-term", params={"project_id": own_project_id},
            )
            assert listed.status_code == 200
            assert [item["memory_id"] for item in listed.json()["items"]] == [memory_id]

            # 其他用户不可见
            current["user"] = other
            hidden = await client.get(f"/api/v2/memory/long-term/{memory_id}")
            assert hidden.status_code == 404
            forbidden = await client.post("/api/v2/memory/long-term", json={
                "scope": "project", "type": "project_fact",
                "content": "越权写入", "project_id": own_project_id,
            })
            assert forbidden.status_code == 404

            # 本人纠正后仍然 Active，并写入审计
            current["user"] = owner
            corrected = await client.post(
                f"/api/v2/memory/long-term/{memory_id}/correct",
                json={"content": "后端使用 FastAPI 与 PostgreSQL 16", "note": "版本更新"},
            )
            assert corrected.status_code == 200
            detail = await client.get(f"/api/v2/memory/long-term/{memory_id}")
            assert "PostgreSQL 16" in detail.json()["content"]

            settings = await client.patch("/api/v2/memory/settings", json={
                "long_term_enabled": False,
            })
            assert settings.status_code == 200
            assert settings.json()["settings"]["long_term_enabled"] is False

            status = await client.get("/api/v2/memory/long-term/status")
            assert status.status_code == 200
            assert status.json()["counts"].get("active", 0) >= 1
    finally:
        await engine.dispose()
