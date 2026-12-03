"""记忆写入与晋升：Candidate / Active / Superseded / Rejected / Expired。

规则（任务书 §5.3.3）：

- 用户明确表达的长期偏好可按策略直接生效；
- 模型推断默认 Candidate，不能擅自变成用户约束；
- 项目事实 / 决策必须有可核验来源支撑才可能直接 Active；
- 同类型 Active 冲突不覆盖：明确替代才 Superseded，无法判断则保留 Candidate；
- 删除同步处理派生索引，禁止已删除记忆继续被检索。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.long_term_memory import LongTermMemory

from . import repository
from .models import (
    SCOPE_PROJECT,
    SCOPE_USER,
    SOURCE_USER_EXPLICIT,
    STATUS_ACTIVE,
    STATUS_CANDIDATE,
    STATUS_REJECTED,
    TYPE_CONSTRAINT,
    TYPE_DECISION,
    TYPE_PREFERENCE,
    TYPE_PROJECT_FACT,
    TYPE_TECHNICAL_FINDING,
    MemoryCandidate,
    is_verifiable_source,
)
from .retrieval import index_memory, remove_memory_vector

logger = logging.getLogger("ai_plat.memory_runtime")

# 可凭可核验来源直接生效的项目记忆类型
_DIRECT_ACTIVE_TYPES = {
    TYPE_PROJECT_FACT, TYPE_DECISION, TYPE_TECHNICAL_FINDING, TYPE_CONSTRAINT,
}


def decide_initial_status(candidate: MemoryCandidate) -> str:
    """按策略决定 Candidate / Active（宁可 Candidate，不伪造权威）。"""
    confidence = float(candidate.confidence or 0.0)
    if (
        candidate.scope == SCOPE_USER
        and candidate.user_stated
        and candidate.memory_type in {TYPE_PREFERENCE, TYPE_CONSTRAINT}
        and confidence >= 0.7
        and candidate.has_evidence
    ):
        return STATUS_ACTIVE
    if (
        candidate.scope == SCOPE_PROJECT
        and candidate.memory_type in _DIRECT_ACTIVE_TYPES
        and is_verifiable_source(candidate.source_kind)
        and confidence >= 0.8
        and candidate.has_evidence
    ):
        return STATUS_ACTIVE
    return STATUS_CANDIDATE


async def write_candidate(
    db: AsyncSession,
    candidate: MemoryCandidate,
    *,
    owner_user_id: int,
    project_id: Optional[int],
    source_run_id: Optional[str] = None,
    source_conversation_id: Optional[int] = None,
    extraction_run_id: Optional[str] = None,
) -> Dict[str, Any]:
    """写入一条候选/生效记忆，处理幂等、替代与冲突。"""
    status = decide_initial_status(candidate)
    supersedes_id = candidate.supersedes_memory_id
    conflict_with: list[int] = []

    if supersedes_id is not None:
        old = await repository.get_memory(db, int(supersedes_id), user_id=owner_user_id)
        if old is None or old.scope != candidate.scope:
            supersedes_id = None
        else:
            # 明确替代：旧记录 Superseded，新记录 Active（有来源时）
            await repository.mark_superseded(db, int(old.id), by_memory_id=None)
            status = STATUS_ACTIVE if candidate.has_evidence else STATUS_CANDIDATE

    if status == STATUS_ACTIVE and supersedes_id is None:
        actives = await repository.find_active_same_type(
            db,
            scope=candidate.scope,
            project_id=project_id if candidate.scope == SCOPE_PROJECT else None,
            memory_type=candidate.memory_type,
        )
        for row in actives:
            if row.content_hash == repository.content_hash(
                scope=candidate.scope,
                project_id=project_id if candidate.scope == SCOPE_PROJECT else None,
                memory_type=candidate.memory_type,
                content=candidate.content,
                owner_user_id=owner_user_id,
            ):
                continue
            conflict_with.append(int(row.id))
        if conflict_with:
            # 无法判断哪个更新：新记忆降级为 Candidate，等待用户确认
            status = STATUS_CANDIDATE
            candidate.extra = {
                **dict(candidate.extra or {}),
                "conflict_with": conflict_with[:8],
            }

    memory, created = await repository.create_memory(
        db, candidate,
        owner_user_id=owner_user_id,
        project_id=project_id if candidate.scope == SCOPE_PROJECT else None,
        status=status,
        source_run_id=source_run_id,
        source_conversation_id=source_conversation_id,
        extraction_run_id=extraction_run_id,
        user_confirmed=bool(candidate.user_stated),
        supersedes_memory_id=supersedes_id,
    )
    if not created:
        return {
            "memory_id": int(memory.id),
            "created": False,
            "status": memory.status,
            "conflict_with": conflict_with,
        }

    if conflict_with and created:
        for old_id in conflict_with:
            try:
                await repository.mark_needs_review(
                    db, old_id, conflict_with=[int(memory.id)],
                )
            except Exception:  # noqa: BLE001 标记失败不影响冲突记忆创建
                logger.warning("记忆 %s 标记待复核失败", old_id, exc_info=True)

    embedding_status = "pending"
    if status == STATUS_ACTIVE:
        try:
            embedding_status = await index_memory(memory)
        except Exception:  # noqa: BLE001 向量索引失败不影响 Active 主记录
            logger.warning("记忆 %s 向量索引异常", memory.id, exc_info=True)
            memory.embedding_status = "degraded"
            embedding_status = "degraded"

    _observe("memory.candidate_created" if status == STATUS_CANDIDATE else "memory.activated")
    if conflict_with:
        _observe("memory.conflict_detected")
        try:
            from app.observability import metrics

            metrics.inc_memory_conflict(len(conflict_with))
        except Exception:  # noqa: BLE001 指标失败不影响写入
            pass
    return {
        "memory_id": int(memory.id),
        "created": True,
        "status": status,
        "conflict_with": conflict_with,
        "embedding_status": embedding_status,
    }


async def apply_feedback(
    db: AsyncSession,
    memory: LongTermMemory,
    *,
    action: str,
    user_id: int,
    corrected_content: Optional[str] = None,
    note: Optional[str] = None,
) -> Dict[str, Any]:
    """用户确认 / 纠正 / 拒绝 / 删除（保留审计，删除同步清索引）。"""
    action = str(action or "").strip().lower()
    if action not in {"confirm", "correct", "reject", "delete"}:
        raise ValueError(f"不支持的记忆操作：{action}")
    await repository.record_feedback(
        db, memory_id=int(memory.id), user_id=user_id, action=action,
        corrected_content=corrected_content, note=note,
    )

    if action == "confirm":
        memory.status = STATUS_ACTIVE
        memory.valid_from = memory.valid_from or datetime.utcnow()
        memory.user_confirmed = True
        memory.confidence = max(float(memory.confidence or 0.0), 0.9)
        memory.embedding_status = await index_memory(memory)
        _observe("memory.activated")
    elif action == "correct":
        if not corrected_content or not corrected_content.strip():
            raise ValueError("纠正记忆必须提供 corrected_content")
        memory.content = corrected_content.strip()[:2000]
        memory.content_hash = repository.content_hash(
            scope=memory.scope, project_id=memory.project_id,
            memory_type=memory.memory_type, content=memory.content,
            owner_user_id=memory.owner_user_id,
        )
        memory.status = STATUS_ACTIVE
        memory.user_confirmed = True
        memory.confidence = 1.0
        memory.embedding_status = await index_memory(memory)
        _observe("memory.activated")
    elif action == "reject":
        memory.status = STATUS_REJECTED
        memory.valid_to = datetime.utcnow()
        memory.embedding_status = "deleted"
        await remove_memory_vector(int(memory.id))
        _observe("memory.rejected")
    else:  # delete
        await repository.soft_delete(db, int(memory.id))
        await remove_memory_vector(int(memory.id))
        _observe("memory.deleted")

    await db.flush()
    return {
        "memory_id": int(memory.id),
        "status": memory.status,
        "action": action,
    }


def _observe(event: str) -> None:
    logger.info("memory_event=%s", event)
    try:
        from app.observability import metrics

        metrics.inc_memory_event(event)
    except Exception:  # noqa: BLE001 指标失败不影响写入
        pass
