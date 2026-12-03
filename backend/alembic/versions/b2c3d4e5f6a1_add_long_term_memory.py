"""Project / User 结构化长期记忆（任务书 §5.3 / 阶段二设计）。

Revision ID: b2c3d4e5f6a1
Revises: a1b2c3d4e5f0
"""
from alembic import op
import sqlalchemy as sa

revision = "b2c3d4e5f6a1"
down_revision = "a1b2c3d4e5f0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 用户级长期记忆开关（复用会话记忆设置表，避免第二套用户偏好）
    with op.batch_alter_table("conversation_memory_settings") as batch_op:
        batch_op.add_column(sa.Column(
            "long_term_enabled", sa.Boolean(), nullable=False, server_default=sa.true(),
        ))
        batch_op.add_column(sa.Column(
            "long_term_extraction_enabled", sa.Boolean(), nullable=False,
            server_default=sa.true(),
        ))
        batch_op.add_column(sa.Column(
            "long_term_retrieval_enabled", sa.Boolean(), nullable=False,
            server_default=sa.true(),
        ))

    op.create_table(
        "long_term_memories",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("owner_user_id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=True),
        sa.Column("scope", sa.String(16), nullable=False, server_default="user"),
        sa.Column("memory_type", sa.String(32), nullable=False),
        sa.Column("title", sa.String(200), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("source_kind", sa.String(32), nullable=True),
        sa.Column("source_conversation_id", sa.Integer(), nullable=True),
        sa.Column("source_run_id", sa.String(36), nullable=True),
        sa.Column("source_message_ids", sa.JSON(), nullable=False),
        sa.Column("source_artifact_refs", sa.JSON(), nullable=False),
        sa.Column("evidence_refs", sa.JSON(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0.5"),
        sa.Column("status", sa.String(16), nullable=False, server_default="candidate"),
        sa.Column("valid_from", sa.DateTime(), nullable=True),
        sa.Column("valid_to", sa.DateTime(), nullable=True),
        sa.Column("supersedes_memory_id", sa.Integer(), nullable=True),
        sa.Column("content_hash", sa.String(64), nullable=False, server_default=""),
        sa.Column("extraction_run_id", sa.String(64), nullable=True),
        sa.Column("user_confirmed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("extra", sa.JSON(), nullable=False),
        sa.Column("embedding_status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("embedding_model", sa.String(160), nullable=False, server_default=""),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_long_term_memory_owner", "long_term_memories",
        ["owner_user_id", "scope", "status", "memory_type"],
    )
    op.create_index(
        "ix_long_term_memory_project", "long_term_memories",
        ["project_id", "status", "memory_type"],
    )
    op.create_index("ix_long_term_memory_hash", "long_term_memories", ["content_hash"])
    op.create_index(
        "ix_long_term_memory_source_session", "long_term_memories", ["source_conversation_id"]
    )
    op.create_index(
        "ix_long_term_memory_source_run", "long_term_memories", ["source_run_id"]
    )
    op.create_index(
        "ix_long_term_memory_validity", "long_term_memories", ["status", "valid_to"]
    )

    op.create_table(
        "long_term_memory_jobs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("job_key", sa.String(220), nullable=False),
        sa.Column("job_type", sa.String(32), nullable=False, server_default="extract_run"),
        sa.Column("run_id", sa.String(36), nullable=True),
        sa.Column("session_id", sa.Integer(), nullable=True),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("project_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lease_expires_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("job_key", name="uq_long_term_memory_job_key"),
    )
    op.create_index(
        "ix_long_term_memory_job_status", "long_term_memory_jobs", ["status", "created_at"]
    )
    op.create_index(
        "ix_long_term_memory_job_lease", "long_term_memory_jobs", ["status", "lease_expires_at"]
    )
    op.create_index(
        "ix_long_term_memory_job_run", "long_term_memory_jobs", ["run_id", "status"]
    )

    op.create_table(
        "long_term_memory_feedback",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("memory_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("corrected_content", sa.Text(), nullable=True),
        sa.Column("note", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_long_term_memory_feedback_memory", "long_term_memory_feedback",
        ["memory_id", "created_at"],
    )
    op.create_index(
        "ix_long_term_memory_feedback_user", "long_term_memory_feedback",
        ["user_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_long_term_memory_feedback_user", table_name="long_term_memory_feedback")
    op.drop_index("ix_long_term_memory_feedback_memory", table_name="long_term_memory_feedback")
    op.drop_table("long_term_memory_feedback")
    op.drop_index("ix_long_term_memory_job_run", table_name="long_term_memory_jobs")
    op.drop_index("ix_long_term_memory_job_lease", table_name="long_term_memory_jobs")
    op.drop_index("ix_long_term_memory_job_status", table_name="long_term_memory_jobs")
    op.drop_table("long_term_memory_jobs")
    op.drop_index("ix_long_term_memory_validity", table_name="long_term_memories")
    op.drop_index("ix_long_term_memory_source_run", table_name="long_term_memories")
    op.drop_index("ix_long_term_memory_source_session", table_name="long_term_memories")
    op.drop_index("ix_long_term_memory_hash", table_name="long_term_memories")
    op.drop_index("ix_long_term_memory_project", table_name="long_term_memories")
    op.drop_index("ix_long_term_memory_owner", table_name="long_term_memories")
    op.drop_table("long_term_memories")

    with op.batch_alter_table("conversation_memory_settings") as batch_op:
        batch_op.drop_column("long_term_retrieval_enabled")
        batch_op.drop_column("long_term_extraction_enabled")
        batch_op.drop_column("long_term_enabled")
