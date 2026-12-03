"""Conversation Memory 用户设置 / 状态 / 重建 / 排除 / 分享 API（/api/v2/memory）。

- 所有端点只作用于当前登录用户；会话必须属于当前用户（统一 404/403 语义）；
- 项目共享需要会话绑定该项目 + 当前用户具备项目成员资格；
- 重建是异步 Job，接口只负责入队，不阻塞请求。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.database import get_db
from app.models.agent import AgentSession
from app.models.conversation_memory import ConversationIndexEntry, ConversationIndexJob
from app.models.user import User
from app.services.conversation_memory import repository
from app.services.conversation_memory.indexer import current_index_version

router = APIRouter(prefix="/memory", tags=["conversation-memory-v2"])
logger = logging.getLogger(__name__)


class MemorySettingsPatch(BaseModel):
    history_enabled: Optional[bool] = None
    auto_retrieval_enabled: Optional[bool] = None
    project_memory_enabled: Optional[bool] = None
    long_term_enabled: Optional[bool] = None
    long_term_extraction_enabled: Optional[bool] = None
    long_term_retrieval_enabled: Optional[bool] = None


class LongTermMemoryCreate(BaseModel):
    scope: str = Field("project")
    type: str = Field("project_fact")
    content: str = Field(..., min_length=1, max_length=2000)
    title: Optional[str] = Field(None, max_length=200)
    project_id: Optional[int] = Field(None, gt=0)
    confidence: float = Field(1.0, ge=0.0, le=1.0)


class LongTermMemoryCorrect(BaseModel):
    content: str = Field(..., min_length=1, max_length=2000)
    note: Optional[str] = Field(None, max_length=500)


class LongTermMemorySearch(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    project_id: Optional[int] = Field(None, gt=0)
    top_k: int = Field(6, ge=1, le=20)


class AgentsMdMigrationRequest(BaseModel):
    project_id: Optional[int] = Field(None, gt=0)
    dry_run: bool = True
    max_items: int = Field(100, ge=1, le=200)


class AgentsMdRollbackRequest(BaseModel):
    batch_id: str = Field(
        ..., pattern=r"^[0-9a-fA-F]{32}$", min_length=32, max_length=32,
    )


class ConversationExclusionPatch(BaseModel):
    excluded: bool
    reason: Optional[str] = Field(None, max_length=200)


class ConversationShareRequest(BaseModel):
    project_id: Optional[int] = Field(None, gt=0)


async def _settings_payload(db: AsyncSession, user_id: int) -> Dict[str, Any]:
    values = await repository.load_settings(db, user_id)
    return {
        **values,
        "global_enabled": bool(getattr(settings, "CONVERSATION_MEMORY_ENABLED", True)),
        "planner_mode": str(getattr(settings, "CONVERSATION_MEMORY_PLANNER_MODE", "llm")),
        "index_version": current_index_version(),
        "long_term_global_enabled": bool(getattr(
            settings, "LONG_TERM_MEMORY_ENABLED", True)),
        "long_term_extraction_global_enabled": bool(getattr(
            settings, "PROJECT_MEMORY_EXTRACTION_ENABLED", False)),
        "long_term_retrieval_global_enabled": bool(getattr(
            settings, "PROJECT_MEMORY_RETRIEVAL_ENABLED", False)),
    }


async def _index_counts(db: AsyncSession, user_id: int) -> Dict[str, Any]:
    version = current_index_version()
    entries = int(await db.scalar(
        select(func.count()).select_from(ConversationIndexEntry).where(
            ConversationIndexEntry.user_id == int(user_id),
            ConversationIndexEntry.is_deleted.is_(False),
            ConversationIndexEntry.is_excluded.is_(False),
            ConversationIndexEntry.index_version == version,
        )
    ) or 0)
    total_sessions = int(await db.scalar(
        select(func.count()).select_from(AgentSession).where(
            AgentSession.user_id == int(user_id),
        )
    ) or 0)
    indexed_sessions = int(await db.scalar(
        select(func.count(func.distinct(ConversationIndexEntry.session_id))).where(
            ConversationIndexEntry.user_id == int(user_id),
            ConversationIndexEntry.is_deleted.is_(False),
            ConversationIndexEntry.index_version == version,
        )
    ) or 0)
    pending = int(await db.scalar(
        select(func.count()).select_from(ConversationIndexJob).where(
            ConversationIndexJob.user_id == int(user_id),
            ConversationIndexJob.status.in_(("pending", "processing")),
        )
    ) or 0)
    failed = int(await db.scalar(
        select(func.count()).select_from(ConversationIndexJob).where(
            ConversationIndexJob.user_id == int(user_id),
            ConversationIndexJob.status == "failed",
        )
    ) or 0)
    last = (await db.execute(
        select(ConversationIndexJob)
        .where(ConversationIndexJob.user_id == int(user_id))
        .order_by(ConversationIndexJob.id.desc())
        .limit(1)
    )).scalar_one_or_none()
    return {
        "indexed_entries": entries,
        "total_sessions": total_sessions,
        "indexed_sessions": indexed_sessions,
        "session_coverage": round(
            indexed_sessions / total_sessions, 4
        ) if total_sessions else 1.0,
        "pending_jobs": pending,
        "failed_jobs": failed,
        "last_job": ({
            "id": int(last.id), "job_type": last.job_type, "status": last.status,
            "attempts": int(last.attempts or 0), "last_error": last.last_error,
            "updated_at": last.updated_at.isoformat() if last.updated_at else None,
        } if last else None),
    }


@router.get("/settings")
async def get_memory_settings(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return {
        "settings": await _settings_payload(db, current_user.id),
        "index": await _index_counts(db, current_user.id),
    }


@router.patch("/settings")
async def update_memory_settings(
    body: MemorySettingsPatch,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not any(value is not None for value in body.model_dump().values()):
        raise HTTPException(status_code=422, detail="至少提供一个要修改的开关")
    await repository.update_settings(db, current_user.id, body.model_dump())
    await db.commit()
    return {
        "settings": await _settings_payload(db, current_user.id),
        "index": await _index_counts(db, current_user.id),
    }


@router.get("/status")
async def memory_status(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return {
        "settings": await _settings_payload(db, current_user.id),
        "index": await _index_counts(db, current_user.id),
    }


@router.post("/reindex")
async def reindex_memory(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await repository.enqueue_reindex_job(db, user_id=current_user.id)
    await db.commit()
    return {"status": result, "index": await _index_counts(db, current_user.id)}


@router.put("/conversations/{conversation_id}/exclusion")
async def set_conversation_exclusion(
    conversation_id: int,
    body: ConversationExclusionPatch,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        await repository.set_exclusion(
            db, user_id=current_user.id, conversation_id=conversation_id,
            excluded=bool(body.excluded), reason=body.reason,
        )
    except LookupError:
        raise HTTPException(status_code=404, detail="会话不存在") from None
    await db.commit()
    return {"conversation_id": conversation_id, "excluded": bool(body.excluded)}


@router.post("/conversations/{conversation_id}/share")
async def share_conversation(
    conversation_id: int,
    body: ConversationShareRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    session = (await db.execute(
        select(AgentSession).where(
            AgentSession.id == conversation_id,
            AgentSession.user_id == current_user.id,
        )
    )).scalar_one_or_none()
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    project_id = int(body.project_id or session.project_id or 0)
    if project_id <= 0:
        raise HTTPException(status_code=422, detail="会话未绑定项目，不能共享到项目")
    try:
        share = await repository.share_to_project(
            db, user_id=current_user.id, conversation_id=conversation_id,
            project_id=project_id,
        )
    except LookupError:
        raise HTTPException(status_code=404, detail="会话不存在") from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except Exception as exc:  # noqa: BLE001 项目 ACL 拒绝按 404（不泄露存在性）
        from app.services.sandbox.common import SandboxError

        if isinstance(exc, SandboxError):
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from None
        raise
    await db.commit()
    return {
        "conversation_id": conversation_id,
        "project_id": int(share.project_id),
        "shared_by": int(share.shared_by),
    }


@router.delete("/conversations/{conversation_id}/share")
async def revoke_conversation_share(
    conversation_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        revoked = await repository.revoke_share(
            db, user_id=current_user.id, conversation_id=conversation_id,
        )
    except LookupError:
        raise HTTPException(status_code=404, detail="会话不存在") from None
    await db.commit()
    return {"conversation_id": conversation_id, "revoked": bool(revoked)}


# ── 长期记忆（Project / User Memory）管理 API ───────────────────────────

def _memory_payload(row) -> Dict[str, Any]:
    updated = getattr(row, "updated_at", None)
    return {
        "memory_id": int(row.id),
        "scope": row.scope,
        "type": row.memory_type,
        "title": row.title,
        "content": row.content,
        "confidence": round(float(row.confidence or 0.0), 3),
        "status": row.status,
        "project_id": row.project_id,
        "source_kind": row.source_kind,
        "source_run_id": row.source_run_id,
        "source_conversation_id": row.source_conversation_id,
        "source_message_ids": list(row.source_message_ids or [])[:12],
        "evidence_refs": list(row.evidence_refs or [])[:12],
        "valid_from": row.valid_from.isoformat() if row.valid_from else None,
        "valid_to": row.valid_to.isoformat() if row.valid_to else None,
        "supersedes_memory_id": row.supersedes_memory_id,
        "user_confirmed": bool(row.user_confirmed),
        "needs_review": bool((row.extra or {}).get("needs_review")),
        "conflict_with": list((row.extra or {}).get("conflict_with") or [])[:8],
        "extra": row.extra or {},
        "embedding_status": row.embedding_status,
        "updated_at": updated.isoformat() if updated else None,
    }


@router.get("/long-term/status")
async def long_term_status(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services.memory_runtime import repository as ltm_repository

    project_ids = await ltm_repository.accessible_project_ids(db, current_user.id)
    counts = await ltm_repository.count_by_status(
        db, user_id=current_user.id, project_ids=project_ids,
    )
    pending = await ltm_repository.pending_job_count(db, user_id=current_user.id)
    return {
        "enabled": bool(getattr(settings, "LONG_TERM_MEMORY_ENABLED", True)),
        "extraction_enabled": bool(getattr(
            settings, "PROJECT_MEMORY_EXTRACTION_ENABLED", False)),
        "retrieval_enabled": bool(getattr(
            settings, "PROJECT_MEMORY_RETRIEVAL_ENABLED", False)),
        "counts": counts,
        "pending_jobs": pending,
        "accessible_projects": len(project_ids),
    }


@router.get("/long-term")
async def list_long_term_memories(
    project_id: Optional[int] = Query(None, gt=0),
    scope: Optional[str] = Query(None),
    type: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services.memory_runtime import repository as ltm_repository

    rows = await ltm_repository.list_memories(
        db, user_id=current_user.id, project_id=project_id,
        scope=scope, memory_type=type, status=status,
        limit=limit, offset=offset,
    )
    return {
        "items": [_memory_payload(row) for row in rows],
        "limit": limit,
        "offset": offset,
    }


async def _read_agents_md_text(user_id: int) -> str:
    """读取当前用户 Store 中的 /memory/AGENTS.md（只读自己的 namespace）。"""
    from app.services.agent_runtime.persistence import CheckpointerFactory
    from app.services.memory_runtime.migration import (
        AGENTS_MEMORY_PATH, agents_md_text_from_item,
    )

    store = await CheckpointerFactory.get().get_store()
    if store is None:
        raise RuntimeError("store_disabled")
    item = await store.aget(("user_memory", str(int(user_id))), AGENTS_MEMORY_PATH)
    return agents_md_text_from_item(item)


@router.post("/long-term/migration/agents-md")
async def migrate_agents_md(
    body: AgentsMdMigrationRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """AGENTS.md → 结构化记忆：默认 dry-run，返回逐条对账与回滚批次。"""
    from app.services.memory_runtime import repository as ltm_repository
    from app.services.memory_runtime.migration import migrate_agents_md as _migrate

    if not bool(getattr(settings, "LONG_TERM_MEMORY_ENABLED", True)):
        raise HTTPException(status_code=422, detail="长期记忆未启用")
    if body.project_id:
        accessible = await ltm_repository.accessible_project_ids(db, current_user.id)
        if int(body.project_id) not in accessible:
            raise HTTPException(status_code=404, detail="项目不存在或无权限")
    try:
        text = await _read_agents_md_text(current_user.id)
    except RuntimeError:
        raise HTTPException(
            status_code=503, detail="记忆 Store 未启用，无法读取 AGENTS.md",
        ) from None
    except Exception:  # noqa: BLE001 Store 读取失败不应 500 泄露内部细节
        logger.warning("读取 AGENTS.md 失败 user=%s", current_user.id, exc_info=True)
        raise HTTPException(status_code=503, detail="读取记忆文件失败") from None

    result = await _migrate(
        db, user_id=current_user.id, text=text,
        project_id=body.project_id, dry_run=bool(body.dry_run),
        max_items=int(body.max_items),
    )
    if not body.dry_run:
        await db.commit()
    return result


@router.post("/long-term/migration/agents-md/rollback")
async def rollback_agents_md_migration(
    body: AgentsMdRollbackRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """按导入批次回滚：软删除该批次迁移记忆并清理派生索引。"""
    from app.services.memory_runtime.migration import rollback_migration

    result = await rollback_migration(
        db, user_id=current_user.id, batch_id=body.batch_id,
    )
    await db.commit()
    return result


@router.get("/long-term/{memory_id}")
async def get_long_term_memory(
    memory_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services.memory_runtime import repository as ltm_repository

    row = await ltm_repository.get_memory(db, memory_id, user_id=current_user.id)
    if row is None:
        raise HTTPException(status_code=404, detail="记忆不存在")
    return _memory_payload(row)


@router.post("/long-term/search")
async def search_long_term_memories(
    body: LongTermMemorySearch,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services.memory_runtime.retrieval import search_memory

    result = await search_memory(
        db, user_id=current_user.id, project_id=body.project_id,
        query=body.query, top_k=body.top_k,
    )
    return {
        "items": [
            {
                "memory_id": int(item.memory.id),
                "scope": item.memory.scope,
                "type": item.memory.memory_type,
                "content": item.memory.content,
                "confidence": round(float(item.memory.confidence or 0.0), 3),
                "status": item.memory.status,
                "project_id": item.memory.project_id,
                "source_run_id": item.memory.source_run_id,
                "evidence_refs": list(item.memory.evidence_refs or [])[:6],
                "score": round(float(item.score), 4),
                "dense_score": item.dense_score,
                "lexical_score": round(float(item.lexical_score), 4),
            }
            for item in result.items
        ],
        "candidates": result.candidates,
        "degraded": result.degraded,
        "scopes": result.scopes,
    }


@router.post("/long-term")
async def create_long_term_memory(
    body: LongTermMemoryCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services.memory_runtime import repository as ltm_repository
    from app.services.memory_runtime.models import MemoryCandidate
    from app.services.memory_runtime.writer import write_candidate

    from app.services.memory_runtime.models import (
        PROJECT_TYPES, SCOPES, USER_TYPES,
    )

    if body.scope not in SCOPES:
        raise HTTPException(status_code=422, detail=f"scope 必须是 {SCOPES}")
    allowed_types = USER_TYPES if body.scope == "user" else PROJECT_TYPES
    if body.type not in allowed_types:
        raise HTTPException(
            status_code=422,
            detail=f"{body.scope} 作用域只允许 type={allowed_types}",
        )
    if body.scope == "project" and not body.project_id:
        raise HTTPException(status_code=422, detail="项目记忆必须提供 project_id")
    if body.project_id:
        accessible = await ltm_repository.accessible_project_ids(db, current_user.id)
        if int(body.project_id) not in accessible:
            raise HTTPException(status_code=404, detail="项目不存在或无权限")
    candidate = MemoryCandidate(
        scope=body.scope,
        memory_type=body.type,
        content=body.content,
        title=body.title or "",
        confidence=float(body.confidence),
        source_kind="user_explicit",
        user_stated=True,
        evidence_refs=["user_manual"],
    )
    result = await write_candidate(
        db, candidate,
        owner_user_id=current_user.id,
        project_id=body.project_id,
    )
    await db.commit()
    return result


@router.post("/long-term/{memory_id}/confirm")
async def confirm_long_term_memory(
    memory_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await _apply_memory_feedback(
        db, current_user.id, memory_id, action="confirm",
    )


@router.post("/long-term/{memory_id}/correct")
async def correct_long_term_memory(
    memory_id: int,
    body: LongTermMemoryCorrect,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await _apply_memory_feedback(
        db, current_user.id, memory_id, action="correct",
        corrected_content=body.content, note=body.note,
    )


@router.post("/long-term/{memory_id}/reject")
async def reject_long_term_memory(
    memory_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await _apply_memory_feedback(
        db, current_user.id, memory_id, action="reject",
    )


@router.delete("/long-term/{memory_id}")
async def delete_long_term_memory(
    memory_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await _apply_memory_feedback(
        db, current_user.id, memory_id, action="delete",
    )


async def _apply_memory_feedback(
    db: AsyncSession, user_id: int, memory_id: int, *, action: str,
    corrected_content: Optional[str] = None, note: Optional[str] = None,
):
    from app.services.memory_runtime import repository as ltm_repository
    from app.services.memory_runtime.writer import apply_feedback

    row = await ltm_repository.get_memory(db, memory_id, user_id=user_id)
    if row is None:
        raise HTTPException(status_code=404, detail="记忆不存在")
    try:
        result = await apply_feedback(
            db, row, action=action, user_id=user_id,
            corrected_content=corrected_content, note=note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    await db.commit()
    return result
