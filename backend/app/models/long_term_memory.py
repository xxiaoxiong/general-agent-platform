"""结构化长期记忆（Project / User Memory，任务书 §5.3 / 阶段二设计）。

原始会话、工具回执、Task Board、Goal/WorkPlan 仍是权威事实来源；本表保存
**经过核验的派生记忆**，带来源、置信度、生命周期与替代关系，可审计、可纠正、
可按 ACL 检索。

生命周期：

    candidate → active → superseded / expired
         └────→ rejected
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    JSON, Boolean, DateTime, Float, Index, Integer, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class LongTermMemory(BaseModel):
    __tablename__ = "long_term_memories"
    __table_args__ = (
        Index("ix_long_term_memory_owner", "owner_user_id", "scope", "status", "memory_type"),
        Index("ix_long_term_memory_project", "project_id", "status", "memory_type"),
        Index("ix_long_term_memory_hash", "content_hash"),
        Index("ix_long_term_memory_source_session", "source_conversation_id"),
        Index("ix_long_term_memory_source_run", "source_run_id"),
        Index("ix_long_term_memory_validity", "status", "valid_to"),
    )

    owner_user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    # Project Scope 必填；User Scope 必须为空
    project_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # user | project
    scope: Mapped[str] = mapped_column(String(16), nullable=False, default="user")
    # preference / constraint / project_fact / decision / technical_finding
    # / pending_task / milestone
    memory_type: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)

    # ── 来源（必须可追溯；无来源推断不得进入 active）─────────────────────
    source_kind: Mapped[str] = mapped_column(String(32), nullable=True)
    source_conversation_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    source_run_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    source_message_ids: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    source_artifact_refs: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    evidence_refs: Mapped[list] = mapped_column(JSON, nullable=False, default=list)

    # ── 治理字段 ────────────────────────────────────────────────────────
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.5)
    # candidate | active | superseded | rejected | expired
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="candidate")
    valid_from: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    valid_to: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    supersedes_memory_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    extraction_run_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # 用户显式表达（可直接生效）还是模型推断（必须 candidate）
    user_confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # 检索相关元信息（tags / 版本 / 备注），不存敏感正文
    extra: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    # 向量索引状态：pending | indexed | degraded（Embedding 故障时降级为关键词）
    embedding_status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    embedding_model: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class LongTermMemoryJob(BaseModel):
    """Durable 提取/重建 Job（与 Run 终态同一事务入队，Worker 异步执行）。"""

    __tablename__ = "long_term_memory_jobs"
    __table_args__ = (
        UniqueConstraint("job_key", name="uq_long_term_memory_job_key"),
        Index("ix_long_term_memory_job_status", "status", "created_at"),
        Index("ix_long_term_memory_job_lease", "status", "lease_expires_at"),
        Index("ix_long_term_memory_job_run", "run_id", "status"),
    )

    job_key: Mapped[str] = mapped_column(String(220), nullable=False)
    # extract_run | reindex_user | rebuild_project | expire_source
    job_type: Mapped[str] = mapped_column(String(32), nullable=False, default="extract_run")
    run_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    session_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    user_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    project_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str] = mapped_column(Text, nullable=True)
    result: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class LongTermMemoryFeedback(BaseModel):
    """用户对记忆的确认 / 纠正 / 拒绝 / 删除审计。"""

    __tablename__ = "long_term_memory_feedback"
    __table_args__ = (
        Index("ix_long_term_memory_feedback_memory", "memory_id", "created_at"),
        Index("ix_long_term_memory_feedback_user", "user_id", "created_at"),
    )

    memory_id: Mapped[int] = mapped_column(Integer, nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    # confirm | correct | reject | delete
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    corrected_content: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    note: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
