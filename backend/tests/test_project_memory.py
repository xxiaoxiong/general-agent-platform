"""Project / User Memory：生命周期、ACL、冲突与替代（任务书 §5.3 / §9.1）。"""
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
from app.services.memory_runtime import repository
from app.services.memory_runtime.models import (
    MemoryCandidate, MemorySchemaError, parse_extraction_payload,
)
from app.services.memory_runtime.writer import apply_feedback, write_candidate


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
            User(id=3, username="member", email="member@test.local", hashed_password="x"),
            Project(id=101, name="项目A", owner_id=1),
            Project(id=102, name="项目B", owner_id=2),
            ProjectMember(project_id=101, user_id=3, role="operator"),
        ])
        await db.commit()

    # 避免测试触发真实 Embedding/Qdrant
    async def _fake_index(memory):
        memory.embedding_status = "degraded"
        return "degraded"

    monkeypatch.setattr(
        "app.services.memory_runtime.writer.index_memory", _fake_index,
    )
    yield


async def _write(db, candidate: MemoryCandidate, **kwargs):
    """写入并返回 (ORM 记录, 结果字典)。"""
    result = await write_candidate(db, candidate, **kwargs)
    row = await db.get(LongTermMemory, int(result["memory_id"]))
    return row, result


def _candidate(**overrides) -> MemoryCandidate:
    values = dict(
        scope="project",
        memory_type="project_fact",
        content="后端使用 FastAPI + PostgreSQL 提供 REST 接口",
        confidence=0.9,
        source_kind="config",
        evidence_refs=["config:backend/app/main.py"],
    )
    values.update(overrides)
    return MemoryCandidate(**values)


@pytest.mark.asyncio
async def test_acl_user_and_project_scope_isolation():
    async with AsyncSessionLocal() as db:
        memory, created = await _write(
            db, _candidate(), owner_user_id=1, project_id=101,
        )
        await db.commit()
        assert created and memory.status == "active"
        assert await repository.list_memories(db, user_id=1, project_id=101)
        assert await repository.list_memories(db, user_id=2, project_id=101) == []
        assert await repository.list_memories(db, user_id=3, project_id=101)
        assert await repository.get_memory(db, int(memory.id), user_id=2) is None
        assert await repository.get_memory(db, int(memory.id), user_id=3) is not None


@pytest.mark.asyncio
async def test_user_scope_memory_only_visible_to_owner():
    async with AsyncSessionLocal() as db:
        memory, _ = await _write(
            db,
            MemoryCandidate(
                scope="user", memory_type="preference",
                content="回答使用中文并给出可执行步骤",
                confidence=0.9, source_kind="user_explicit",
                user_stated=True, evidence_refs=["user_manual"],
            ),
            owner_user_id=1, project_id=None,
        )
        await db.commit()
        assert memory.status == "active"
        assert await repository.get_memory(db, int(memory.id), user_id=1)
        assert await repository.get_memory(db, int(memory.id), user_id=3) is None


@pytest.mark.asyncio
async def test_identical_user_preference_is_not_deduped_across_users():
    async with AsyncSessionLocal() as db:
        first, created_first = await _write(
            db,
            MemoryCandidate(
                scope="user", memory_type="preference",
                content="回答使用中文", confidence=0.9,
                source_kind="user_explicit", user_stated=True,
                evidence_refs=["user_manual"],
            ),
            owner_user_id=1, project_id=None,
        )
        second, created_second = await _write(
            db,
            MemoryCandidate(
                scope="user", memory_type="preference",
                content="回答使用中文", confidence=0.9,
                source_kind="user_explicit", user_stated=True,
                evidence_refs=["user_manual"],
            ),
            owner_user_id=2, project_id=None,
        )
        await db.commit()
        assert created_first and created_second
        assert int(first.id) != int(second.id)


@pytest.mark.asyncio
async def test_conflict_downgrades_new_memory_to_candidate():
    async with AsyncSessionLocal() as db:
        first, _ = await _write(
            db,
            _candidate(memory_type="decision", content="使用 REST 作为内部接口"),
            owner_user_id=1, project_id=101,
        )
        second, _ = await _write(
            db,
            _candidate(memory_type="decision", content="改用 gRPC 作为内部接口"),
            owner_user_id=1, project_id=101,
        )
        await db.commit()
        assert first.status == "active"
        assert second.status == "candidate"
        assert second.extra.get("conflict_with") == [int(first.id)]
        await db.refresh(first)
        # 旧 Active 记忆被标记待复核，而不是被静默覆盖
        assert first.extra.get("needs_review") is True
        assert int(second.id) in (first.extra.get("conflict_with") or [])


