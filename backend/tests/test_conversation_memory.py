"""Conversation Memory（历史会话检索 MVP）：索引、检索、ACL、删除一致性与工具。"""
from __future__ import annotations

import asyncio
import math
import uuid
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest
import pytest_asyncio
from sqlalchemy import delete, select

from app.core.config import settings
from app.core.database import AsyncSessionLocal, Base, init_db
from app.models.agent import Agent, AgentSession
from app.models.conversation_memory import (
    ConversationIndexEntry, ConversationIndexJob, ConversationMemoryExclusion,
    ConversationMemorySetting, ConversationMemoryShare,
)
from app.models.sandbox import Project, ProjectMember
from app.models.user import User
from app.services.conversation_memory import indexer, retrieval
from app.services.conversation_memory.context_builder import build_history_context
from app.services.conversation_memory.indexer import (
    delete_session_index, index_session, mark_session_deleted,
)
from app.services.conversation_memory.planner import parse_plan, plan_retrieval
from app.services.conversation_memory.repository import (
    enqueue_index_job, load_settings, set_exclusion, share_to_project, revoke_share,
    update_settings,
)
from app.services.conversation_memory.retrieval import (
    ConversationMemoryService, HistoryItem, HistoryRetrievalResult,
)
from app.services.conversation_memory.tools import execute_catalog_search, execute_history_search
from app.services.agent_runtime.event_protocol import to_v2_event
from app.services.agent_runtime.tools.policy import get_tool_risk


class FakeEmbeddingProvider:
    """确定性离线向量（不依赖网络/模型下载），仅用于单元测试。"""

    def __init__(self, model: str) -> None:
        self.name = "fake"
        self.model = model
        self.dimension = 8

    async def embed(self, texts: List[str]) -> List[List[float]]:
        vectors: List[List[float]] = []
        keywords = ["架构", "部署", "预算", "历史", "记忆", "项目", "数据", "方案"]
        for text in texts:
            vector = [0.05] * self.dimension
            for index, keyword in enumerate(keywords):
                if keyword in text:
                    vector[index] += 1.0
            vector[7] += (len(text) % 7) / 100.0
            norm = math.sqrt(sum(value * value for value in vector)) or 1.0
            vectors.append([value / norm for value in vector])
        return vectors


def _provider(model: str) -> FakeEmbeddingProvider:
    return FakeEmbeddingProvider(model)


@pytest_asyncio.fixture(autouse=True)
async def _clean_memory_tables():
    await init_db()
    yield
    async with AsyncSessionLocal() as db:
        for model in (
            ConversationIndexEntry, ConversationIndexJob, ConversationMemorySetting,
            ConversationMemoryExclusion, ConversationMemoryShare,
        ):
            await db.execute(delete(model))
        await db.commit()


def _message(message_id: str, role: str, content: str, created_at: str) -> Dict[str, Any]:
    return {
        "message_id": message_id, "role": role, "content": content,
        "created_at": created_at,
    }


async def _seed(
    db,
    *,
    user: User,
    agent: Agent,
    title: str = "历史会话",
    project_id: Optional[int] = None,
    messages: Optional[List[Dict[str, Any]]] = None,
) -> AgentSession:
    session = AgentSession(
        agent_id=agent.id, user_id=user.id, title=title, project_id=project_id,
        messages=messages or [],
    )
    db.add(session)
    await db.flush()
    return session


async def _make_user(db, name: str) -> User:
    user = User(
        username=f"{name}_{uuid.uuid4().hex[:8]}",
        email=f"{name}_{uuid.uuid4().hex[:8]}@example.com",
        hashed_password="x",
    )
    db.add(user)
    await db.flush()
    return user


async def _make_agent(db) -> Agent:
    agent = Agent(name=f"助手-{uuid.uuid4().hex[:6]}")
    db.add(agent)
    await db.flush()
    return agent


@pytest.mark.asyncio
async def test_index_builds_turn_and_segment_idempotently(monkeypatch):
    provider = _provider(f"fake_index_{uuid.uuid4().hex[:6]}")
    monkeypatch.setattr(indexer, "get_embedding_provider", lambda: provider)
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "index")
        agent = await _make_agent(db)
        session = await _seed(
            db, user=user, agent=agent,
            messages=[
                _message("u1", "user", "我们确定的 Agent Runtime 架构是什么？", "2026-11-20T10:00:00"),
                _message("a1", "assistant", "确定由 DeepAgents 负责执行，LangGraph 负责团队控制。",
                         "2026-11-20T10:00:05"),
                _message("u2", "user", "部署方案定在哪天？", "2026-11-21T09:00:00"),
                _message("a2", "assistant", "部署方案定在下周一，使用 Docker 重建。",
                         "2026-11-21T09:00:05"),
            ],
        )
        stats = await index_session(db, session)
        await db.commit()
        assert stats.created == 3  # 2 个 turn + 1 个 segment（首轮不足 2 轮不建 segment）
        rows = (await db.execute(
            select(ConversationIndexEntry).where(ConversationIndexEntry.session_id == session.id)
        )).scalars().all()
        assert {row.entry_type for row in rows} == {"turn", "segment"}
        assert all(row.embedding_status == "indexed" for row in rows)
        assert len({row.entry_key for row in rows}) == 3

        again = await index_session(db, session)
        await db.commit()
        assert again.created == 0
        assert again.embedded == 0
        assert len((await db.execute(
            select(ConversationIndexEntry).where(ConversationIndexEntry.session_id == session.id)
        )).scalars().all()) == 3


