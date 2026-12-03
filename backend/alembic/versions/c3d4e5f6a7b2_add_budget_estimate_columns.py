"""Run 预算估算来源持久化（任务书 §6：估算值必须可与真实 usage 区分）。

Revision ID: c3d4e5f6a7b2
Revises: b2c3d4e5f6a1
"""
from alembic import op
import sqlalchemy as sa

revision = "c3d4e5f6a7b2"
down_revision = "b2c3d4e5f6a1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("agent_runs") as batch_op:
        batch_op.add_column(sa.Column(
            "budget_tokens_estimated", sa.Integer(), nullable=False, server_default="0",
        ))
        batch_op.add_column(sa.Column(
            "budget_input_tokens_estimated", sa.Integer(), nullable=False,
            server_default="0",
        ))


def downgrade() -> None:
    with op.batch_alter_table("agent_runs") as batch_op:
        batch_op.drop_column("budget_input_tokens_estimated")
        batch_op.drop_column("budget_tokens_estimated")
