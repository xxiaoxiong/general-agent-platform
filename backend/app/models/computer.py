"""Persistent Computer Runtime 控制面模型（任务书 §11.3 / §11.4 / §8.2）。

对象关系：
  Workspace 1:1 ComputerControlLease（Agent / User 唯一控制权）；
  Workspace 1:N ComputerAccessTicket（短时访问票据，只保存 Token Hash）；
  AgentRun 1:1 ComputerRunBinding（Run 与 Sandbox Generation / 模板 / 能力快照绑定）。

设计约束：
- 控制权是数据库权威记录，进程重启不丢；
- 票据绑定用户、Workspace、Sandbox Generation、用途和过期时间，明文不入库；
- Run 恢复必须先检查 Generation，禁止静默连接新容器继续旧命令。
"""
from datetime import datetime

from sqlalchemy import (
    JSON, Column, DateTime, ForeignKey, Index, Integer, String, func,
)

from app.models.base import Base

CONTROL_CONTROLLER_TYPES = ("none", "agent", "user")
CONTROL_LEASE_STATUSES = ("idle", "agent_controlled", "user_controlled")
COMPUTER_TICKET_PURPOSES = ("browser", "desktop", "terminal")


class ComputerControlLease(Base):
    """Computer 级唯一控制租约（任务书 §7.5）。

    优先复用该表作为 Browser / Desktop 共同的控制权来源；BrowserSession 的
    租约仍保留为浏览器内部 Fencing，二者在 ``session_service`` 中同步。
    """

    __tablename__ = "computer_control_leases"

    id = Column(Integer, primary_key=True, index=True)
    workspace_id = Column(
        Integer, ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False, unique=True, index=True)
    sandbox_id = Column(Integer, nullable=True)
    sandbox_generation = Column(Integer, nullable=True)
    controller_type = Column(
        String(16), default="none", nullable=False, server_default="none")
    controller_id = Column(String(128), nullable=True)
    lease_token = Column(Integer, default=0, nullable=False, server_default="0")
    status = Column(
        String(24), default="idle", nullable=False, server_default="idle")
    expires_at = Column(DateTime, nullable=True)
    heartbeat_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow,
                        nullable=False, server_default=func.now())

    __table_args__ = (
        Index("ix_computer_control_lease_status", "controller_type", "expires_at"),
    )


class ComputerAccessTicket(Base):
    """Computer 访问票据（任务书 §7.3 / §9.1）：只保存 Hash，不允许明文回传。"""

    __tablename__ = "computer_access_tickets"

    id = Column(String(40), primary_key=True)
    workspace_id = Column(
        Integer, ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False, index=True)
    sandbox_id = Column(Integer, nullable=True, index=True)
    sandbox_generation = Column(Integer, nullable=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False, index=True)
    purpose = Column(String(24), nullable=False, index=True)
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    expires_at = Column(DateTime, nullable=False)
    revoked_at = Column(DateTime, nullable=True)
    last_used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, server_default=func.now())

    __table_args__ = (
        Index("ix_computer_tickets_workspace_purpose", "workspace_id", "purpose"),
    )


class ComputerRunBinding(Base):
    """Run 与 Computer 的绑定快照（任务书 §8.2）。"""

    __tablename__ = "computer_run_bindings"

    id = Column(Integer, primary_key=True, index=True)
    run_id = Column(String(80), nullable=False, unique=True, index=True)
    workspace_id = Column(
        Integer, ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False, index=True)
    sandbox_id = Column(Integer, nullable=True)
    sandbox_generation = Column(Integer, nullable=True)
    runtime_template_id = Column(Integer, nullable=True)
    runtime_template_version = Column(Integer, nullable=True)
    image_digest = Column(String(160), nullable=True)
    capability_snapshot = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow,
                        nullable=False, server_default=func.now())