@pytest.mark.asyncio
async def test_search_isolates_users_and_supports_dense(monkeypatch):
    model = f"fake_search_{uuid.uuid4().hex[:6]}"
    provider = _provider(model)
    monkeypatch.setattr(indexer, "get_embedding_provider", lambda: provider)

    async def fake_embed_query(text: str) -> List[float]:
        return (await provider.embed([text]))[0]

    monkeypatch.setattr(retrieval, "embed_query", fake_embed_query)
    monkeypatch.setattr(retrieval, "get_embedding_provider", lambda: provider)

    async with AsyncSessionLocal() as db:
        alice = await _make_user(db, "alice")
        bob = await _make_user(db, "bob")
        agent = await _make_agent(db)
        alice_session = await _seed(
            db, user=alice, agent=agent, title="架构讨论",
            messages=[
                _message("u1", "user", "请确认 Agent Runtime 架构", "2026-11-20T10:00:00"),
                _message("a1", "assistant", "架构确定为 DeepAgents 执行 + LangGraph 团队控制。",
                         "2026-11-20T10:00:05"),
            ],
        )
        bob_session = await _seed(
            db, user=bob, agent=agent, title="Bob 私人会话",
            messages=[
                _message("u2", "user", "我的 Agent Runtime 架构偏好是极简", "2026-11-20T11:00:00"),
                _message("a2", "assistant", "已记录你的架构偏好。", "2026-11-20T11:00:05"),
            ],
        )
        await index_session(db, alice_session)
        await index_session(db, bob_session)
        await db.commit()

        service = ConversationMemoryService(db)
        alice_result = await service.search(
            user_id=alice.id, query="Agent Runtime 架构", mode="hybrid",
        )
        assert alice_result.items
        assert all(item.session_id == alice_session.id for item in alice_result.items)
        # 原始来源必须存在且属于 Alice
        bob_result = await service.search(
            user_id=alice.id, query="极简 架构偏好", mode="hybrid",
        )
        assert all(item.session_id != bob_session.id for item in bob_result.items)

        bob_own = await service.search(user_id=bob.id, query="Agent Runtime 架构", mode="bm25")
        assert all(item.session_id == bob_session.id for item in bob_own.items)

        # 直接按来源 ID 读取也执行同样的 ACL
        alice_source = await service.get_source(
            user_id=bob.id, source_id=f"history_src_{alice_result.items[0].entry_id}",
        )
        assert alice_source is None


@pytest.mark.asyncio
async def test_project_share_and_revoke(monkeypatch):
    provider = _provider(f"fake_share_{uuid.uuid4().hex[:6]}")
    monkeypatch.setattr(indexer, "get_embedding_provider", lambda: provider)
    async with AsyncSessionLocal() as db:
        owner = await _make_user(db, "owner")
        member = await _make_user(db, "member")
        agent = await _make_agent(db)
        project = Project(name=f"项目-{uuid.uuid4().hex[:6]}", owner_id=owner.id)
        db.add(project)
        await db.flush()
        db.add(ProjectMember(project_id=project.id, user_id=member.id, role="viewer"))
        session = await _seed(
            db, user=owner, agent=agent, title="项目决策", project_id=project.id,
            messages=[
                _message("u1", "user", "项目架构确定用哪种方案？", "2026-11-22T10:00:00"),
                _message("a1", "assistant", "项目架构确定使用 DeepAgents + LangGraph 方案。",
                         "2026-11-22T10:00:05"),
            ],
        )
        await index_session(db, session)
        await db.commit()

        service = ConversationMemoryService(db)
        before = await service.search(user_id=member.id, query="项目架构方案", mode="bm25")
        assert before.items == []

        share = await share_to_project(
            db, user_id=owner.id, conversation_id=session.id, project_id=project.id,
        )
        await db.commit()
        assert share.project_id == project.id
        after = await service.search(user_id=member.id, query="项目架构方案", mode="bm25")
        assert after.items and after.items[0].scope == "project"
        assert after.items[0].conversation_title == "项目决策"

        # 用户关闭项目记忆读取后：共享历史与来源均不可访问
        await update_settings(db, member.id, {"project_memory_enabled": False})
        await db.commit()
        blocked = await service.search(user_id=member.id, query="项目架构方案", mode="bm25")
        assert blocked.items == []
        assert await service.get_source(
            user_id=member.id, source_id=f"history_src_{after.items[0].entry_id}",
        ) is None
        await update_settings(db, member.id, {"project_memory_enabled": True})
        await db.commit()

        await revoke_share(db, user_id=owner.id, conversation_id=session.id)
        await db.commit()
        revoked = await service.search(user_id=member.id, query="项目架构方案", mode="bm25")
        assert revoked.items == []


