"""Memory Router：项目隔离、降级与最小 MemoryBundle（任务书 §5.4 / §5.5）。"""
from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy import delete

from app.core.database import AsyncSessionLocal, init_db
from app.models.long_term_memory import (
    LongTermMemory, LongTermMemoryFeedback, LongTermMemoryJob,
)
from app.models.sandbox import Project, ProjectMember
from app.models.user import User
from app.services.agent_runtime.memory_router import MemoryBundle, MemoryItemView, route_memory
from app.services.memory_runtime.models import MemoryCandidate
from app.services.memory_runtime.writer import write_candidate


@pytest_asyncio.fixture(autouse=True)
async def _db(monkeypatch):
    await init_db()
    async with AsyncSessionLocal() as db:
        for model in (LongTermMemoryFeedback, LongTermMemoryJob, LongTermMemory):
            await db.execute(delete(model))
        await db.execute(delete(ProjectMember))
        await db.execute(delete(Project))
        await db.execute(delete(User))
        db.add_all([
            User(id=1, username="owner", email="owner@test.local", hashed_password="x"),
            User(id=2, username="other", email="other@test.local", hashed_password="x"),
            Project(id=101, name="项目A", owner_id=1),
            Project(id=102, name="项目B", owner_id=2),
        ])
        await db.commit()

    async def _fake_index(memory):
        memory.embedding_status = "degraded"
        return "degraded"

    async def _fake_dense(rows, query, *, limit):
        return {}, "dense_unavailable:test"

    monkeypatch.setattr(
        "app.services.memory_runtime.writer.index_memory", _fake_index,
    )
    monkeypatch.setattr(
        "app.services.memory_runtime.retrieval._dense_search", _fake_dense,
    )
    monkeypatch.setattr(
        "app.core.config.settings.PROJECT_MEMORY_RETRIEVAL_ENABLED", True,
    )
    yield


async def _seed(db, project_id: int, content: str, *, memory_type="project_fact"):
    result = await write_candidate(
        db,
        MemoryCandidate(
            scope="project", memory_type=memory_type, content=content,
            confidence=0.9, source_kind="config",
            evidence_refs=["config:test"],
        ),
        owner_user_id=1, project_id=project_id,
    )
    return await db.get(LongTermMemory, int(result["memory_id"]))


@pytest.mark.asyncio
async def test_project_scope_isolation_no_cross_project_leak():
    async with AsyncSessionLocal() as db:
        mine = await _seed(db, 101, "项目A 使用 PostgreSQL 数据库")
        other = await _seed(db, 102, "项目B 使用 Redis 缓存")
        await db.commit()

        bundle = await route_memory(
            db, user_id=1, project_id=101, query="PostgreSQL 数据库",
        )
        ids = [item.memory_id for item in bundle.items]
        assert int(mine.id) in ids
        assert int(other.id) not in ids

        # 未绑定项目：不注入任何项目记忆
        no_project = await route_memory(
            db, user_id=1, project_id=None, query="PostgreSQL 数据库",
        )
        assert all(item.scope != "project" for item in no_project.items)


@pytest.mark.asyncio
async def test_user_constraint_always_injected():
    async with AsyncSessionLocal() as db:
        created = await write_candidate(
            db,
            MemoryCandidate(
                scope="user", memory_type="constraint",
                content="所有回答必须使用中文",
                confidence=0.9, source_kind="user_explicit",
                user_stated=True, evidence_refs=["user_manual"],
            ),
            owner_user_id=1, project_id=None,
        )
        memory = await db.get(LongTermMemory, int(created["memory_id"]))
        await db.commit()
        bundle = await route_memory(
            db, user_id=1, project_id=None, query="随便聊聊天气",
        )
        assert int(memory.id) in [item.memory_id for item in bundle.items]
        rendered = bundle.render()
        assert rendered.startswith("## 长期记忆")
        # 注入条目必须携带 id / 状态 / 来源 / 更新时间（任务书 §5.3.4）
        assert f"id={int(memory.id)}" in rendered
        assert "/active" in rendered
        assert "更新：" in rendered
        source = bundle.sources()[0]
        assert {"memory_id", "valid_from", "valid_to", "updated_at"} <= set(source)


@pytest.mark.asyncio
async def test_retrieval_failure_degrades_with_reason(monkeypatch):
    async def _boom(*args, **kwargs):
        raise RuntimeError("qdrant down")

    monkeypatch.setattr(
        "app.services.agent_runtime.memory_router.search_memory", _boom,
    )
    async with AsyncSessionLocal() as db:
        bundle = await route_memory(
            db, user_id=1, project_id=101, query="任意问题",
        )
    assert not bundle.enabled
    assert bundle.reason.startswith("error:")


@pytest.mark.asyncio
async def test_document_task_type_skips_long_term_retrieval():
    async with AsyncSessionLocal() as db:
        await _seed(db, 101, "项目A 使用 PostgreSQL 数据库")
        await db.commit()
        bundle = await route_memory(
            db, user_id=1, project_id=101, query="PostgreSQL 数据库",
            task_type="document_generate",
        )
    assert not bundle.enabled
    assert bundle.reason == "task_type_skipped"


def test_member_bundle_only_contains_task_relevant_items():
    items = [
        MemoryItemView(1, "project", "constraint", "必须使用 Python", 0.9, "active"),
        MemoryItemView(2, "project", "project_fact", "前端使用 Vue 3", 0.9, "active"),
        MemoryItemView(3, "project", "project_fact", "后端使用 FastAPI", 0.9, "active"),
        MemoryItemView(4, "project", "decision", "数据库选择 PostgreSQL", 0.9, "active"),
        MemoryItemView(5, "project", "milestone", "v1.0 已交付", 0.9, "active"),
    ]
    bundle = MemoryBundle(items=items)
    member = bundle.for_member("实现后端 FastAPI 接口并连接 PostgreSQL", max_items=3)
    ids = [item.memory_id for item in member.items]
    assert 1 in ids  # 约束必须下发
    assert 3 in ids
    assert len(ids) <= 3
    assert len(member.items) < len(bundle.items)
