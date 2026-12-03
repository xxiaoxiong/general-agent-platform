"""长期记忆 Durable Job：入队幂等、CAS 领取、重试与完成（任务书 §5.3.3）。"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import delete

from app.core.database import AsyncSessionLocal, init_db
from app.models.long_term_memory import LongTermMemory, LongTermMemoryJob
from app.services.memory_runtime import repository
from app.services.memory_runtime.worker import LongTermMemoryWorker


@pytest_asyncio.fixture(autouse=True)
async def _db():
    await init_db()
    async with AsyncSessionLocal() as db:
        await db.execute(delete(LongTermMemoryJob))
        await db.execute(delete(LongTermMemory))
        await db.commit()
    yield


@pytest.mark.asyncio
async def test_enqueue_is_idempotent_and_worker_completes_job(monkeypatch):
    async def _fake_extract(db, job):
        return {"extracted": 1, "run_id": job.run_id}

    monkeypatch.setattr(
        "app.services.memory_runtime.worker.extract_run_memories", _fake_extract,
    )
    worker = LongTermMemoryWorker()
    worker.batch = 5

    async with AsyncSessionLocal() as db:
        assert await repository.enqueue_job(
            db, job_key="extract:run:1", job_type="extract_run",
            run_id="run-1", user_id=1,
        )
        assert not await repository.enqueue_job(
            db, job_key="extract:run:1", job_type="extract_run",
            run_id="run-1", user_id=1,
        )
        await db.commit()

    processed = await worker.pump(limit=1)
    assert processed == 1

    async with AsyncSessionLocal() as db:
        job = (await db.execute(
            LongTermMemoryJob.__table__.select().where(LongTermMemoryJob.job_key == "extract:run:1")
        )).first()
        assert job.status == "done"
        assert job.result.get("extracted") == 1
        assert job.attempts == 1


@pytest.mark.asyncio
async def test_claim_recovers_expired_lease_and_retry_policy():
    async with AsyncSessionLocal() as db:
        db.add(LongTermMemoryJob(
            job_key="extract:stale", job_type="extract_run", run_id="run-stale",
            user_id=1, status="processing", attempts=1,
            lease_expires_at=datetime.utcnow() - timedelta(seconds=5),
        ))
        await db.commit()
        job = await repository.claim_next_job(db, lease_seconds=60)
        await db.commit()
        assert job is not None and job.job_key == "extract:stale"
        assert job.attempts == 2

        status = await repository.retry_or_fail_job(
            db, job, error="transient", max_attempts=3,
        )
        await db.commit()
        assert status == "pending"

        status = await repository.retry_or_fail_job(
            db, job, error="permanent", max_attempts=2,
        )
        await db.commit()
        assert status == "failed"


@pytest.mark.asyncio
async def test_expire_owner_job_invalidates_only_that_users_memories():
    from app.services.memory_runtime.retrieval import remove_memory_vector
    from app.services.memory_runtime.worker import LongTermMemoryWorker

    async def _noop(memory_id):
        return None

    import app.services.memory_runtime.retrieval as retrieval_mod

    original = retrieval_mod.remove_memory_vector
    retrieval_mod.remove_memory_vector = _noop
    try:
        async with AsyncSessionLocal() as db:
            db.add_all([
                LongTermMemory(owner_user_id=1, scope="user", memory_type="preference",
                               content="用户1偏好", status="active", content_hash="h1",
                               source_message_ids=[], source_artifact_refs=[],
                               evidence_refs=[], extra={}),
                LongTermMemory(owner_user_id=2, scope="user", memory_type="preference",
                               content="用户2偏好", status="active", content_hash="h2",
                               source_message_ids=[], source_artifact_refs=[],
                               evidence_refs=[], extra={}),
            ])
            await db.commit()
            job = LongTermMemoryJob(
                job_key="expire:owner:1", job_type="expire_owner",
                user_id=1, status="processing", attempts=1,
            )
            db.add(job)
            await db.flush()
            result = await LongTermMemoryWorker._process(db, job)
            await db.commit()
            assert result["expired"] == 1
            rows = (await db.execute(
                LongTermMemory.__table__.select().order_by(LongTermMemory.id)
            )).all()
            assert rows[0].status == "expired"
            assert rows[1].status == "active"
    finally:
        retrieval_mod.remove_memory_vector = original


@pytest.mark.asyncio
async def test_extraction_is_skipped_for_private_document_runs(monkeypatch):
    """私有文档内容不进入长期记忆（任务书 §11）。"""
    from app.core.config import settings
    from app.models.agent import AgentRun

    monkeypatch.setattr(settings, "PROJECT_MEMORY_EXTRACTION_ENABLED", True)
    async with AsyncSessionLocal() as db:
        db.add(AgentRun(
            id="run-doc-private", agent_id=1, thread_id="t-doc", status="completed",
            user_id=1,
            input_payload={"execution_context": {"task_type": "document_generate"}},
        ))
        await db.commit()
        job = LongTermMemoryJob(
            job_key="extract:doc", job_type="extract_run",
            run_id="run-doc-private", user_id=1, status="processing", attempts=1,
        )
        from app.services.memory_runtime.extractor import extract_run_memories

        result = await extract_run_memories(db, job)
    assert result.get("skipped") == "private_document"


class _FakeModel:
    def __init__(self, content: str) -> None:
        self.content = content

    async def ainvoke(self, messages):  # noqa: ANN001
        from langchain_core.messages import AIMessage

        return AIMessage(content=self.content)


@pytest.mark.asyncio
async def test_extraction_resolves_project_and_skips_without_project(monkeypatch):
    """项目会话能沉淀 Project Memory；非项目会话跳过项目作用域而非整批失败。"""
    import json

    from sqlalchemy import select

    from app.core.config import settings
    from app.models.agent import AgentRun, AgentSession
    from app.models.sandbox import Project, ProjectMember
    from app.models.user import User
    from app.services.memory_runtime import extractor as extractor_mod

    monkeypatch.setattr(settings, "PROJECT_MEMORY_EXTRACTION_ENABLED", True)

    async def _fake_index(memory):
        memory.embedding_status = "degraded"
        return "degraded"

    monkeypatch.setattr(
        "app.services.memory_runtime.writer.index_memory", _fake_index,
    )
    project_memory = {
        "scope": "project", "type": "project_fact",
        "content": "项目后端使用 FastAPI 提供 REST 接口",
        "confidence": 0.9, "evidence_refs": ["config:backend/app/main.py"],
    }
    model = _FakeModel(json.dumps(
        {"memories": [project_memory]}, ensure_ascii=False,
    ))

    async def _fake_load_model(run):  # noqa: ANN001
        return model

    monkeypatch.setattr(extractor_mod, "_load_model", _fake_load_model)

    async with AsyncSessionLocal() as db:
        for table in (AgentRun, AgentSession, ProjectMember, Project, User):
            await db.execute(delete(table))
        await db.commit()
        db.add_all([
            User(id=1, username="owner", email="owner@test.local", hashed_password="x"),
            Project(id=101, name="项目A", owner_id=1),
            AgentSession(id=1, agent_id=1, user_id=1, project_id=101, title="项目会话"),
            AgentSession(id=2, agent_id=1, user_id=1, project_id=None, title="普通会话"),
            AgentRun(
                id="run-proj", agent_id=1, session_id=1, thread_id="t-proj",
                status="completed", user_id=1, final_text="已完成",
                input_payload={"messages": [
                    {"role": "user", "content": "项目使用 FastAPI"},
                ]},
            ),
            AgentRun(
                id="run-plain", agent_id=1, session_id=2, thread_id="t-plain",
                status="completed", user_id=1, final_text="已完成",
                input_payload={"messages": [
                    {"role": "user", "content": "随便聊聊"},
                ]},
            ),
        ])
        await db.commit()

        # 入队：项目归属由会话在服务端推导（不依赖模型/客户端传值）
        assert await extractor_mod.enqueue_for_run(
            db, run_id="run-proj", user_id=1, session_id=1,
        )
        job = (await db.execute(select(LongTermMemoryJob).where(
            LongTermMemoryJob.job_key == "extract:run_terminal:run-proj",
        ))).scalar_one()
        assert int(job.project_id) == 101

        result = await extractor_mod.extract_run_memories(db, job)
        await db.commit()
        assert result["project_id"] == 101
        rows = (await db.execute(select(LongTermMemory))).scalars().all()
        assert len(rows) == 1 and int(rows[0].project_id) == 101

        # 无项目会话：项目作用域候选被跳过，不使整批提取失败
        assert await extractor_mod.enqueue_for_run(
            db, run_id="run-plain", user_id=1, session_id=2,
        )
        plain_job = (await db.execute(select(LongTermMemoryJob).where(
            LongTermMemoryJob.job_key == "extract:run_terminal:run-plain",
        ))).scalar_one()
        assert plain_job.project_id is None
        plain_result = await extractor_mod.extract_run_memories(db, plain_job)
        await db.commit()
        assert plain_result["skipped_project_scope"] == 1
        assert len((await db.execute(
            select(LongTermMemory)
        )).scalars().all()) == 1
