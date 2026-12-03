"""Conversations API v2（§7）：会话列表/创建/消息历史。

会话语义（UX-10）：
- 会话绑定助手（缺省 = 默认助手）；切换会话不串消息/状态/文件；
- 列表按用户隔离（A22）；消息历史只读展示 Run 写回的对话记录。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.database import get_db
from app.models.agent import Agent, AgentRun, AgentSession, session_message_count_expr
from app.models.evolution import AgentEvaluation
from app.models.user import User
from app.services.agent_runtime.lifecycle import TERMINAL_STATUSES
from app.services.agent_runtime.repositories.run_repository import _sql_now
from app.services.agent_runtime.repositories.session_repository import SessionRepository

from app.api.common.schemas import (
    ConversationCreate, ConversationPatch, ConversationProjectPatch,
)
from app.api.common.serializers import conversation_to_dict

logger = logging.getLogger("ai_plat.api.conversations")

router = APIRouter(prefix="/conversations", tags=["conversations-v2"])


async def _get_owned_session(db: AsyncSession, session_id: int, user: User) -> AgentSession:
    res = await db.execute(
        select(AgentSession).where(
            AgentSession.id == session_id,
            AgentSession.user_id == user.id,
        )
    )
    session = res.scalar_one_or_none()
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return session


@router.get("")
async def list_conversations(
    assistant_id: Optional[int] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """会话列表（仅当前用户；可按助手过滤）。

    列表裁掉 messages 大列（长会话 JSON 达 MB 级，参与 ORDER BY filesort
    会撑爆 MySQL sort buffer 报 1038），消息条数改由 JSON 函数库内计算。
    """
    cond = AgentSession.user_id == current_user.id
    if assistant_id is not None:
        cond = and_(cond, AgentSession.agent_id == assistant_id)
    total = (await db.execute(select(func.count(AgentSession.id)).where(cond))).scalar()
    dialect = db.get_bind().dialect.name
    msg_count = session_message_count_expr(dialect)
    pin_order = AgentSession.pinned_at.desc()
    if dialect == "postgresql":
        pin_order = pin_order.nulls_last()
    res = await db.execute(
        select(AgentSession, msg_count.label("message_count"))
        .options(defer(AgentSession.messages))
        .where(cond)
        .order_by(pin_order, AgentSession.updated_at.desc(), AgentSession.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )
    sessions = res.all()
    return {
        "items": [conversation_to_dict(s, message_count=mc) for s, mc in sessions],
        "total": total, "page": page, "page_size": page_size,
    }


@router.post("")
async def create_conversation(
    body: ConversationCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """创建会话（缺省绑定默认助手，UX-01）。"""
    agent_id = body.assistant_id
    if agent_id is None:
        from app.services.assistant.default_assistant import ensure_default_assistant

        agent = await ensure_default_assistant(db, current_user.id, created_by=current_user.id)
        agent_id = agent.id
    else:
        res = await db.execute(
            select(Agent).where(Agent.id == agent_id, Agent.is_active == True)  # noqa: E712
        )
        agent = res.scalar_one_or_none()
        if agent is None or agent.owner_id not in (None, current_user.id):
            raise HTTPException(status_code=404, detail="助手不存在")

    session = AgentSession(
        agent_id=agent_id, user_id=current_user.id,
        title=body.title or "新对话", messages=[],
    )
    # Workspace Sandbox：显式项目需校验权限；未指定时在启用 Sandbox 的情况下
    # 挂接用户默认项目，保证文件工具 / 命令工具 / 文件面板共享同一 Workspace。
    if getattr(settings, "SANDBOX_ENABLED", False):
        from app.services.sandbox import acl as sandbox_acl
        from app.services.sandbox.common import sandbox_enabled_for
        from app.services.sandbox.projects import default_project

        if not sandbox_enabled_for(current_user.id, body.project_id):
            if body.project_id is not None:
                raise HTTPException(status_code=400, detail="项目未对当前用户开放")
            session.project_id = None
        elif body.project_id is not None:
            project, _role = await sandbox_acl.require_project_access(
                db, body.project_id, current_user, "operator",
            )
            session.project_id = project.id
        else:
            project = await default_project(db, current_user)
            session.project_id = project.id
    elif body.project_id is not None:
        raise HTTPException(status_code=400, detail="Sandbox 未启用，不能指定项目")
    db.add(session)
    await db.commit()
    await db.refresh(session)
    return conversation_to_dict(session)


@router.get("/{session_id}")
async def get_conversation(
    session_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """按 ID 读取当前用户的会话，支持从文档历史打开原会话。"""
    return conversation_to_dict(await _get_owned_session(db, session_id, current_user))


@router.patch("/{session_id}")
async def update_conversation(    session_id: int,
    body: ConversationPatch,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """在活动任务期间也可调整会话标题及置顶状态。"""
    updated = await SessionRepository(db).update_metadata(
        session_id, current_user.id, title=body.title, is_pinned=body.is_pinned,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="会话不存在")
    msg_count = session_message_count_expr(db.get_bind().dialect.name)
    row = await db.execute(
        select(AgentSession, msg_count.label("message_count"))
        .options(defer(AgentSession.messages))
        .where(AgentSession.id == session_id)
    )
    session, count = row.one()
    result = conversation_to_dict(session, message_count=count)
    await db.commit()
    return result


@router.patch("/{session_id}/project")
async def set_conversation_project(
    session_id: int,
    body: ConversationProjectPatch,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """切换会话所属项目（Workspace Sandbox）：只影响后续 Run，不改动历史文件。"""
    session = await _get_owned_session(db, session_id, current_user)
    if session.active_run_id:
        raise HTTPException(status_code=409, detail="任务执行中，暂不能切换项目")
    if not getattr(settings, "SANDBOX_ENABLED", False):
        raise HTTPException(status_code=400, detail="Sandbox 未启用")
    # 切换项目后旧的写租约/预览不属于当前项目，前端会重新获取；
    # 历史会话索引同步：撤销项目共享（避免把会话历史带到新项目），并更新条目项目归属。
    from sqlalchemy import update as _update
    from app.models.conversation_memory import ConversationIndexEntry
    from app.services.conversation_memory.repository import revoke_shares_for_session

    previous_project_id = session.project_id
    if body.project_id is not None:
        from app.services.sandbox import acl as sandbox_acl

        project, _role = await sandbox_acl.require_project_access(
            db, body.project_id, current_user, "operator",
        )
        session.project_id = project.id
        new_project_id = project.id
    else:
        session.project_id = None
        new_project_id = None
    if previous_project_id != new_project_id:
        await revoke_shares_for_session(db, session_id)
        await db.execute(
            _update(ConversationIndexEntry)
            .where(ConversationIndexEntry.session_id == session_id)
            .values(
                project_id=new_project_id, visibility_scope="user",
                updated_at=datetime.utcnow(),
            ),
            execution_options={"synchronize_session": False},
        )
    if body.project_id is not None:
        # 切换项目后旧的写租约/预览不属于当前项目，前端会重新获取
        from app.models.sandbox import Workspace
        from app.services.sandbox import runtime

        workspace = (await db.execute(
            select(Workspace).where(
                Workspace.project_id == project.id, Workspace.deleted_at.is_(None))
        )).scalar_one_or_none()
        if workspace is None:
            workspace = await runtime.ensure_workspace(
                db, project.id, project.owner_id, project.tenant_id)
        await runtime.touch_workspace(db, workspace.id)
    await db.commit()
    await db.refresh(session)
    return conversation_to_dict(session)


@router.get("/{session_id}/messages")
async def get_conversation_messages(
    session_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    session = await _get_owned_session(db, session_id, current_user)
    return {"items": session.messages or []}


@router.delete("/{session_id}")
async def delete_conversation(
    session_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # 锁住会话行，防止同一会话在拆除历史引用时被新的 Run 领取。
    session = (await db.execute(
        select(
            AgentSession.id,
            AgentSession.active_run_id,
            (AgentSession.active_run_lease_expires_at > _sql_now(db)).label("has_live_lease"),
        )
        .where(AgentSession.id == session_id, AgentSession.user_id == current_user.id)
        .with_for_update()
    )).one_or_none()
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在")

    # 没有执行权的旧 Run 仍可能在排队、等待审批或等待恢复。
    busy = await db.scalar(
        select(AgentRun.id)
        .where(
            AgentRun.session_id == session_id,
            or_(AgentRun.status.is_(None), AgentRun.status.not_in(TERMINAL_STATUSES)),
        )
        .limit(1)
    )
    if not busy and session.active_run_id and session.has_live_lease:
        # MySQL 快照可能尚未看到刚领取会话的 Run，租约可保护这段窗口。
        # 已进入终态的 Run 可以解除关联，即使历史数据残留了租约。
        claimed_status = await db.scalar(
            select(AgentRun.status).where(
                AgentRun.id == session.active_run_id, AgentRun.session_id == session_id,
            )
        )
        busy = claimed_status not in TERMINAL_STATUSES
    if busy:
        raise HTTPException(status_code=409, detail="会话仍有未完成的任务，请取消或等待任务结束后再删除")

    # 历史会话索引：先置删除标记（检索立即不可见），Qdrant 清理走异步 Job；
    # 排除/共享记录一并清理，避免撤销授权后残留。
    from app.models.conversation_memory import (
        ConversationMemoryExclusion, ConversationMemoryShare,
    )
    from app.services.conversation_memory.indexer import mark_session_deleted
    from app.services.conversation_memory.repository import enqueue_delete_job

    await mark_session_deleted(db, session_id)
    await enqueue_delete_job(db, session_id=session_id, user_id=current_user.id)
    # 长期记忆来源失效：立即标记不可检索，并异步清理派生向量索引
    try:
        from app.services.memory_runtime import repository as ltm_repository

        await ltm_repository.expire_by_source(db, conversation_id=session_id)
        await ltm_repository.enqueue_job(
            db, job_key=f"expire:session:{session_id}", job_type="expire_source",
            session_id=session_id, user_id=current_user.id,
        )
    except Exception:  # noqa: BLE001 记忆失效失败不阻断会话删除
        logger.warning("会话 %s 长期记忆失效处理失败（忽略）", session_id, exc_info=True)
    await db.execute(
        delete(ConversationMemoryExclusion).where(
            ConversationMemoryExclusion.conversation_id == session_id
        )
    )
    await db.execute(
        delete(ConversationMemoryShare).where(
            ConversationMemoryShare.conversation_id == session_id
        )
    )

    # Run、事件、Trace 和评测仍可按 Run 查询。仅解除已删除会话的可空外键引用。
    await db.execute(
        update(AgentEvaluation)
        .where(AgentEvaluation.session_id == session_id)
        .values(session_id=None, updated_at=AgentEvaluation.updated_at)
    )
    await db.execute(
        update(AgentRun)
        .where(AgentRun.session_id == session_id, AgentRun.status.in_(TERMINAL_STATUSES))
        .values(session_id=None, updated_at=AgentRun.updated_at)
    )
    await db.execute(delete(AgentSession).where(AgentSession.id == session_id))
    await db.commit()
    return {"message": "已删除"}