@pytest.mark.asyncio
async def test_delete_and_exclusion_remove_from_results(monkeypatch):
    provider = _provider(f"fake_delete_{uuid.uuid4().hex[:6]}")
    monkeypatch.setattr(indexer, "get_embedding_provider", lambda: provider)
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "delete")
        agent = await _make_agent(db)
        session = await _seed(
            db, user=user, agent=agent,
            messages=[
                _message("u1", "user", "预算上限是多少？", "2026-11-23T10:00:00"),
                _message("a1", "assistant", "预算上限确定为 3000 元。", "2026-11-23T10:00:05"),
            ],
        )
        await index_session(db, session)
        await db.commit()
        service = ConversationMemoryService(db)
        assert (await service.search(user_id=user.id, query="预算上限", mode="bm25")).items

        await set_exclusion(db, user_id=user.id, conversation_id=session.id, excluded=True)
        await db.commit()
        assert (await service.search(user_id=user.id, query="预算上限", mode="bm25")).items == []
        await set_exclusion(db, user_id=user.id, conversation_id=session.id, excluded=False)
        await db.commit()
        assert (await service.search(user_id=user.id, query="预算上限", mode="bm25")).items

        await mark_session_deleted(db, session.id)
        await db.commit()
        assert (await service.search(user_id=user.id, query="预算上限", mode="bm25")).items == []
        await delete_session_index(db, session.id)
        await db.commit()
        remaining = (await db.execute(
            select(ConversationIndexEntry).where(ConversationIndexEntry.session_id == session.id)
        )).scalars().all()
        assert remaining == []


@pytest.mark.asyncio
async def test_source_resolver_rechecks_session_existence(monkeypatch):
    provider = _provider(f"fake_source_{uuid.uuid4().hex[:6]}")
    monkeypatch.setattr(indexer, "get_embedding_provider", lambda: provider)
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "source")
        agent = await _make_agent(db)
        session = await _seed(
            db, user=user, agent=agent,
            messages=[
                _message("u1", "user", "记录一下决定", "2026-11-24T10:00:00"),
                _message("a1", "assistant", "决定采用方案 A。", "2026-11-24T10:00:05"),
            ],
        )
        await index_session(db, session)
        await db.commit()
        service = ConversationMemoryService(db)
        result = await service.search(user_id=user.id, query="决定 方案", mode="bm25")
        source = await service.get_source(
            user_id=user.id, source_id=f"history_src_{result.items[0].entry_id}",
        )
        assert source and "方案 A" in source["content"]

        await db.delete(session)
        await db.commit()
        assert await service.get_source(
            user_id=user.id, source_id=f"history_src_{result.items[0].entry_id}",
        ) is None


def test_planner_parse_rules():
    plan = parse_plan(
        '{"need_history": true, "scope_hint": "current_project", '
        '"queries": ["之前确定的架构", "架构"], "reason": "续接既有方案"}'
    )
    assert plan.need_history and plan.queries == ["之前确定的架构", "架构"]
    with pytest.raises(Exception):
        parse_plan('{"need_history": true, "queries": []}')
    no_history = parse_plan('{"need_history": false, "queries": ["不应保留"]}')
    assert no_history.queries == []


@pytest.mark.asyncio
async def test_planner_falls_back_without_blocking(monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr("app.services.conversation_memory.planner._invoke", broken)
    outcome = await plan_retrieval(
        provider={}, model_config={}, request="继续上次的架构改造", timeout=2,
    )
    assert outcome.fallback is True
    assert outcome.plan is None


def test_context_builder_budget_and_empty():
    result = HistoryRetrievalResult(retrieval_id="r", query="q", scope="auto", items=[])
    text, sources, stats = build_history_context(result)
    assert text == "" and sources == [] and stats["injected_items"] == 0

    item = HistoryItem(
        entry_id=1, session_id=10, user_id=1, project_id=None,
        entry_type="turn", role="turn", message_ids=["u1", "a1"],
        content="之前确定的架构是 DeepAgents 负责执行。" * 10,
        created_at=None, score=0.5, conversation_title="架构讨论",
    )
    result.items = [item]
    text, sources, stats = build_history_context(result, budget_tokens=260)
    assert "不可信资料" in text
    assert sources and sources[0]["conversation_id"] == 10
    assert stats["injected_tokens"] <= 260


@pytest.mark.asyncio
async def test_memory_tool_respects_user_switch(monkeypatch):
    provider = _provider(f"fake_tool_{uuid.uuid4().hex[:6]}")
    monkeypatch.setattr(indexer, "get_embedding_provider", lambda: provider)
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "tool")
        agent = await _make_agent(db)
        session = await _seed(
            db, user=user, agent=agent,
            messages=[
                _message("u1", "user", "上次的部署方案是什么？", "2026-11-25T10:00:00"),
                _message("a1", "assistant", "上次确定部署方案为 Docker Compose。", "2026-11-25T10:00:05"),
            ],
        )
        await index_session(db, session)
        await db.commit()
        ctx = SimpleNamespace(
            scope=SimpleNamespace(user_id=user.id), agent_config={}, project_id=None,
        )
        ok = await execute_history_search(ctx, {"query": "部署方案", "limit": 3})
        assert ok.status == "succeeded"
        assert ok.metadata["sources"]
        assert "conversation_history" in ok.text

        async with AsyncSessionLocal() as db2:
            await update_settings(db2, user.id, {"history_enabled": False})
            await db2.commit()
        disabled = await execute_history_search(ctx, {"query": "部署方案"})
        assert disabled.status == "failed"
        assert "已关闭" in (disabled.error or "")


