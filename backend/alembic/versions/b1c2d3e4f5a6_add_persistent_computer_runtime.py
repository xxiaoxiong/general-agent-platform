"""Persistent Computer Runtime：运行时模板 / 能力快照 / 控制租约 / 访问票据。

Revision ID: b1c2d3e4f5a6
Revises: 200e5a4725cf
Create Date: 2026-12-04

- 新表由 init_db()/create_all 在开发环境自动创建，生产环境由本迁移创建；
- 本迁移对「开发环境已 create_all」幂等：存在即跳过，不重复建表/加列；
- 已有表（sandbox_instances / browser_sessions）的新增列必须走本迁移。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "b1c2d3e4f5a6"
down_revision: Union[str, None] = "200e5a4725cf"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tables() -> set[str]:
    return set(inspect(op.get_bind()).get_table_names())


def _columns(table: str) -> set[str]:
    return {item["name"] for item in inspect(op.get_bind()).get_columns(table)}


def _indexes(table: str) -> set[str]:
    return {item["name"] for item in inspect(op.get_bind()).get_indexes(table)}


def _index(name: str, table: str, columns: list[str], *, unique: bool = False) -> None:
    if name in _indexes(table):
        return
    op.create_index(name, table, columns, unique=unique)


def upgrade() -> None:
    existing = _tables()

    if "sandbox_runtime_templates" not in existing:
        op.create_table(
            "sandbox_runtime_templates",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(length=64), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("display_name", sa.String(length=120), nullable=False, server_default=""),
            sa.Column("description", sa.Text(), nullable=False),
            sa.Column("image", sa.String(length=255), nullable=False),
            sa.Column("image_digest", sa.String(length=160), nullable=True),
            sa.Column("runtime_type", sa.String(length=24), nullable=False,
                      server_default="docker"),
            sa.Column("capabilities_json", sa.JSON(), nullable=True),
            sa.Column("browser_enabled", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("desktop_enabled", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("computer_use_enabled", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("shm_size_bytes", sa.BigInteger(), nullable=False,
                      server_default=str(64 * 1024 * 1024)),
            sa.Column("security_profile", sa.JSON(), nullable=True),
            sa.Column("default_resource_profile_id", sa.Integer(),
                      sa.ForeignKey("sandbox_resource_profiles.id"), nullable=True),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("name", "version", name="uq_sandbox_runtime_template_version"),
        )
        _index("ix_sandbox_runtime_templates_id", "sandbox_runtime_templates", ["id"])
        _index("ix_sandbox_runtime_templates_name", "sandbox_runtime_templates", ["name"])
        _index("ix_sandbox_runtime_templates_enabled", "sandbox_runtime_templates",
               ["enabled", "name"])

    if "computer_control_leases" not in existing:
        op.create_table(
            "computer_control_leases",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("workspace_id", sa.Integer(),
                      sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
                      nullable=False, unique=True),
            sa.Column("sandbox_id", sa.Integer(), nullable=True),
            sa.Column("sandbox_generation", sa.Integer(), nullable=True),
            sa.Column("controller_type", sa.String(length=16), nullable=False,
                      server_default="none"),
            sa.Column("controller_id", sa.String(length=128), nullable=True),
            sa.Column("lease_token", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("status", sa.String(length=24), nullable=False, server_default="idle"),
            sa.Column("expires_at", sa.DateTime(), nullable=True),
            sa.Column("heartbeat_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
        _index("ix_computer_control_leases_id", "computer_control_leases", ["id"])
        _index("ix_computer_control_leases_workspace_id", "computer_control_leases",
               ["workspace_id"], unique=True)
        _index("ix_computer_control_lease_status", "computer_control_leases",
               ["controller_type", "expires_at"])

    if "computer_access_tickets" not in existing:
        op.create_table(
            "computer_access_tickets",
            sa.Column("id", sa.String(length=40), primary_key=True),
            sa.Column("workspace_id", sa.Integer(),
                      sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
                      nullable=False),
            sa.Column("sandbox_id", sa.Integer(), nullable=True),
            sa.Column("sandbox_generation", sa.Integer(), nullable=True),
            sa.Column("user_id", sa.Integer(),
                      sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("purpose", sa.String(length=24), nullable=False),
            sa.Column("token_hash", sa.String(length=64), nullable=False, unique=True),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("revoked_at", sa.DateTime(), nullable=True),
            sa.Column("last_used_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
        _index("ix_computer_access_tickets_workspace_id", "computer_access_tickets",
               ["workspace_id"])
        _index("ix_computer_access_tickets_sandbox_id", "computer_access_tickets",
               ["sandbox_id"])
        _index("ix_computer_access_tickets_user_id", "computer_access_tickets", ["user_id"])
        _index("ix_computer_access_tickets_purpose", "computer_access_tickets", ["purpose"])
        _index("ix_computer_access_tickets_token_hash", "computer_access_tickets",
               ["token_hash"], unique=True)
        _index("ix_computer_tickets_workspace_purpose", "computer_access_tickets",
               ["workspace_id", "purpose"])

    if "computer_run_bindings" not in existing:
        op.create_table(
            "computer_run_bindings",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("run_id", sa.String(length=80), nullable=False, unique=True),
            sa.Column("workspace_id", sa.Integer(),
                      sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
                      nullable=False),
            sa.Column("sandbox_id", sa.Integer(), nullable=True),
            sa.Column("sandbox_generation", sa.Integer(), nullable=True),
            sa.Column("runtime_template_id", sa.Integer(), nullable=True),
            sa.Column("runtime_template_version", sa.Integer(), nullable=True),
            sa.Column("image_digest", sa.String(length=160), nullable=True),
            sa.Column("capability_snapshot", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
        _index("ix_computer_run_bindings_id", "computer_run_bindings", ["id"])
        _index("ix_computer_run_bindings_run_id", "computer_run_bindings", ["run_id"],
               unique=True)
        _index("ix_computer_run_bindings_workspace_id", "computer_run_bindings",
               ["workspace_id"])

    sandbox_columns = _columns("sandbox_instances")
    with op.batch_alter_table("sandbox_instances") as batch_op:
        if "runtime_template_id" not in sandbox_columns:
            batch_op.add_column(sa.Column("runtime_template_id", sa.Integer(), nullable=True))
        if "runtime_template_version" not in sandbox_columns:
            batch_op.add_column(
                sa.Column("runtime_template_version", sa.Integer(), nullable=True))
        if "capabilities_json" not in sandbox_columns:
            batch_op.add_column(sa.Column("capabilities_json", sa.JSON(), nullable=True))
        if "last_capability_probe_at" not in sandbox_columns:
            batch_op.add_column(
                sa.Column("last_capability_probe_at", sa.DateTime(), nullable=True))
        if "runtime_health_status" not in sandbox_columns:
            batch_op.add_column(sa.Column("runtime_health_status", sa.String(length=24),
                                          nullable=False, server_default="unknown"))
        if "fk_sandbox_instances_runtime_template" not in {
            item["name"] for item in inspect(op.get_bind()).get_foreign_keys(
                "sandbox_instances")
        }:
            batch_op.create_foreign_key(
                "fk_sandbox_instances_runtime_template", "sandbox_runtime_templates",
                ["runtime_template_id"], ["id"],
            )
    _index("ix_sandbox_instances_runtime_template_id", "sandbox_instances",
           ["runtime_template_id"])

    browser_columns = _columns("browser_sessions")
    with op.batch_alter_table("browser_sessions") as batch_op:
        if "sandbox_id" not in browser_columns:
            batch_op.add_column(sa.Column("sandbox_id", sa.Integer(), nullable=True))
        if "sandbox_generation" not in browser_columns:
            batch_op.add_column(sa.Column("sandbox_generation", sa.Integer(), nullable=True))
        if "browser_runtime_id" not in browser_columns:
            batch_op.add_column(sa.Column("browser_runtime_id", sa.String(length=80),
                                          nullable=True))
        if "browser_profile_id" not in browser_columns:
            batch_op.add_column(sa.Column("browser_profile_id", sa.String(length=80),
                                          nullable=True))
        if "connection_status" not in browser_columns:
            batch_op.add_column(sa.Column("connection_status", sa.String(length=24),
                                          nullable=False, server_default="unknown"))
        if "last_seen_at" not in browser_columns:
            batch_op.add_column(sa.Column("last_seen_at", sa.DateTime(), nullable=True))
    _index("ix_browser_sessions_sandbox_id", "browser_sessions", ["sandbox_id"])
    _index("ix_browser_sessions_sandbox_generation", "browser_sessions",
           ["sandbox_id", "sandbox_generation"])


def downgrade() -> None:
    browser_columns = _columns("browser_sessions")
    browser_indexes = _indexes("browser_sessions")
    with op.batch_alter_table("browser_sessions") as batch_op:
        # SQLite batch 重建表时，索引必须先于列删除，否则会重建引用已删列的索引
        if "ix_browser_sessions_sandbox_generation" in browser_indexes:
            batch_op.drop_index("ix_browser_sessions_sandbox_generation")
        if "ix_browser_sessions_sandbox_id" in browser_indexes:
            batch_op.drop_index("ix_browser_sessions_sandbox_id")
        if "last_seen_at" in browser_columns:
            batch_op.drop_column("last_seen_at")
        if "connection_status" in browser_columns:
            batch_op.drop_column("connection_status")
        if "browser_profile_id" in browser_columns:
            batch_op.drop_column("browser_profile_id")
        if "browser_runtime_id" in browser_columns:
            batch_op.drop_column("browser_runtime_id")
        if "sandbox_generation" in browser_columns:
            batch_op.drop_column("sandbox_generation")
        if "sandbox_id" in browser_columns:
            batch_op.drop_column("sandbox_id")

    sandbox_columns = _columns("sandbox_instances")
    sandbox_indexes = _indexes("sandbox_instances")
    sandbox_fks = {
        item["name"] for item in inspect(op.get_bind()).get_foreign_keys(
            "sandbox_instances")
    }
    with op.batch_alter_table("sandbox_instances") as batch_op:
        # MySQL 下外键会依赖该列的索引，必须先删外键再删索引；
        # 反过来会报 1553 Cannot drop index ... needed in a foreign key constraint。
        if "fk_sandbox_instances_runtime_template" in sandbox_fks:
            batch_op.drop_constraint(
                "fk_sandbox_instances_runtime_template", type_="foreignkey")
        if "ix_sandbox_instances_runtime_template_id" in sandbox_indexes:
            batch_op.drop_index("ix_sandbox_instances_runtime_template_id")
        if "runtime_health_status" in sandbox_columns:
            batch_op.drop_column("runtime_health_status")
        if "last_capability_probe_at" in sandbox_columns:
            batch_op.drop_column("last_capability_probe_at")
        if "capabilities_json" in sandbox_columns:
            batch_op.drop_column("capabilities_json")
        if "runtime_template_version" in sandbox_columns:
            batch_op.drop_column("runtime_template_version")
        if "runtime_template_id" in sandbox_columns:
            batch_op.drop_column("runtime_template_id")

    existing = _tables()
    for table in (
        "computer_run_bindings", "computer_access_tickets",
        "computer_control_leases", "sandbox_runtime_templates",
    ):
        if table in existing:
            op.drop_table(table)
