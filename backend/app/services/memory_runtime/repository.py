"""长期记忆仓库：ACL、读写、生命周期与冲突（任务书 §5.3 / §11）。

所有查询在服务端拼装 ACL：User Memory 只允许 owner；Project Memory 要求
当前用户是项目 owner 或成员。模型/前端传入的 project_id 只作为候选，
不构成授权。
"""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation_memory import ConversationMemorySetting
from app.models.long_term_memory import (
    LongTermMemory, LongTermMemoryFeedback, LongTermMemoryJob,
)

from .models import (
    SCOPE_PROJECT,
    SCOPE_USER,
    STATUS_ACTIVE,
    STATUS_CANDIDATE,
    STATUS_EXPIRED,
    STATUS_REJECTED,
    STATUS_SUPERSEDED,
    MemoryCandidate,
)

logger = logging.getLogger("ai_plat.memory_runtime")


def content_hash(
    *,
    scope: str,
    project_id: Optional[int],
    memory_type: str,
    content: str,
    owner_user_id: Optional[int] = None,
) -> str:
    # User Scope 必须带 owner，避免不同用户相同偏好互相去重/覆盖
    owner = int(owner_user_id or 0) if scope == SCOPE_USER else 0
    payload = (
        f"{scope}|{owner}|{project_id or 0}|{memory_type}|{(content or '').strip()}"
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def accessible_project_ids(db: AsyncSession, user_id: int) -> List[int]:
    """复用项目成员 ACL（owner + 显式成员），不新增第二套权限入口。"""
    from app.services.conversation_memory.repository import accessible_project_ids as _ids

    return await _ids(db, user_id)


def acl_condition(user_id: int, project_ids: Sequence[int]):
    conditions = [
        and_(
            LongTermMemory.scope == SCOPE_USER,
            LongTermMemory.owner_user_id == int(user_id),
            LongTermMemory.project_id.is_(None),
        ),
    ]
    if project_ids:
        conditions.append(and_(
            LongTermMemory.scope == SCOPE_PROJECT,
            LongTermMemory.project_id.in_([int(x) for x in project_ids]),
        ))
    return or_(*conditions)


def _visible_conditions(
    user_id: int, project_ids: Sequence[int], *, include_deleted: bool = False,
):
    conditions = [acl_condition(user_id, project_ids)]
    if not include_deleted:
        conditions.append(LongTermMemory.deleted_at.is_(None))
    return conditions


async def list_memories(
    db: AsyncSession,
    *,
    user_id: int,
    project_id: Optional[int] = None,
    scope: Optional[str] = None,
    memory_type: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> List[LongTermMemory]:
    project_ids = await accessible_project_ids(db, user_id)
    if project_id is not None:
        if int(project_id) not in project_ids:
            return []
        project_ids = [int(project_id)]
    conditions = _visible_conditions(user_id, project_ids)
    if scope:
        conditions.append(LongTermMemory.scope == scope)
    if memory_type:
        conditions.append(LongTermMemory.memory_type == memory_type)
    if status:
        conditions.append(LongTermMemory.status == status)
    if project_id is not None:
        conditions.append(LongTermMemory.project_id == int(project_id))
    rows = (await db.execute(
        select(LongTermMemory)
        .where(*conditions)
        .order_by(LongTermMemory.updated_at.desc(), LongTermMemory.id.desc())
        .offset(max(0, int(offset)))
        .limit(max(1, min(200, int(limit))))
    )).scalars().all()
    return list(rows)


async def get_memory(
    db: AsyncSession, memory_id: int, *, user_id: int,
) -> Optional[LongTermMemory]:
    project_ids = await accessible_project_ids(db, user_id)
    row = (await db.execute(
        select(LongTermMemory).where(
            LongTermMemory.id == int(memory_id),
            *_visible_conditions(user_id, project_ids),
        )
    )).scalar_one_or_none()
    return row


async def create_memory(
    db: AsyncSession,
    candidate: MemoryCandidate,
    *,
    owner_user_id: int,
    project_id: Optional[int],
    status: str = STATUS_CANDIDATE,
    source_run_id: Optional[str] = None,
    source_conversation_id: Optional[int] = None,
    extraction_run_id: Optional[str] = None,
    user_confirmed: bool = False,
    valid_from: Optional[datetime] = None,
    supersedes_memory_id: Optional[int] = None,
) -> tuple[LongTermMemory, bool]:
    """幂等创建：同作用域/类型/内容哈希的未删除记录直接复用。"""
    if candidate.scope == SCOPE_PROJECT and not project_id:
        raise ValueError("Project Scope 记忆必须提供 project_id")
    if candidate.scope == SCOPE_USER and project_id:
        project_id = None
    digest = content_hash(
        scope=candidate.scope, project_id=project_id,
        memory_type=candidate.memory_type, content=candidate.content,
        owner_user_id=owner_user_id,
    )
    existing = (await db.execute(
        select(LongTermMemory).where(
            LongTermMemory.content_hash == digest,
            LongTermMemory.deleted_at.is_(None),
            LongTermMemory.status.notin_((STATUS_REJECTED, STATUS_EXPIRED)),
        ).limit(1)
    )).scalar_one_or_none()
    if existing is not None:
        return existing, False

    row = LongTermMemory(
        owner_user_id=int(owner_user_id),
        project_id=int(project_id) if project_id else None,
        scope=candidate.scope,
        memory_type=candidate.memory_type,
        title=candidate.title or None,
        content=candidate.content,
        source_kind=candidate.source_kind,
        source_conversation_id=source_conversation_id,
        source_run_id=source_run_id,
        source_message_ids=list(candidate.source_message_ids or []),
        source_artifact_refs=list(candidate.source_artifact_refs or []),
        evidence_refs=list(candidate.evidence_refs or []),
        confidence=max(0.0, min(1.0, float(candidate.confidence))),
        status=status,
        valid_from=valid_from or datetime.utcnow(),
        supersedes_memory_id=supersedes_memory_id or candidate.supersedes_memory_id,
        content_hash=digest,
        extraction_run_id=extraction_run_id,
        user_confirmed=bool(user_confirmed),
        extra=dict(candidate.extra or {}),
        embedding_status="pending",
    )
    try:
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError:
        # 并发重复创建：保存点回滚后复用已有记录（不破坏外层事务）
        try:
            db.expunge(row)
        except Exception:  # noqa: BLE001
            pass
        existing = (await db.execute(
            select(LongTermMemory).where(
                LongTermMemory.content_hash == digest,
                LongTermMemory.deleted_at.is_(None),
            ).limit(1)
        )).scalar_one_or_none()
        if existing is not None:
            return existing, False
        raise
    return row, True


async def find_active_same_type(
    db: AsyncSession,
    *,
    scope: str,
    project_id: Optional[int],
    memory_type: str,
    exclude_id: Optional[int] = None,
    limit: int = 20,
) -> List[LongTermMemory]:
    conditions = [
        LongTermMemory.scope == scope,
        LongTermMemory.memory_type == memory_type,
        LongTermMemory.status == STATUS_ACTIVE,
        LongTermMemory.deleted_at.is_(None),
    ]
    if project_id is not None:
        conditions.append(LongTermMemory.project_id == int(project_id))
    else:
        conditions.append(LongTermMemory.project_id.is_(None))
    if exclude_id is not None:
        conditions.append(LongTermMemory.id != int(exclude_id))
    rows = (await db.execute(
        select(LongTermMemory).where(*conditions)
        .order_by(LongTermMemory.updated_at.desc())
        .limit(max(1, int(limit)))
    )).scalars().all()
    return list(rows)


async def mark_superseded(
    db: AsyncSession, memory_id: int, *, by_memory_id: Optional[int] = None,
) -> bool:
    res = await db.execute(
        update(LongTermMemory)
        .where(
            LongTermMemory.id == int(memory_id),
            LongTermMemory.status == STATUS_ACTIVE,
            LongTermMemory.deleted_at.is_(None),
        )
        .values(
            status=STATUS_SUPERSEDED,
            valid_to=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        ),
        execution_options={"synchronize_session": False},
    )
    return res.rowcount == 1


async def mark_needs_review(
    db: AsyncSession, memory_id: int, *, conflict_with: Sequence[int],
) -> bool:
    """同类型 Active 记忆出现冲突：标记待复核，不静默覆盖旧事实。"""
    row = await db.get(LongTermMemory, int(memory_id))
    if row is None or row.deleted_at is not None:
        return False
    extra = dict(row.extra or {})
    extra["needs_review"] = True
    extra["conflict_with"] = [int(x) for x in conflict_with][:8]
    row.extra = extra
    row.updated_at = datetime.utcnow()
    await db.flush()
    return True


async def set_status(db: AsyncSession, memory_id: int, status: str) -> bool:
    values: Dict[str, Any] = {"status": status, "updated_at": datetime.utcnow()}
    if status in {STATUS_SUPERSEDED, STATUS_EXPIRED, STATUS_REJECTED}:
        values["valid_to"] = datetime.utcnow()
    res = await db.execute(
        update(LongTermMemory)
        .where(
            LongTermMemory.id == int(memory_id),
            LongTermMemory.deleted_at.is_(None),
        )
        .values(**values),
        execution_options={"synchronize_session": False},
    )
    return res.rowcount == 1


async def soft_delete(db: AsyncSession, memory_id: int) -> bool:
    res = await db.execute(
        update(LongTermMemory)
        .where(
            LongTermMemory.id == int(memory_id),
            LongTermMemory.deleted_at.is_(None),
        )
        .values(
            deleted_at=datetime.utcnow(),
            status=STATUS_EXPIRED,
            valid_to=datetime.utcnow(),
            embedding_status="deleted",
            updated_at=datetime.utcnow(),
        ),
        execution_options={"synchronize_session": False},
    )
    return res.rowcount == 1


async def expire_by_source(
    db: AsyncSession,
    *,
    conversation_id: Optional[int] = None,
    run_id: Optional[str] = None,
    project_id: Optional[int] = None,
    owner_user_id: Optional[int] = None,
) -> int:
    """会话/项目/用户删除后：来源失效的 Active/Candidate 记忆立即不可检索。"""
    conditions = [LongTermMemory.deleted_at.is_(None)]
    if conversation_id is not None:
        conditions.append(LongTermMemory.source_conversation_id == int(conversation_id))
    if run_id is not None:
        conditions.append(LongTermMemory.source_run_id == str(run_id))
    if project_id is not None:
        conditions.append(LongTermMemory.project_id == int(project_id))
    if owner_user_id is not None:
        conditions.append(LongTermMemory.owner_user_id == int(owner_user_id))
    if len(conditions) == 1:
        return 0
    res = await db.execute(
        update(LongTermMemory)
        .where(*conditions)
        .values(
            status=STATUS_EXPIRED,
            valid_to=datetime.utcnow(),
            embedding_status="stale",
            updated_at=datetime.utcnow(),
        ),
        execution_options={"synchronize_session": False},
    )
    return int(res.rowcount or 0)


async def list_by_source(
    db: AsyncSession,
    *,
    conversation_id: Optional[int] = None,
    run_id: Optional[str] = None,
    project_id: Optional[int] = None,
    owner_user_id: Optional[int] = None,
) -> List[LongTermMemory]:
    conditions = []
    if conversation_id is not None:
        conditions.append(LongTermMemory.source_conversation_id == int(conversation_id))
    if run_id is not None:
        conditions.append(LongTermMemory.source_run_id == str(run_id))
    if project_id is not None:
        conditions.append(LongTermMemory.project_id == int(project_id))
    if owner_user_id is not None:
        conditions.append(LongTermMemory.owner_user_id == int(owner_user_id))
    if not conditions:
        return []
    rows = (await db.execute(
        select(LongTermMemory).where(*conditions).limit(500)
    )).scalars().all()
    return list(rows)


async def record_feedback(
    db: AsyncSession,
    *,
    memory_id: int,
    user_id: int,
    action: str,
    corrected_content: Optional[str] = None,
    note: Optional[str] = None,
) -> LongTermMemoryFeedback:
    row = LongTermMemoryFeedback(
        memory_id=int(memory_id),
        user_id=int(user_id),
        action=action,
        corrected_content=corrected_content,
        note=note,
    )
    db.add(row)
    await db.flush()
    return row


async def count_by_status(
    db: AsyncSession, *, user_id: int, project_ids: Sequence[int],
) -> Dict[str, int]:
    rows = (await db.execute(
        select(LongTermMemory.status, func.count())
        .where(*_visible_conditions(user_id, project_ids))
        .group_by(LongTermMemory.status)
    )).all()
    return {str(status): int(count) for status, count in rows}


# ── 记忆开关（复用会话记忆设置表，避免两套用户偏好）─────────────────────

async def load_memory_settings(db: AsyncSession, user_id: int) -> Dict[str, Any]:
    from app.services.conversation_memory.repository import load_settings

    return await load_settings(db, int(user_id))


# ── Durable Job ─────────────────────────────────────────────────────────

async def enqueue_job(
    db: AsyncSession,
    *,
    job_key: str,
    job_type: str,
    run_id: Optional[str] = None,
    session_id: Optional[int] = None,
    user_id: Optional[int] = None,
    project_id: Optional[int] = None,
) -> bool:
    exists = await db.scalar(
        select(LongTermMemoryJob.id).where(LongTermMemoryJob.job_key == job_key)
    )
    if exists:
        return False
    db.add(LongTermMemoryJob(
        job_key=job_key, job_type=job_type, run_id=run_id,
        session_id=session_id, user_id=user_id, project_id=project_id,
        status="pending", attempts=0, result={},
    ))
    await db.flush()
    return True


async def claim_next_job(
    db: AsyncSession, *, lease_seconds: int,
) -> Optional[LongTermMemoryJob]:
    """CAS 领取 pending 或租约过期的 processing Job（多 Worker 安全）。"""
    now = datetime.utcnow()
    candidate = (await db.execute(
        select(LongTermMemoryJob.id).where(
            or_(
                LongTermMemoryJob.status == "pending",
                and_(
                    LongTermMemoryJob.status == "processing",
                    LongTermMemoryJob.lease_expires_at.isnot(None),
                    LongTermMemoryJob.lease_expires_at < now,
                ),
            )
        ).order_by(LongTermMemoryJob.id.asc()).limit(1)
    )).scalar_one_or_none()
    if candidate is None:
        return None
    res = await db.execute(
        update(LongTermMemoryJob)
        .where(
            LongTermMemoryJob.id == int(candidate),
            or_(
                LongTermMemoryJob.status == "pending",
                and_(
                    LongTermMemoryJob.status == "processing",
                    LongTermMemoryJob.lease_expires_at.isnot(None),
                    LongTermMemoryJob.lease_expires_at < now,
                ),
            ),
        )
        .values(
            status="processing",
            attempts=LongTermMemoryJob.attempts + 1,
            lease_expires_at=now + timedelta(seconds=max(10, int(lease_seconds))),
            updated_at=now,
        ),
        execution_options={"synchronize_session": False},
    )
    if res.rowcount != 1:
        return None
    return await db.get(LongTermMemoryJob, int(candidate))


async def finish_job(
    db: AsyncSession, job_id: int, *, result: Optional[Dict[str, Any]] = None,
) -> None:
    await db.execute(
        update(LongTermMemoryJob)
        .where(LongTermMemoryJob.id == int(job_id))
        .values(
            status="done",
            result=dict(result or {}),
            lease_expires_at=None,
            last_error=None,
            finished_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        ),
        execution_options={"synchronize_session": False},
    )


async def retry_or_fail_job(
    db: AsyncSession, job: LongTermMemoryJob, *, error: str, max_attempts: int,
) -> str:
    attempts = int(job.attempts or 0)
    if attempts >= max(1, int(max_attempts)):
        status = "failed"
        values: Dict[str, Any] = {
            "status": status,
            "lease_expires_at": None,
            "last_error": str(error)[:2000],
            "finished_at": datetime.utcnow(),
            "updated_at": datetime.utcnow(),
        }
    else:
        status = "pending"
        values = {
            "status": status,
            "lease_expires_at": None,
            "last_error": str(error)[:2000],
            "updated_at": datetime.utcnow(),
        }
    await db.execute(
        update(LongTermMemoryJob)
        .where(LongTermMemoryJob.id == int(job.id))
        .values(**values),
        execution_options={"synchronize_session": False},
    )
    return status


async def pending_job_count(db: AsyncSession, *, user_id: int) -> int:
    return int(await db.scalar(
        select(func.count()).select_from(LongTermMemoryJob).where(
            LongTermMemoryJob.user_id == int(user_id),
            LongTermMemoryJob.status.in_(("pending", "processing")),
        )
    ) or 0)