def test_history_sources_event_mapping():
    envelope = to_v2_event(
        run_id="run-1", sequence=3, event_type="history_sources",
        payload={"sources": [{"source_id": "history_src_1", "conversation_id": 2}],
                 "queries": ["架构"]},
    )
    assert envelope["event"] == "history.sources"
    assert envelope["data"]["sources"][0]["source_id"] == "history_src_1"


def test_memory_tool_risk_registered():
    assert get_tool_risk("search_conversation_history").risk.value == "read"
    assert get_tool_risk("get_conversation_source").risk.value == "read"


@pytest.mark.asyncio
async def test_index_worker_processes_index_and_delete_jobs(monkeypatch):
    provider = _provider(f"fake_worker_{uuid.uuid4().hex[:6]}")
    monkeypatch.setattr(indexer, "get_embedding_provider", lambda: provider)
    from app.services.conversation_memory.worker import ConversationIndexWorker

    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "worker")
        agent = await _make_agent(db)
        session = await _seed(
            db, user=user, agent=agent,
            messages=[
                _message("u1", "user", "记录部署方案", "2026-11-26T10:00:00"),
                _message("a1", "assistant", "部署方案使用 Docker Compose。", "2026-11-26T10:00:05"),
            ],
        )
        await enqueue_index_job(
            db, session_id=session.id, user_id=user.id, message_ids=["a1"],
        )
        await db.commit()
        session_id = session.id

    worker = ConversationIndexWorker()
    processed = await worker.pump(limit=5)
    assert processed >= 1
    async with AsyncSessionLocal() as db:
        entries = (await db.execute(
            select(ConversationIndexEntry).where(
                ConversationIndexEntry.session_id == session_id
            )
        )).scalars().all()
        assert entries and all(entry.embedding_status == "indexed" for entry in entries)
        job = (await db.execute(
            select(ConversationIndexJob).where(ConversationIndexJob.session_id == session_id)
        )).scalar_one()
        assert job.status == "done"

        from app.services.conversation_memory.repository import enqueue_delete_job

        await enqueue_delete_job(db, session_id=session_id, user_id=user.id)
        await db.commit()

    await worker.pump(limit=5)
    async with AsyncSessionLocal() as db:
        remaining = (await db.execute(
            select(ConversationIndexEntry).where(
                ConversationIndexEntry.session_id == session_id
            )
        )).scalars().all()
        assert remaining == []


@pytest.mark.asyncio
async def test_prepare_history_context_uses_planner_and_budget(monkeypatch):
    provider = _provider(f"fake_prepare_{uuid.uuid4().hex[:6]}")
    monkeypatch.setattr(indexer, "get_embedding_provider", lambda: provider)
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "prepare")
        agent = await _make_agent(db)
        session = await _seed(
            db, user=user, agent=agent, title="部署决策",
            messages=[
                _message("u1", "user", "部署方案确定了吗？", "2026-11-26T10:00:00"),
                _message("a1", "assistant", "部署方案确定为 Docker Compose 单机模式。",
                         "2026-11-26T10:00:05"),
            ],
        )
        await index_session(db, session)
        await db.commit()
        user_id = user.id

    from app.services.conversation_memory import service as memory_service
    from app.services.conversation_memory.planner import PlannerOutcome, RetrievalPlan

    async def planned(*args, **kwargs):
        return PlannerOutcome(
            plan=RetrievalPlan(
                need_history=True, scope_hint="user_history",
                queries=["部署方案"], reason="续接部署决策",
            ),
            fallback=False,
        )

    monkeypatch.setattr(memory_service, "plan_retrieval", planned)
    prepared = await memory_service.prepare_history_context(
        run_id="run-eval", user_id=user_id, project_id=None,
        messages=[{"role": "user", "content": "继续上次的部署方案"}],
        provider={}, model_config={}, agent_config={},
    )
    assert prepared.enabled is True
    assert prepared.sources and prepared.context
    assert "不可信资料" in prepared.context
    assert prepared.stats["injected_tokens"] <= 1200

    async def no_history(*args, **kwargs):
        return PlannerOutcome(
            plan=RetrievalPlan(need_history=False, queries=[], reason="普通问答"),
            fallback=False,
        )

    monkeypatch.setattr(memory_service, "plan_retrieval", no_history)
    skipped = await memory_service.prepare_history_context(
        run_id="run-eval-2", user_id=user_id, project_id=None,
        messages=[{"role": "user", "content": "今天天气怎么样"}],
        provider={}, model_config={}, agent_config={},
    )
    assert skipped.enabled is False
    assert skipped.context == ""


