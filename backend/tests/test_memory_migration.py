"""AGENTS.md → 结构化长期记忆迁移：dry-run / 对账 / 去重 / 回滚（任务书 §5.3.5）。"""
from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.chat.memory import router
from app.api.deps import get_current_user
from app.core.database import Base, get_db
from app.models.long_term_memory import LongTermMemory
from app.models.sandbox import Project
from app.models.user import User
from app.services.memory_runtime import repository
from app.services.memory_runtime.migration import (
    migrate_agents_md, parse_agents_md, rollback_migration,
)

AGENTS_MD = """
# 技术栈
- 后端使用 FastAPI 与 PostgreSQL
- 后端使用 FastAPI 与 PostgreSQL
- API_KEY=super-secret-value

## 协作约束
- 所有回答必须使用中文
"""


def test_parse_agents_md_keeps_context_and_rejects_secrets():
    items, skipped = parse_agents_md(AGENTS_MD)
    contents = [item["content"] for item in items]
    assert contents == [
        "技术栈：后端使用 FastAPI 与 PostgreSQL",
        "协作约束：所有回答必须使用中文",
    ]
    reasons = {item["reason"] for item in skipped}
    assert {"duplicate_in_source", "secret"} <= reasons


def test_store_item_text_supports_current_and_legacy_formats():
    from types import SimpleNamespace

    from app.services.memory_runtime.migration import agents_md_text_from_item

    assert agents_md_text_from_item(
        SimpleNamespace(value={"content": "使用中文"})
    ) == "使用中文"
    assert agents_md_text_from_item(
        SimpleNamespace(value=["第一行", "第二行"])
    ) == "第一行\n第二行"
    assert agents_md_text_from_item(None) == ""


@pytest.mark.asyncio
async def test_migration_dry_run_apply_dedup_and_rollback():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        async with sessions.begin() as db:
            dry = await migrate_agents_md(
                db, user_id=7, text=AGENTS_MD, dry_run=True,
            )
        assert dry["parsed"] == 2
        assert dry["would_create"] == 2
        assert dry["created"] == 0
        assert dry["batch_id"] is None
        async with sessions() as db:
            assert not (await db.execute(select(LongTermMemory))).scalars().all()

        async with sessions.begin() as db:
            applied = await migrate_agents_md(
                db, user_id=7, text=AGENTS_MD, dry_run=False,
            )
        assert applied["created"] == 2
        assert applied["batch_id"]
        async with sessions() as db:
            rows = (await db.execute(select(LongTermMemory))).scalars().all()
            assert len(rows) == 2
            assert all(row.status == "candidate" for row in rows)
            assert all(row.scope == "user" for row in rows)
            assert all(row.source_kind == "migration" for row in rows)
            assert all((row.extra or {}).get("migration_batch") == applied["batch_id"] for row in rows)

        async with sessions.begin() as db:
            again = await migrate_agents_md(
                db, user_id=7, text=AGENTS_MD, dry_run=False,
            )
        assert again["created"] == 0
        assert again["duplicates"] == 2

        async with sessions.begin() as db:
            rolled = await rollback_migration(
                db, user_id=7, batch_id=applied["batch_id"],
            )
        assert rolled["rolled_back"] == 2
        async with sessions() as db:
            rows = (await db.execute(select(LongTermMemory))).scalars().all()
            assert all(row.deleted_at is not None for row in rows)
            assert all(row.status == "expired" for row in rows)
            visible = await repository.list_memories(db, user_id=7)
            assert visible == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_migration_to_project_scope_creates_candidates():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with sessions.begin() as db:
            owner = User(
                username=f"mig_{uuid.uuid4().hex[:6]}",
                email=f"mig_{uuid.uuid4().hex[:6]}@example.com",
                hashed_password="x",
            )
            db.add(owner)
            await db.flush()
            project = Project(name="迁移项目", owner_id=owner.id)
            db.add(project)
            await db.flush()
            result = await migrate_agents_md(
                db, user_id=owner.id, text="- 仓库使用 pnpm workspace 管理",
                project_id=project.id, dry_run=False,
            )
            assert result["scope"] == "project"
            assert result["created"] == 1
        async with sessions() as db:
            row = (await db.execute(select(LongTermMemory))).scalars().one()
            assert row.scope == "project"
            assert row.memory_type == "project_fact"
            assert row.status == "candidate"
            assert row.project_id == project.id
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_migration_api_dry_run_apply_and_rollback(monkeypatch):
    async def _fake_read(_user_id: int) -> str:
        return AGENTS_MD

    monkeypatch.setattr("app.api.chat.memory._read_agents_md_text", _fake_read)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with sessions.begin() as db:
            owner = User(
                username=f"mig_api_{uuid.uuid4().hex[:6]}",
                email=f"mig_api_{uuid.uuid4().hex[:6]}@example.com",
                hashed_password="x",
            )
            db.add(owner)
            await db.flush()
            owner_id = owner.id

        async def isolated_db():
            async with sessions() as db:
                try:
                    yield db
                except Exception:
                    await db.rollback()
                    raise

        app = FastAPI()
        app.include_router(router, prefix="/api/v2")
        app.dependency_overrides[get_db] = isolated_db
        app.dependency_overrides[get_current_user] = lambda: User(
            id=owner_id, username="mig-api",
        )

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            dry = await client.post(
                "/api/v2/memory/long-term/migration/agents-md",
                json={"dry_run": True},
            )
            assert dry.status_code == 200, dry.text
            assert dry.json()["would_create"] == 2
            assert dry.json()["created"] == 0

            applied = await client.post(
                "/api/v2/memory/long-term/migration/agents-md",
                json={"dry_run": False},
            )
            assert applied.status_code == 200, applied.text
            batch_id = applied.json()["batch_id"]
            assert applied.json()["created"] == 2

            rolled = await client.post(
                "/api/v2/memory/long-term/migration/agents-md/rollback",
                json={"batch_id": batch_id},
            )
            assert rolled.status_code == 200, rolled.text
            assert rolled.json()["rolled_back"] == 2

            listed = await client.get("/api/v2/memory/long-term")
            assert listed.status_code == 200
            assert listed.json()["items"] == []
    finally:
        await engine.dispose()
