"""Browser Automation Runtime：会话 / Profile / 下载记录。

Revision ID: b9c0d1e2f3a4
Revises: a6b7c8d9e0f1
Create Date: 2026-11-30

说明：
- Browser Session 由平台服务端持久化（进程重启不丢控制权与生命周期）；
- Profile 只保存加密状态引用，不落明文 Cookie；
- 下载记录指向平台受控交付物存储。
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "b9c0d1e2f3a4"
down_revision = "a6b7c8d9e0f1"
branch_labels = None
depends_on = None


def _has_table(name: str) -> bool:
    try:
        return sa.inspect(op.get_bind()).has_table(name)
    except Exception:  # noqa: BLE001
        return False


def upgrade() -> None:
    if not _has_table("browser_sessions"):
        op.create_table(
            "browser_sessions",
            sa.Column("id", sa.String(length=40), primary_key=True),
            sa.Column("browser_service_session_id", sa.String(length=80),
                      nullable=False, server_default=""),
            sa.Column("run_id", sa.String(length=80), nullable=True),
            sa.Column("thread_id", sa.String(length=160), nullable=True),
            sa.Column("chat_session_id", sa.Integer(), nullable=True),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("agent_id", sa.Integer(), nullable=True),
            sa.Column("tenant_id", sa.String(length=64), nullable=True),
            sa.Column("project_id", sa.Integer(), nullable=True),
            sa.Column("workspace_id", sa.Integer(), nullable=True),
            sa.Column("mode", sa.String(length=16), nullable=False, server_default="agent"),
            sa.Column("profile_id", sa.String(length=40), nullable=True),
            sa.Column("status", sa.String(length=24), nullable=False, server_default="created"),
            sa.Column("generation", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("active_tab_id", sa.String(length=64), nullable=True),
            sa.Column("current_url", sa.Text(), nullable=False),
            sa.Column("current_title", sa.String(length=512), nullable=False, server_default=""),
            sa.Column("control_owner", sa.String(length=16), nullable=False, server_default="none"),
            sa.Column("control_lease_version", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("control_lease_expires_at", sa.DateTime(), nullable=True),
            sa.Column("keep_open", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("checkpoint_json", sa.JSON(), nullable=True),
            sa.Column("storage_state_ref", sa.String(length=255), nullable=True),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("last_active_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_browser_sessions_user_id", "browser_sessions", ["user_id"])
        op.create_index("ix_browser_sessions_run_id", "browser_sessions", ["run_id"])
        op.create_index("ix_browser_sessions_chat_session_id", "browser_sessions",
                        ["chat_session_id"])
        op.create_index("ix_browser_sessions_project_id", "browser_sessions", ["project_id"])
        op.create_index("ix_browser_sessions_user_status", "browser_sessions",
                        ["user_id", "status"])
        op.create_index("ix_browser_sessions_run_status", "browser_sessions",
                        ["run_id", "status"])

    if not _has_table("browser_profiles"):
        op.create_table(
            "browser_profiles",
            sa.Column("id", sa.String(length=40), primary_key=True),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("name", sa.String(length=120), nullable=False, server_default=""),
            sa.Column("domain_hint", sa.String(length=255), nullable=False, server_default=""),
            sa.Column("storage_state_ref", sa.String(length=255), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_browser_profiles_user_id", "browser_profiles", ["user_id"])

    if not _has_table("browser_downloads"):
        op.create_table(
            "browser_downloads",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("session_id", sa.String(length=40), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("run_id", sa.String(length=80), nullable=True),
            sa.Column("filename", sa.String(length=255), nullable=False, server_default=""),
            sa.Column("mime", sa.String(length=160), nullable=False, server_default=""),
            sa.Column("size", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("sha256", sa.String(length=64), nullable=False, server_default=""),
            sa.Column("storage_path", sa.String(length=400), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_browser_downloads_session_id", "browser_downloads", ["session_id"])
        op.create_index("ix_browser_downloads_user_id", "browser_downloads", ["user_id"])
        op.create_index("ix_browser_downloads_session", "browser_downloads",
                        ["session_id", "created_at"])


def downgrade() -> None:
    for table in ("browser_downloads", "browser_profiles", "browser_sessions"):
        if _has_table(table):
            op.drop_table(table)