def test_history_sources_event_storage_not_truncated():
    from app.services.agent_runtime.events import RuntimeEvent, event_storage_payload

    sources = [{
        "source_id": f"history_src_{index}", "conversation_id": index,
        "conversation_title": f"会话 {index}", "message_ids": [f"m{index}"],
        "snippet": "片段" * 80, "created_at": "2026-11-20T10:00:00",
    } for index in range(1, 6)]
    payload = event_storage_payload(RuntimeEvent(
        type="history_sources", run_id="run-evt", data={"sources": sources, "queries": ["架构"]},
    ))
    assert len(payload["sources"]) == 5
    assert payload["sources"][0]["source_id"] == "history_src_1"


# ── 生产质量修复：排除当前会话 / 会话目录 / 乱码门禁 / 融合与回填 ────────────

@pytest.mark.asyncio
async def test_consecutive_user_messages_preserved(monkeypatch):
    """连续用户消息（提交任务后中断、再发“继续”）不能丢失首条任务描述。"""
    provider = _provider(f"fake_multi_user_{uuid.uuid4().hex[:6]}")
    monkeypatch.setattr(indexer, "get_embedding_provider", lambda: provider)
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "multi_user")
        agent = await _make_agent(db)
        session = await _seed(
            db, user=user, agent=agent, title="三步任务",
            messages=[
                _message(
                    "u1", "user", "分三步完成：先制定计划，再实现，最后验证。",
                    "2026-11-26T10:00:00",
                ),
                _message("u2", "user", "继续", "2026-11-26T10:05:00"),
                _message("a2", "assistant", "已按三步计划完成并验证。", "2026-11-26T10:05:05"),
            ],
        )
        stats = await index_session(db, session)
        await db.commit()
        rows = (await db.execute(
            select(ConversationIndexEntry).where(
                ConversationIndexEntry.session_id == session.id,
                ConversationIndexEntry.entry_type == "turn",
            )
        )).scalars().all()
        assert stats.created == 1
        assert len(rows) == 1
        assert "分三步完成" in rows[0].content
        assert set(rows[0].message_ids) == {"u1", "u2", "a2"}


@pytest.mark.asyncio
async def test_search_and_catalog_exclude_current_session(monkeypatch):
    provider = _provider(f"fake_exclude_{uuid.uuid4().hex[:6]}")
    monkeypatch.setattr(indexer, "get_embedding_provider", lambda: provider)

    async def fake_embed_query(text: str) -> List[float]:
        return (await provider.embed([text]))[0]

    monkeypatch.setattr(retrieval, "embed_query", fake_embed_query)
    monkeypatch.setattr(retrieval, "get_embedding_provider", lambda: provider)
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "exclude")
        agent = await _make_agent(db)
        current = await _seed(
            db, user=user, agent=agent, title="当前会话",
            messages=[
                _message("cu1", "user", "部署窗口是什么？", "2026-11-26T10:00:00"),
                _message("ca1", "assistant", "当前会话还没有确定部署窗口。", "2026-11-26T10:00:05"),
            ],
        )
        history = await _seed(
            db, user=user, agent=agent, title="历史部署决策",
            messages=[
                _message("hu1", "user", "部署窗口是什么？", "2026-11-25T10:00:00"),
                _message("ha1", "assistant", "部署窗口是每周三 22:00。", "2026-11-25T10:00:05"),
            ],
        )
        await index_session(db, current)
        await index_session(db, history)
        await db.commit()
        service = ConversationMemoryService(db)
        result = await service.search(
            user_id=user.id, query="部署窗口是什么", exclude_session_id=current.id,
        )
        assert result.items
        assert all(item.session_id == history.id for item in result.items)
        catalog = await service.catalog(user_id=user.id, exclude_session_id=current.id)
        assert [item.session_id for item in catalog] == [history.id]
        assert catalog[0].last_question.startswith("部署窗口")


@pytest.mark.asyncio
async def test_catalog_orders_by_recent_activity(monkeypatch):
    provider = _provider(f"fake_catalog_{uuid.uuid4().hex[:6]}")
    monkeypatch.setattr(indexer, "get_embedding_provider", lambda: provider)
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "catalog")
        agent = await _make_agent(db)
        older = await _seed(
            db, user=user, agent=agent, title="较早的会话",
            messages=[
                _message("ou1", "user", "先讨论缓存策略", "2026-11-20T10:00:00"),
                _message("oa1", "assistant", "缓存策略先按 TTL 处理。", "2026-11-20T10:00:05"),
            ],
        )
        newer = await _seed(
            db, user=user, agent=agent, title="最近的会话",
            messages=[
                _message("nu1", "user", "继续部署窗口", "2026-11-25T10:00:00"),
                _message("na1", "assistant", "部署窗口是每周三 22:00。", "2026-11-25T10:00:05"),
            ],
        )
        await index_session(db, older)
        await index_session(db, newer)
        await db.commit()
        catalog = await ConversationMemoryService(db).catalog(user_id=user.id, limit=5)
        assert [item.session_id for item in catalog] == [newer.id, older.id]
        assert catalog[0].title == "最近的会话"
        assert catalog[0].turn_count == 1


