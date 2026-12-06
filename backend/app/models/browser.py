"""Browser Automation Runtime 数据模型（任务书 §5）。

对象关系：
  User 1:N BrowserSession；BrowserSession 绑定 Run / Thread / Project / Workspace；
  User 1:N BrowserProfile（预留，加密存储登录态引用）；
  BrowserSession 1:N BrowserDownload（真实下载文件与平台交付物引用）。

设计约束：
- 会话身份与控制权必须持久化（进程重启不丢控制状态）；
- 明文 Cookie / 密码 / 长期令牌不得写入普通字段（storage_state_ref 指向加密存储）；
- 控制租约使用单调递增 ``control_lease_version`` 做 Fencing；
- 会话状态只表达生命周期，不表达页面业务结果。
"""
from datetime import datetime

from sqlalchemy import (
    JSON, Boolean, Column, DateTime, Integer, Index, String, Text, func,
)

from app.models.base import Base

# 会话生命周期（任务书 §5.4）
BROWSER_SESSION_STATUSES = (
    "created", "starting", "ready", "agent_running", "user_takeover",
    "waiting_approval", "interrupted", "closed", "expired", "failed",
)
BROWSER_SESSION_MODES = ("preview", "agent")
BROWSER_CONTROL_OWNERS = ("none", "agent", "user")


class BrowserSession(Base):
    """平台 Browser Session（服务端权威记录，不依赖 Browser Service 进程内状态）。"""

    __tablename__ = "browser_sessions"

    id = Column(String(40), primary_key=True)
    browser_service_session_id = Column(String(80), default="", nullable=False)
    run_id = Column(String(80), nullable=True, index=True)
    thread_id = Column(String(160), nullable=True)
    chat_session_id = Column(Integer, nullable=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    agent_id = Column(Integer, nullable=True)
    tenant_id = Column(String(64), nullable=True)
    project_id = Column(Integer, nullable=True, index=True)
    workspace_id = Column(Integer, nullable=True)
    # ── Computer Runtime 绑定（任务书 §7.1 / §11.3）──
    # 项目主链路的浏览器必须绑定到确定的 Sandbox Generation，Generation 变化后失效
    sandbox_id = Column(Integer, nullable=True, index=True)
    sandbox_generation = Column(Integer, nullable=True)
    browser_runtime_id = Column(String(80), nullable=True)
    browser_profile_id = Column(String(80), nullable=True)
    connection_status = Column(
        String(24), default="unknown", nullable=False, server_default="unknown")
    last_seen_at = Column(DateTime, nullable=True)
    mode = Column(String(16), default="agent", nullable=False, server_default="agent")
    profile_id = Column(String(40), nullable=True)
    status = Column(String(24), default="created", nullable=False, server_default="created")
    generation = Column(Integer, default=1, nullable=False, server_default="1")
    active_tab_id = Column(String(64), nullable=True)
    current_url = Column(Text, default="", nullable=False)
    current_title = Column(String(512), default="", nullable=False)
    control_owner = Column(String(16), default="none", nullable=False, server_default="none")
    control_lease_version = Column(Integer, default=0, nullable=False, server_default="0")
    control_lease_expires_at = Column(DateTime, nullable=True)
    keep_open = Column(Boolean, default=False, nullable=False, server_default="0")
    # 轻量可恢复页面状态（tab 元信息、当前 URL、待确认动作）；不得存 Cookie/密码
    checkpoint_json = Column(JSON, nullable=True)
    storage_state_ref = Column(String(255), nullable=True)
    expires_at = Column(DateTime, nullable=False)
    last_active_at = Column(DateTime, default=datetime.utcnow, nullable=False, server_default=func.now())
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow,
                        nullable=False, server_default=func.now())

    __table_args__ = (
        Index("ix_browser_sessions_user_status", "user_id", "status"),
        Index("ix_browser_sessions_run_status", "run_id", "status"),
        Index("ix_browser_sessions_sandbox_generation", "sandbox_id", "sandbox_generation"),
    )


class BrowserProfile(Base):
    """用户级浏览器 Profile（预留）。

    第一阶段只保存加密状态的**引用**，不保存明文 Cookie；
    Profile 与用户强绑定，不跨用户共享，读取/恢复时必须重新校验用户权限。
    """

    __tablename__ = "browser_profiles"

    id = Column(String(40), primary_key=True)
    user_id = Column(Integer, nullable=False, index=True)
    name = Column(String(120), default="", nullable=False)
    domain_hint = Column(String(255), default="", nullable=False)
    storage_state_ref = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow,
                        nullable=False, server_default=func.now())


class BrowserDownload(Base):
    """浏览器下载记录（真实文件 + 平台交付物引用）。"""

    __tablename__ = "browser_downloads"

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(String(40), nullable=False, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    run_id = Column(String(80), nullable=True)
    filename = Column(String(255), default="", nullable=False)
    mime = Column(String(160), default="", nullable=False)
    size = Column(Integer, default=0, nullable=False)
    sha256 = Column(String(64), default="", nullable=False)
    storage_path = Column(String(400), default="", nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, server_default=func.now())

    __table_args__ = (
        Index("ix_browser_downloads_session", "session_id", "created_at"),
    )
