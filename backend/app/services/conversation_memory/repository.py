"""Conversation Memory 数据访问：索引 Job 队列 / 设置 / 排除 / 分享。

所有查询都在服务端拼装 ACL 条件；模型/前端传入的 ID 只作为候选，不构成授权。
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import and_, case, delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.agent import AgentSession
from app.models.conversation_memory import (
    ConversationIndexEntry, ConversationIndexJob, ConversationMemoryExclusion,
    ConversationMemorySetting, ConversationMemoryShare,
)
from app.models.sandbox import ProjectMember, Project

logger = logging.getLogger("ai_plat.conversation_memory")

DEFAULT_SETTINGS = {
    "history_enabled": True,
    "auto_retrieval_enabled": True,
    "project_memory_enabled": True,
    "long_term_enabled": True,
    "long_term_extraction_enabled": True,
    "long_term_retrieval_enabled": True,
}
_SETTING_KEYS = tuple(DEFAULT_SETTINGS.keys())


async def load_settings(db: AsyncSession, user_id: int) -> Dict[str, Any]:
    """读取用户记忆设置；缺省返回默认值（读取不隐式写库）。"""
    row = (await db.execute(
        select(ConversationMemorySetting).where(
            ConversationMemorySetting.user_id == int(user_id)
        )
    )).scalar_one_or_none()
    if row is None:
        return dict(DEFAULT_SETTINGS)
    return {
        "history_enabled": bool(row.history_enabled),
        "auto_retrieval_enabled": bool(row.auto_retrieval_enabled),
        "project_memory_enabled": bool(row.project_memory_enabled),
        "long_term_enabled": bool(getattr(row, "long_term_enabled", True)),
        "long_term_extraction_enabled": bool(
            getattr(row, "long_term_extraction_enabled", True)
        ),
        "long_term_retrieval_enabled": bool(
            getattr(row, "long_term_retrieval_enabled", True)
        ),
    }


async def update_settings(
    db: AsyncSession, user_id: int, values: Dict[str, Any],
) -> Dict[str, Any]:
    row = (await db.execute(
        select(ConversationMemorySetting).where(
            ConversationMemorySetting.user_id == int(user_id)
        )
    )).scalar_one_or_none()
    if row is None:
        row = ConversationMemorySetting(
            user_id=int(user_id),
            **{
                key: bool(values.get(key, True))
                for key in _SETTING_KEYS
            },
        )
        db.add(row)
    else:
        for key in _SETTING_KEYS:
            if key in values and values[key] is not None:
                setattr(row, key, bool(values[key]))
    await db.flush()
    return {key: bool(getattr(row, key, True)) for key in _SETTING_KEYS}


def memory_enabled_for_run(agent_config: Optional[Dict[str, Any]], user_settings: Dict[str, Any]) -> bool:
    """Run 级开关（显式 false 优先）+ 用户级开关 + 全局开关。"""
    if not bool(getattr(settings, "CONVERSATION_MEMORY_ENABLED", True)):
        return False
    if agent_config is not None and agent_config.get("history_memory_enabled") is False:
        return False
    return bool(user_settings.get("history_enabled", True))


async def enqueue_index_job(
    db: AsyncSession,
    *,
    session_id: int,
    user_id: Optional[int],
    message_ids: Sequence[str],
) -> bool:
    """为单条消息入队索引任务（与消息写入同一事务）。"""
    target = [str(mid) for mid in message_ids if mid]
    if not target:
        return False
    key = f"index:{int(session_id)}:{target[0]}"
    exists = await db.scalar(
        select(ConversationIndexJob.id).where(ConversationIndexJob.job_key == key)
    )
    if exists:
        return False
    db.add(ConversationIndexJob(
        job_key=key, job_type="index", session_id=int(session_id),
        user_id=int(user_id) if user_id else None,
        message_ids=target, status="pending", attempts=0,
    ))
    return True


async def enqueue_delete_job(db: AsyncSession, *, session_id: int, user_id: Optional[int]) -> bool:
    """会话删除后入队 Qdrant 清理任务（与删除同一事务）。"""
    key = f"delete:{int(session_id)}"
    exists = await db.scalar(
        select(ConversationIndexJob.id).where(ConversationIndexJob.job_key == key)
    )
    if exists:
        return False
    db.add(ConversationIndexJob(
        job_key=key, job_type="delete_conversation", session_id=int(session_id),
        user_id=int(user_id) if user_id else None,
        message_ids=[], status="pending", attempts=0,
    ))
    return True


async def enqueue_reindex_job(db: AsyncSession, *, user_id: int) -> str:
    """用户全量重建（幂等：同一用户已有 pending/processing 任务时直接复用）。"""
    active = await db.scalar(
        select(ConversationIndexJob.id).where(
            ConversationIndexJob.user_id == int(user_id),
            ConversationIndexJob.job_type == "reindex_user",
            ConversationIndexJob.status.in_(("pending", "processing")),
        ).limit(1)
    )
    if active:
        return "existing"
    db.add(ConversationIndexJob(
        job_key=f"reindex:{int(user_id)}:{uuid.uuid4().hex[:12]}",
        job_type="reindex_user", session_id=None, user_id=int(user_id),
        message_ids=[], status="pending", attempts=0,
    ))
    return "queued"


async def enqueue_backfill_scan(db: AsyncSession, *, user_id: Optional[int] = None) -> str:
    """存量回填扫描（系统级）：固定 job_key，同一索引代际只扫描一次。

    扫描本身只做窄列查询与逐会话入队，不执行 Embedding，可在 lease 内完成。
    """
    from .indexer import current_index_version

    key = f"backfill:{current_index_version()}:{int(user_id) if user_id else 'all'}"
    exists = await db.scalar(
        select(ConversationIndexJob.id).where(ConversationIndexJob.job_key == key)
    )
    if exists:
        return "existing"
    try:
        async with db.begin_nested():
            db.add(ConversationIndexJob(
                job_key=key, job_type="backfill_scan", session_id=None,
                user_id=int(user_id) if user_id else None,
                message_ids=[], status="pending", attempts=0,
            ))
            await db.flush()
    except IntegrityError:
        # 多进程同时启动：另一方已入队，视为成功（唯一键保证只扫描一次）
        return "existing"
    return "queued"


async def enqueue_session_index_job(
    db: AsyncSession, *, session_id: int, user_id: Optional[int] = None,
    fingerprint: str = "", force: bool = False,
) -> str:
    """整会话全量重建任务（低优先级）；同一会话已有在途任务时复用。

    ``force=True`` 用于用户主动重建：即使相同指纹的任务已完成，也重新入队。
    """
    from .indexer import current_index_version

    active = await db.scalar(
        select(ConversationIndexJob.id).where(
            ConversationIndexJob.session_id == int(session_id),
            ConversationIndexJob.job_type == "index_session",
            ConversationIndexJob.status.in_(("pending", "processing")),
        ).limit(1)
    )
    if active:
        return "existing"
    key = f"full:{current_index_version()}:{int(session_id)}:{fingerprint or 'na'}"
    if not force:
        exists = await db.scalar(
            select(ConversationIndexJob.id).where(ConversationIndexJob.job_key == key)
        )
        if exists:
            return "existing"
    elif fingerprint:
        # 主动重建也保留幂等键，避免同一事务内重复插入
        key = f"full:{current_index_version()}:{int(session_id)}:{fingerprint}:{uuid.uuid4().hex[:8]}"
    else:
        key = f"full:{current_index_version()}:{int(session_id)}:{uuid.uuid4().hex[:12]}"
    try:
        async with db.begin_nested():
            db.add(ConversationIndexJob(
                job_key=key, job_type="index_session", session_id=int(session_id),
                user_id=int(user_id) if user_id else None,
                message_ids=[], status="pending", attempts=0,
            ))
            await db.flush()
    except IntegrityError:
        return "existing"
    return "queued"


async def scan_sessions(
    db: AsyncSession, *, user_id: Optional[int] = None, force: bool = False,
    batch_size: int = 100,
) -> Dict[str, int]:
    """扫描会话并逐会话入队重建任务。

    - ``force=False``：只补未索引 / 索引版本过期的会话（启动回填、缺失修复）；
    - ``force=True``：全部重建（用户主动“重建记忆索引”）。
    """
    from .indexer import current_index_version

    version = current_index_version()
    scanned = 0
    queued = 0
    offset = 0
    while True:
        query = select(
            AgentSession.id, AgentSession.user_id, AgentSession.updated_at,
        ).order_by(AgentSession.id)
        if user_id is not None:
            query = query.where(AgentSession.user_id == int(user_id))
        rows = (await db.execute(query.offset(offset).limit(max(1, batch_size)))).all()
        if not rows:
            break
        session_ids = [int(row[0]) for row in rows]
        indexed: set = set()
        if not force:
            indexed = {
                int(value) for value in (await db.execute(
                    select(ConversationIndexEntry.session_id).where(
                        ConversationIndexEntry.session_id.in_(session_ids),
                        ConversationIndexEntry.is_deleted.is_(False),
                        ConversationIndexEntry.index_version == version,
                    ).distinct()
                )).scalars().all()
            }
        for session_id, owner_id, updated_at in rows:
            scanned += 1
            if int(session_id) in indexed:
                continue
            fingerprint = updated_at.isoformat() if updated_at else "na"
            status = await enqueue_session_index_job(
                db, session_id=int(session_id),
                user_id=int(owner_id) if owner_id else None,
                fingerprint=fingerprint, force=force,
            )
            if status == "queued":
                queued += 1
        offset += len(rows)
    return {"scanned": scanned, "queued": queued}


async def claim_next_job(db: AsyncSession, *, lease_seconds: int = 120) -> Optional[ConversationIndexJob]:
    """CAS 领取一个待处理 Job（含 lease 过期回收）。

    优先级：删除（安全收敛）> 单消息增量（对话实时性）> 整会话重建 > 扫描/回填，
    避免存量回填阻塞新消息索引。
    """
    now = datetime.utcnow()
    priority = case(
        (ConversationIndexJob.job_type == "delete_conversation", 0),
        (ConversationIndexJob.job_type == "index", 1),
        (ConversationIndexJob.job_type == "index_session", 2),
        else_=3,
    )
    row = (await db.execute(
        select(ConversationIndexJob)
        .where(or_(
            ConversationIndexJob.status == "pending",
            and_(
                ConversationIndexJob.status == "processing",
                ConversationIndexJob.lease_expires_at.is_not(None),
                ConversationIndexJob.lease_expires_at < now,
            ),
        ))
        .order_by(priority, ConversationIndexJob.id)
        .limit(1)
    )).scalar_one_or_none()
    if row is None:
        return None
    res = await db.execute(
        update(ConversationIndexJob)
        .where(
            ConversationIndexJob.id == row.id,
            ConversationIndexJob.status == row.status,
        )
        .values(
            status="processing",
            attempts=ConversationIndexJob.attempts + 1,
            lease_expires_at=now + timedelta(seconds=lease_seconds),
            updated_at=now,
        ),
        execution_options={"synchronize_session": False},
    )
    if res.rowcount != 1:
        return None
    await db.flush()
    await db.refresh(row)
    return row


async def finish_job(db: AsyncSession, job_id: int, *, status: str, error: Optional[str] = None) -> None:
    await db.execute(
        update(ConversationIndexJob)
        .where(ConversationIndexJob.id == int(job_id))
        .values(
            status=status,
            last_error=(error or "")[:2000] or None,
            lease_expires_at=None,
            finished_at=datetime.utcnow() if status in ("done", "failed") else None,
            updated_at=datetime.utcnow(),
        ),
        execution_options={"synchronize_session": False},
    )


async def retry_or_fail_job(
    db: AsyncSession, job: ConversationIndexJob, *, error: str,
) -> str:
    """未超过上限 → pending 重试；超过 → failed（保留错误，不静默成功）。"""
    max_attempts = int(getattr(settings, "CONVERSATION_MEMORY_INDEX_MAX_ATTEMPTS", 3) or 3)
    attempts = int(job.attempts or 0)
    status = "pending" if attempts < max_attempts else "failed"
    await db.execute(
        update(ConversationIndexJob)
        .where(ConversationIndexJob.id == job.id)
        .values(
            status=status,
            last_error=(error or "")[:2000],
            lease_expires_at=None,
            finished_at=datetime.utcnow() if status == "failed" else None,
            updated_at=datetime.utcnow(),
        ),
        execution_options={"synchronize_session": False},
    )
    return status


# ── 设置 / 排除 / 分享 ──────────────────────────────────────────────────────

async def _sync_qdrant_payload(
    db: AsyncSession, *, session_id: int, values: Dict[str, Any],
) -> None:
    """把 ACL / 可见性元数据同步到 Qdrant Payload（best-effort）。

    检索侧仍有 SQL 与共享关系回查兜底，因此同步失败不影响正确性；但不同步会
    导致共享历史的 Dense 分支查不到（Payload 仍是 user scope）。失败只记日志，
    由后台重建任务最终修复。
    """
    from qdrant_client.http import models as qm

    from app.services.knowledge.vector_store import get_vector_store
    from .indexer import memory_collection_name

    rows = (await db.execute(
        select(
            ConversationIndexEntry.embedding_model,
            ConversationIndexEntry.embedding_dimension,
        ).where(
            ConversationIndexEntry.session_id == int(session_id),
            ConversationIndexEntry.embedding_dimension > 0,
        ).distinct()
    )).all()
    if not rows:
        return
    flt = qm.Filter(must=[qm.FieldCondition(
        key="session_id", match=qm.MatchValue(value=int(session_id)),
    )])
    store = get_vector_store()
    for model, dimension in rows:
        collection = memory_collection_name(str(model or ""), int(dimension or 0))
        try:
            await store.set_payload(collection, values, flt)
        except Exception:  # noqa: BLE001 同步失败由 SQL 回查兜底，不阻断业务事务
            logger.warning(
                "会话索引 Qdrant Payload 同步失败（session=%s，将由重建任务修复）",
                session_id, exc_info=True,
            )


async def set_exclusion(
    db: AsyncSession, *, user_id: int, conversation_id: int, excluded: bool,
    reason: Optional[str] = None,
) -> bool:
    """显式排除/恢复会话；同一事务内同步条目 is_excluded。"""
    session_id = await db.scalar(
        select(AgentSession.id).where(
            AgentSession.id == int(conversation_id),
            AgentSession.user_id == int(user_id),
        )
    )
    if session_id is None:
        raise LookupError("会话不存在")
    if excluded:
        exists = await db.scalar(
            select(ConversationMemoryExclusion.id).where(
                ConversationMemoryExclusion.user_id == int(user_id),
                ConversationMemoryExclusion.conversation_id == int(conversation_id),
            )
        )
        if not exists:
            db.add(ConversationMemoryExclusion(
                user_id=int(user_id), conversation_id=int(conversation_id),
                reason=(reason or "")[:200] or None,
            ))
    else:
        await db.execute(
            delete(ConversationMemoryExclusion).where(
                ConversationMemoryExclusion.user_id == int(user_id),
                ConversationMemoryExclusion.conversation_id == int(conversation_id),
            )
        )
    await db.execute(
        update(ConversationIndexEntry)
        .where(ConversationIndexEntry.session_id == int(conversation_id))
        .values(is_excluded=bool(excluded), updated_at=datetime.utcnow()),
        execution_options={"synchronize_session": False},
    )
    await _sync_qdrant_payload(
        db, session_id=int(conversation_id), values={"is_excluded": bool(excluded)},
    )
    return True


async def get_share(db: AsyncSession, conversation_id: int) -> Optional[ConversationMemoryShare]:
    return (await db.execute(
        select(ConversationMemoryShare).where(
            ConversationMemoryShare.conversation_id == int(conversation_id),
            ConversationMemoryShare.revoked_at.is_(None),
        )
    )).scalar_one_or_none()


async def share_to_project(
    db: AsyncSession, *, user_id: int, conversation_id: int, project_id: int,
) -> ConversationMemoryShare:
    """会话所有者显式共享到其当前项目（可撤销，可审计 shared_by）。"""
    session = (await db.execute(
        select(AgentSession).where(
            AgentSession.id == int(conversation_id),
            AgentSession.user_id == int(user_id),
        )
    )).scalar_one_or_none()
    if session is None:
        raise LookupError("会话不存在")
    if not session.project_id or int(session.project_id) != int(project_id):
        raise ValueError("会话不属于该项目的当前工作区，不能共享到该项目")
    from app.models.user import User
    from app.services.sandbox.acl import project_role

    user = await db.get(User, int(user_id))
    if user is None:
        raise LookupError("用户不存在")
    project = (await db.execute(
        select(Project).where(
            Project.id == int(project_id), Project.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    if project is None or await project_role(db, project, user) is None:
        # 不泄露项目是否存在：无权限与不存在统一按 404 处理（防 IDOR 枚举）
        raise LookupError("项目不存在")
    existing = await get_share(db, conversation_id)
    if existing is not None:
        return existing
    row = ConversationMemoryShare(
        conversation_id=int(conversation_id),
        project_id=int(project_id),
        shared_by=int(user_id),
    )
    db.add(row)
    await db.flush()
    await db.execute(
        update(ConversationIndexEntry)
        .where(ConversationIndexEntry.session_id == int(conversation_id))
        .values(
            visibility_scope="project", project_id=int(project_id),
            updated_at=datetime.utcnow(),
        ),
        execution_options={"synchronize_session": False},
    )
    await _sync_qdrant_payload(
        db, session_id=int(conversation_id),
        values={"visibility_scope": "project", "project_id": int(project_id)},
    )
    return row


async def revoke_share(
    db: AsyncSession, *, user_id: int, conversation_id: int,
) -> bool:
    session_id = await db.scalar(
        select(AgentSession.id).where(
            AgentSession.id == int(conversation_id),
            AgentSession.user_id == int(user_id),
        )
    )
    if session_id is None:
        raise LookupError("会话不存在")
    row = await get_share(db, conversation_id)
    if row is None:
        return False
    row.revoked_at = datetime.utcnow()
    await db.execute(
        update(ConversationIndexEntry)
        .where(ConversationIndexEntry.session_id == int(conversation_id))
        .values(visibility_scope="user", updated_at=datetime.utcnow()),
        execution_options={"synchronize_session": False},
    )
    await _sync_qdrant_payload(
        db, session_id=int(conversation_id), values={"visibility_scope": "user"},
    )
    return True


async def revoke_shares_for_session(db: AsyncSession, conversation_id: int) -> None:
    row = await get_share(db, conversation_id)
    if row is not None:
        row.revoked_at = datetime.utcnow()


async def accessible_project_ids(db: AsyncSession, user_id: int) -> List[int]:
    """当前用户可读的项目集合（owner + 显式成员）。"""
    owned = (await db.execute(
        select(Project.id).where(
            Project.owner_id == int(user_id), Project.deleted_at.is_(None),
        )
    )).scalars().all()
    member = (await db.execute(
        select(ProjectMember.project_id).where(ProjectMember.user_id == int(user_id))
    )).scalars().all()
    return sorted({int(x) for x in list(owned) + list(member)})


async def reindex_scope_rows(
    db: AsyncSession, *, user_id: int, limit: int, offset: int,
) -> List[Any]:
    """用户会话分页（重建用，窄列投影避免大 JSON 排序问题）。"""
    return list((await db.execute(
        select(AgentSession.id, AgentSession.agent_id, AgentSession.project_id)
        .where(AgentSession.user_id == int(user_id))
        .order_by(AgentSession.id)
        .offset(offset).limit(limit)
    )).all())