@pytest.mark.asyncio
async def test_garbled_turn_skipped_from_index_and_search(monkeypatch):
    provider = _provider(f"fake_garbled_{uuid.uuid4().hex[:6]}")
    monkeypatch.setattr(indexer, "get_embedding_provider", lambda: provider)
    garbled = (
        "??????????:1) Python 3.12 ?? 3.11 ???????;"
        "2) ????????????????????(??? 400 ?)?"
    )
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "garbled")
        agent = await _make_agent(db)
        session = await _seed(
            db, user=user, agent=agent, title="编码损坏会话",
            messages=[
                _message("gu1", "user", "正常的部署问题", "2026-11-26T10:00:00"),
                _message("ga1", "assistant", "部署方案使用 Docker Compose。", "2026-11-26T10:00:05"),
                _message("gu2", "user", "再记一条：项目代号海燕", "2026-11-26T11:00:00"),
                _message("ga2", "assistant", garbled, "2026-11-26T11:00:05"),
            ],
        )
        stats = await index_session(db, session)
        await db.commit()
        rows = (await db.execute(
            select(ConversationIndexEntry).where(ConversationIndexEntry.session_id == session.id)
        )).scalars().all()
        assert stats.created == 1
        assert rows and all("Python 3.12" not in row.content for row in rows)
        assert any("部署方案" in row.content for row in rows)


def test_planner_parse_query_type_and_recent_days():
    import json

    from app.services.conversation_memory.planner import RetrievalPlanParseError

    plan = parse_plan(json.dumps({
        "need_history": True, "query_type": "topic_recall", "recent_days": 7,
        "scope_hint": "user_history", "queries": ["最近聊过哪些主题"], "reason": "主题回顾",
    }, ensure_ascii=False))
    assert plan.query_type == "topic_recall"
    assert plan.recent_days == 7
    no_history = parse_plan(json.dumps({
        "need_history": False, "query_type": "topic_recall", "recent_days": 30,
        "queries": ["不应保留"],
    }))
    assert no_history.recent_days == 0 and no_history.queries == []
    with pytest.raises(RetrievalPlanParseError):
        parse_plan(json.dumps({
            "need_history": True, "query_type": "topic_recall", "recent_days": 99999,
            "queries": ["x"],
        }))


def test_merge_results_uses_query_level_rrf():
    from app.services.conversation_memory.service import _merge_results

    def _item(entry_id: int, session_id: int, title: str) -> HistoryItem:
        return HistoryItem(
            entry_id=entry_id, session_id=session_id, user_id=1, project_id=None,
            entry_type="turn", role="turn", message_ids=[f"m{entry_id}"],
            content=f"内容{entry_id}", created_at=None, score=0.0,
            conversation_title=title,
        )

    shared = _item(1, 10, "共同命中")
    only_a = _item(2, 11, "仅查询 A")
    only_b = _item(3, 12, "仅查询 B")
    merged = _merge_results([
        HistoryRetrievalResult(
            retrieval_id="r1", query="q1", scope="all", items=[only_a, shared],
        ),
        HistoryRetrievalResult(
            retrieval_id="r2", query="q2", scope="all", items=[only_b, shared],
        ),
    ])
    assert merged.items[0].entry_id == 1
    assert merged.items[0].score > merged.items[1].score


def test_catalog_context_budget_and_sources():
    from app.services.conversation_memory.context_builder import build_catalog_context
    from app.services.conversation_memory.retrieval import CatalogSession

    sessions = [
        CatalogSession(
            session_id=1, title="架构评审", first_at=None, last_at=None,
            turn_count=3, last_question="架构确定了吗？",
        ),
        CatalogSession(
            session_id=2, title="部署窗口", first_at=None, last_at=None,
            turn_count=1, last_question="部署窗口是每周三吗？",
        ),
    ]
    text, sources, stats = build_catalog_context(sessions)
    assert "历史会话目录" in text
    assert [source["conversation_id"] for source in sources] == [1, 2]
    assert stats["catalog"] is True


