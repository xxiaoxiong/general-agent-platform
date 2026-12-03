"""Context & Memory Runtime 第一阶段：Run 输入 Token 累计 + Working Context 快照表。

任务书 §6（输入/输出 Token 分别累计）与 §5.2.3（快照版本历史）。

Revision ID: a1b2c3d4e5f0
Revises: f7a8b9c0d1e2
"""
from alembic import op
import sqlalchemy as sa

revision = "a1b2c3d4e5f0"
down_revision = "f7a8b9c0d1e2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("agent_runs") as batch_op:
        batch_op.add_column(
            sa.Column("budget_input_tokens", sa.Integer(), nullable=False, server_default="0")
        )

    op.create_table(
        "agent_run_context_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("run_id", sa.String(36), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("digest", sa.String(64), nullable=False, server_default=""),
        sa.Column("reason", sa.String(64), nullable=False, server_default="milestone"),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("source_watermarks", sa.JSON(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("run_id", "version", name="uq_agent_run_context_snapshot_version"),
    )
    op.create_index(
        "ix_agent_run_context_snapshot_run", "agent_run_context_snapshots", ["run_id", "id"]
    )
    op.create_index(
        "ix_agent_run_context_snapshot_digest", "agent_run_context_snapshots",
        ["run_id", "digest"],
    )


def downgrade() -> None:
    op.drop_index("ix_agent_run_context_snapshot_digest", table_name="agent_run_context_snapshots")
    op.drop_index("ix_agent_run_context_snapshot_run", table_name="agent_run_context_snapshots")
    op.drop_table("agent_run_context_snapshots")
    with op.batch_alter_table("agent_runs") as batch_op:
        batch_op.drop_column("budget_input_tokens")
