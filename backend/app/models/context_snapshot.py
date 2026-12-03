"""Working Context 快照版本历史（任务书 §5.2.3）。

``AgentRun.summary.working_context`` 只保留最新快照（快速读取入口）；
本表保存可追溯版本历史，使用 ``(run_id, version)`` 唯一约束实现 CAS：
并发写入同一版本只有一个成功，其余重新读取最新版本后递增重试。
"""
from sqlalchemy import JSON, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class AgentRunContextSnapshot(BaseModel):
    __tablename__ = "agent_run_context_snapshots"
    __table_args__ = (
        UniqueConstraint("run_id", "version", name="uq_agent_run_context_snapshot_version"),
        Index("ix_agent_run_context_snapshot_run", "run_id", "id"),
        Index("ix_agent_run_context_snapshot_digest", "run_id", "digest"),
    )

    run_id: Mapped[str] = mapped_column(String(36), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    digest: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    reason: Mapped[str] = mapped_column(String(64), nullable=False, default="milestone")
    # 快照正文（结构化 Working Context）
    snapshot: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    # 各权威来源水位（Task Board / Tool Ledger / Goal Iteration / Session / Workspace）
    source_watermarks: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    # 压缩/变更摘要（便于恢复与审计，不复制全文）
    summary: Mapped[str] = mapped_column(Text, nullable=True)