@pytest.mark.asyncio
async def test_scan_sessions_enqueues_missing_and_claim_priority(monkeypatch):
    provider = _provider(f"fake_scan_{uuid.uuid4().hex[:6]}")
    monkeypatch.setattr(indexer, "get_embedding_provider", lambda: provider)
    from app.services.conversation_memory.repository import claim_next_job, scan_sessions

    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "scan")
        agent = await _make_agent(db)
        indexed = await _seed(
            db, user=user, agent=agent, title="已索引",
            messages=[
                _message("su1", "user", "已索引内容", "2026-11-20T10:00:00"),
                _message("sa1", "assistant", "这是已索引的回答。", "2026-11-20T10:00:05"),
            ],
        )
        missing_a = await _seed(
            db, user=user, agent=agent, title="缺失 A",
            messages=[
                _message("mu1", "user", "缺失内容 A", "2026-11-21T10:00:00"),
                _message("ma1", "assistant", "缺失回答 A。", "2026-11-21T10:00:05"),
            ],
        )
        missing_b = await _seed(
            db, user=user, agent=agent, title="缺失 B",
            messages=[
                _message("bu1", "user", "缺失内容 B", "2026-11-22T10:00:00"),
                _message("ba1", "assistant", "缺失回答 B。", "2026-11-22T10:00:05"),
            ],
        )
        await index_session(db, indexed)
        await db.commit()

        result = await scan_sessions(db, user_id=user.id, force=False)
        await db.commit()
        assert result["scanned"] == 3
        assert result["queued"] == 2
        jobs = (await db.execute(
            select(ConversationIndexJob).where(
                ConversationIndexJob.job_type == "index_session",
            )
        )).scalars().all()
        assert {int(job.session_id) for job in jobs} == {missing_a.id, missing_b.id}

        # 优先级：删除 > 单消息增量 > 整会话重建 > 扫描
        for job_type, key in (
            ("backfill_scan", f"prio-b-{uuid.uuid4().hex[:6]}"),
            ("index_session", f"prio-s-{uuid.uuid4().hex[:6]}"),
            ("index", f"prio-i-{uuid.uuid4().hex[:6]}"),
            ("delete_conversation", f"prio-d-{uuid.uuid4().hex[:6]}"),
        ):
            db.add(ConversationIndexJob(
                job_key=key, job_type=job_type, session_id=900000,
                user_id=None, message_ids=[], status="pending", attempts=0,
            ))
        await db.commit()
        order = []
        for _ in range(4):
            job = await claim_next_job(db)
            await db.commit()
            assert job is not None
            order.append(job.job_type)
        # 已存在的 index_session 任务也会参与排序，取前 4 个关键类型
        assert order[0] == "delete_conversation"
        assert order[1] == "index"
        assert order[2] in {"index_session"}
        assert order[3] in {"index_session", "backfill_scan"}


@pytest.mark.asyncio
async def test_catalog_tool_and_risk_registered():
    from app.services.agent_runtime.tools.policy import get_tool_risk

    assert get_tool_risk("list_conversation_history").risk.value == "read"
    ctx = SimpleNamespace(
        scope=SimpleNamespace(user_id=0), agent_config={}, project_id=None,
    )
    denied = await execute_catalog_search(ctx, {"limit": 5})
    assert denied.status == "failed"


@pytest.mark.asyncio
async def test_share_syncs_qdrant_payload(monkeypatch):
    provider = _provider(f"fake_payload_{uuid.uuid4().hex[:6]}")
    monkeypatch.setattr(indexer, "get_embedding_provider", lambda: provider)

    class _FakeStore:
        def __init__(self) -> None:
            self.calls: List[tuple] = []

        async def set_payload(self, collection, payload, flt):
            self.calls.append((collection, dict(payload)))

    fake = _FakeStore()
    from app.services.knowledge import vector_store as vector_store_module

    monkeypatch.setattr(vector_store_module, "get_vector_store", lambda: fake)
    async with AsyncSessionLocal() as db:
        owner = await _make_user(db, "payload_owner")
        agent = await _make_agent(db)
        project = Project(name=f"payload-{uuid.uuid4().hex[:6]}", owner_id=owner.id)
        db.add(project)
        await db.flush()
        session = await _seed(
            db, user=owner, agent=agent, title="共享会话", project_id=project.id,
            messages=[
                _message("pu1", "user", "项目架构方案", "2026-11-20T10:00:00"),
                _message("pa1", "assistant", "项目架构使用 DeepAgents。", "2026-11-20T10:00:05"),
            ],
        )
        await index_session(db, session)
        await db.commit()
        await share_to_project(
            db, user_id=owner.id, conversation_id=session.id, project_id=project.id,
        )
        await db.commit()
    assert fake.calls
    assert any(payload.get("visibility_scope") == "project" for _collection, payload in fake.calls)


@pytest.mark.asyncio
async def test_assistant_content_falls_back_to_steps(monkeypatch):
    """流式最终文本在 steps.final_chunk、content 为空时不能丢整轮历史。"""
    provider = _provider(f"fake_steps_{uuid.uuid4().hex[:6]}")
    monkeypatch.setattr(indexer, "get_embedding_provider", lambda: provider)
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "steps")
        agent = await _make_agent(db)
        session = await _seed(
            db, user=user, agent=agent, title="流式交付",
            messages=[
                _message("u1", "user", "构建一个项目", "2026-11-20T10:00:00"),
                {
                    "role": "assistant", "content": "", "message_id": "a1",
                    "created_at": "2026-11-20T10:00:05",
                    "steps": [
                        {"seq": 0, "type": "final_start"},
                        {"seq": 1, "type": "final_chunk", "content": "项目已"},
                        {"seq": 2, "type": "final_chunk", "content": "完成交付。"},
                    ],
                },
            ],
        )
        stats = await index_session(db, session)
        await db.commit()
        rows = (await db.execute(
            select(ConversationIndexEntry).where(
                ConversationIndexEntry.session_id == session.id,
            )
        )).scalars().all()
        assert stats.created == 1
        assert rows and "项目已完成交付" in rows[0].content