@pytest.mark.asyncio
async def test_explicit_supersede_marks_old_superseded():
    async with AsyncSessionLocal() as db:
        old, _ = await _write(
            db,
            _candidate(memory_type="decision", content="旧方案：REST"),
            owner_user_id=1, project_id=101,
        )
        new, _ = await _write(
            db,
            _candidate(
                memory_type="decision", content="新方案：gRPC",
                supersedes_memory_id=int(old.id),
            ),
            owner_user_id=1, project_id=101,
        )
        await db.commit()
        await db.refresh(old)
        assert old.status == "superseded"
        assert old.valid_to is not None
        assert new.status == "active"
        assert new.supersedes_memory_id == int(old.id)

        # 查询当前方案时，旧决策不得作为 Active 事实返回
        from app.services.memory_runtime.retrieval import search_memory

        result = await search_memory(
            db, user_id=1, project_id=101, query="内部接口方案", top_k=5,
        )
        ids = [int(item.memory.id) for item in result.items]
        assert int(old.id) not in ids
        assert int(new.id) in ids


def test_unverified_output_cannot_become_active():
    """Member / 模型未核验输出只能是 Candidate，不能直接成为权威事实。"""
    from app.services.memory_runtime.models import STATUS_CANDIDATE
    from app.services.memory_runtime.writer import decide_initial_status

    unverified = MemoryCandidate(
        scope="project", memory_type="decision",
        content="成员建议改用 GraphQL", confidence=0.99,
        source_kind="run_final", evidence_refs=[],
    )
    assert decide_initial_status(unverified) == STATUS_CANDIDATE

    verified = MemoryCandidate(
        scope="project", memory_type="decision",
        content="测试回执确认改用 GraphQL", confidence=0.9,
        source_kind="test_receipt", evidence_refs=["test:tests/test_api.py"],
    )
    assert decide_initial_status(verified) == "active"


@pytest.mark.asyncio
async def test_feedback_confirm_reject_delete():
    async with AsyncSessionLocal() as db:
        candidate, _ = await _write(
            db,
            _candidate(
                memory_type="technical_finding",
                content="首屏加载耗时约 1.2s",
                confidence=0.6, source_kind="run_final",
                evidence_refs=[],
            ),
            owner_user_id=1, project_id=101,
        )
        await db.commit()
        assert candidate.status == "candidate"

        await apply_feedback(
            db, candidate, action="confirm", user_id=1,
        )
        await db.commit()
        await db.refresh(candidate)
        assert candidate.status == "active"

        await apply_feedback(
            db, candidate, action="reject", user_id=1,
        )
        await db.commit()
        await db.refresh(candidate)
        assert candidate.status == "rejected"

        deleted, _ = await _write(
            db, _candidate(content="待删除的项目事实"), owner_user_id=1, project_id=101,
        )
        await db.commit()
        await apply_feedback(db, deleted, action="delete", user_id=1)
        await db.commit()
        await db.refresh(deleted)
        assert deleted.deleted_at is not None
        assert await repository.get_memory(db, int(deleted.id), user_id=1) is None


@pytest.mark.asyncio
async def test_source_expiry_removes_memories_from_retrieval():
    async with AsyncSessionLocal() as db:
        memory, _ = await _write(
            db, _candidate(content="来源失效测试事实"),
            owner_user_id=1, project_id=101,
            source_conversation_id=999,
        )
        await db.commit()
        assert memory.status == "active"
        count = await repository.expire_by_source(db, conversation_id=999)
        await db.commit()
        assert count >= 1
        await db.refresh(memory)
        assert memory.status == "expired"


def test_user_stated_preference_is_detected_from_user_messages():
    from app.services.memory_runtime.extractor import _memory_user_stated

    assert _memory_user_stated(["以后回答都用中文"], "回答使用中文")
    assert not _memory_user_stated(["今天天气不错"], "回答使用中文")
    assert not _memory_user_stated([], "回答使用中文")


def test_extraction_schema_is_strict():
    parsed = parse_extraction_payload({
        "memories": [{
            "scope": "project", "type": "project_fact",
            "content": "项目使用 PostgreSQL", "confidence": 0.8,
            "evidence_refs": ["config:db"],
        }],
    })
    assert parsed[0].scope == "project"
    with pytest.raises(MemorySchemaError):
        parse_extraction_payload({"memories": [{
            "scope": "project", "type": "preference", "content": "x",
        }]})
    with pytest.raises(MemorySchemaError):
        parse_extraction_payload({"memories": [{
            "scope": "user", "type": "project_fact", "content": "x",
        }]})
    with pytest.raises(MemorySchemaError):
        parse_extraction_payload({"memories": [{
            "scope": "project", "type": "project_fact",
            "content": "x", "confidence": 1.5,
        }]})
    with pytest.raises(MemorySchemaError):
        parse_extraction_payload({"memories": [{
            "scope": "project", "type": "project_fact",
            "content": "生产密钥 api_key=sk-abcdefghijklmnop123456",
            "confidence": 0.9,
        }]})

    decision = parse_extraction_payload({"memories": [{
        "scope": "project", "type": "decision",
        "content": "采用 PostgreSQL", "confidence": 0.9,
        "reason": "并发写入需要行级锁",
        "alternatives": ["SQLite", "MySQL"],
        "applies_to_version": "v2",
        "evidence_refs": ["test:db"],
    }]})[0]
    assert decision.extra["reason"].startswith("并发")
    assert decision.extra["alternatives"] == ["SQLite", "MySQL"]
    assert decision.extra["applies_to_version"] == "v2"