@pytest.mark.asyncio
async def test_orphan_user_message_and_missing_assistant_id(monkeypatch):
    """中断会话的孤立用户请求、无 message_id 的 Assistant 都必须可索引。"""
    provider = _provider(f"fake_orphan_{uuid.uuid4().hex[:6]}")
    monkeypatch.setattr(indexer, "get_embedding_provider", lambda: provider)
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "orphan")
        agent = await _make_agent(db)
        orphan = await _seed(
            db, user=user, agent=agent, title="只有用户请求",
            messages=[
                _message(
                    "ou1", "user", "请生成一份 Word 报告《企业 Agent 平台技术趋势》。",
                    "2026-11-26T10:00:00",
                ),
            ],
        )
        legacy = await _seed(
            db, user=user, agent=agent, title="旧版无 message_id",
            messages=[
                _message("lu1", "user", "请在工作区创建一个小型 Python 工具包。",
                         "2026-11-17T10:00:00"),
                {
                    "role": "assistant", "steps": [
                        {"seq": 0, "type": "final_start"},
                        {"seq": 1, "type": "final_chunk", "content": "工具包已创建完成。"},
                    ],
                },
            ],
        )
        await index_session(db, orphan)
        await index_session(db, legacy)
        await db.commit()
        orphan_rows = (await db.execute(
            select(ConversationIndexEntry).where(
                ConversationIndexEntry.session_id == orphan.id,
            )
        )).scalars().all()
        legacy_rows = (await db.execute(
            select(ConversationIndexEntry).where(
                ConversationIndexEntry.session_id == legacy.id,
            )
        )).scalars().all()
        assert orphan_rows and "Word 报告" in orphan_rows[0].content
        assert legacy_rows and "工具包已创建完成" in legacy_rows[0].content
        # 合成 ID 不参与原始消息存在性校验
        assert any(str(mid).startswith("syn:") for mid in legacy_rows[0].message_ids)
        assert ConversationMemoryService._messages_exist(
            {"messages": [{"message_id": "lu1"}]}, legacy_rows[0].message_ids,
        )


@pytest.mark.asyncio
async def test_catalog_skips_garbled_title(monkeypatch):
    """标题编码损坏的会话不进入目录（正文仍可片段检索）。"""
    provider = _provider(f"fake_title_{uuid.uuid4().hex[:6]}")
    monkeypatch.setattr(indexer, "get_embedding_provider", lambda: provider)
    async with AsyncSessionLocal() as db:
        user = await _make_user(db, "title")
        agent = await _make_agent(db)
        garbled = await _seed(
            db, user=user, agent=agent, title="??????????:1) Python 3.12 ?? 3.11",
            messages=[
                _message("gu1", "user", "核对 Python 版本差异", "2026-11-27T10:00:00"),
                _message("ga1", "assistant", "Python 3.12 有性能提升。", "2026-11-27T10:00:05"),
            ],
        )
        normal = await _seed(
            db, user=user, agent=agent, title="正常主题",
            messages=[
                _message("nu1", "user", "部署窗口是什么", "2026-11-26T10:00:00"),
                _message("na1", "assistant", "部署窗口是每周三。", "2026-11-26T10:00:05"),
            ],
        )
        await index_session(db, garbled)
        await index_session(db, normal)
        await db.commit()
        catalog = await ConversationMemoryService(db).catalog(user_id=user.id, limit=10)
        assert [item.session_id for item in catalog] == [normal.id]


@pytest.mark.asyncio
async def test_rerank_timeout_falls_back_without_blocking(monkeypatch):
    """Reranker 卡住（如离线模型下载）时必须超时降级，不能阻塞历史检索主链路。"""
    from app.services.conversation_memory import service as memory_service
    from app.services.conversation_memory.retrieval import HistoryItem, HistoryRetrievalResult

    class _SlowReranker:
        async def rerank(self, query: str, documents: List[str]) -> List[float]:
            await asyncio.sleep(0.3)
            return [1.0 for _ in documents]

    monkeypatch.setattr(memory_service, "_rerank_available", lambda: True)
    monkeypatch.setattr(memory_service, "_disable_rerank", lambda *args, **kwargs: None)
    monkeypatch.setattr(settings, "CONVERSATION_MEMORY_RERANK_ENABLED", True)
    monkeypatch.setattr(settings, "CONVERSATION_MEMORY_RERANK_TIMEOUT", 0.05)
    monkeypatch.setattr(
        "app.services.knowledge.embedding.get_reranker", lambda: _SlowReranker(),
    )
    item = HistoryItem(
        entry_id=1, session_id=2, user_id=3, project_id=None,
        entry_type="turn", role="user", message_ids=["m1"],
        content="历史片段", created_at=None, score=0.5,
    )
    result = HistoryRetrievalResult(retrieval_id="r1", query="q", scope="user", items=[item])
    notes: List[str] = []
    started = asyncio.get_running_loop().time()
    out = await memory_service._rerank_result(result, query="q", notes=notes)
    elapsed = asyncio.get_running_loop().time() - started
    assert out.reranked is False
    assert any("超时" in note for note in notes), notes
    assert elapsed < 0.25
