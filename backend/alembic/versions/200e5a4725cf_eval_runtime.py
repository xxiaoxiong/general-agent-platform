"""DeepEval Evaluation Runtime：Metric Profile / EvalTrace / 独立 Metric Grade。

Revision ID: 200e5a4725cf
Revises: c3d4e5f6a7b2
"""
from alembic import op
import sqlalchemy as sa

revision = "200e5a4725cf"
down_revision = "c3d4e5f6a7b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eval_metric_profiles",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("task_types", sa.JSON(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("builtin", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False,
                  server_default=sa.func.now()),
    )
    op.create_index("ix_eval_metric_profiles_id", "eval_metric_profiles", ["id"])
    op.create_index("ix_eval_metric_profiles_key", "eval_metric_profiles",
                    ["key"], unique=True)

    op.create_table(
        "eval_metric_profile_versions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("profile_id", sa.Integer(),
                  sa.ForeignKey("eval_metric_profiles.id"), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("published_at", sa.DateTime(), nullable=False,
                  server_default=sa.func.now()),
        sa.UniqueConstraint("profile_id", "version_no",
                            name="uq_eval_metric_profile_version"),
    )
    op.create_index("ix_eval_metric_profile_versions_id",
                    "eval_metric_profile_versions", ["id"])
    op.create_index("ix_eval_metric_profile_versions_profile_id",
                    "eval_metric_profile_versions", ["profile_id"])
    op.create_index("ix_eval_metric_profile_versions_digest",
                    "eval_metric_profile_versions", ["digest"])

    with op.batch_alter_table("eval_runs") as batch_op:
        batch_op.add_column(sa.Column(
            "metric_profile_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column(
            "metric_profile_version_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("engine_mode", sa.String(length=16),
                                      nullable=True))
        batch_op.create_foreign_key(
            "fk_eval_runs_metric_profile", "eval_metric_profiles",
            ["metric_profile_id"], ["id"])
        batch_op.create_foreign_key(
            "fk_eval_runs_metric_profile_version",
            "eval_metric_profile_versions",
            ["metric_profile_version_id"], ["id"])
    op.create_index("ix_eval_runs_metric_profile_id", "eval_runs",
                    ["metric_profile_id"])
    op.create_index("ix_eval_runs_metric_profile_version_id", "eval_runs",
                    ["metric_profile_version_id"])

    with op.batch_alter_table("eval_grades") as batch_op:
        batch_op.add_column(sa.Column("engine", sa.String(length=24), nullable=True))
        batch_op.add_column(sa.Column("engine_version", sa.String(length=32),
                                      nullable=True))
        batch_op.add_column(sa.Column("metric_key", sa.String(length=64),
                                      nullable=True))
        batch_op.add_column(sa.Column("metric_version", sa.String(length=32),
                                      nullable=True))
        batch_op.add_column(sa.Column("threshold", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("latency_ms", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("trace_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column(
            "profile_version_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_eval_grades_profile_version", "eval_metric_profile_versions",
            ["profile_version_id"], ["id"])
    op.create_index("ix_eval_grades_engine", "eval_grades", ["engine"])
    op.create_index("ix_eval_grades_metric_key", "eval_grades", ["metric_key"])
    op.create_index("ix_eval_grades_trace_id", "eval_grades", ["trace_id"])
    op.create_index("ix_eval_grades_profile_version_id", "eval_grades",
                    ["profile_version_id"])
    op.create_index("ix_eval_grade_trial_metric", "eval_grades",
                    ["trial_id", "metric_key"])

    op.create_table(
        "eval_traces",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("eval_run_item_id", sa.Integer(),
                  sa.ForeignKey("eval_run_items.id"), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=True),
        sa.Column("turn_index", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("scope", sa.String(length=16), nullable=False, server_default="run"),
        sa.Column("source", sa.String(length=32), nullable=False,
                  server_default="platform_event_adapter"),
        sa.Column("trace_schema_version", sa.String(length=16), nullable=False,
                  server_default="1"),
        sa.Column("trace_payload", sa.JSON(), nullable=False),
        sa.Column("trace_digest", sa.String(length=64), nullable=False),
        sa.Column("redaction_status", sa.String(length=24), nullable=False,
                  server_default="redacted"),
        sa.Column("captured_at", sa.DateTime(), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("metadata", sa.JSON(), nullable=True),
    )
    op.create_index("ix_eval_traces_id", "eval_traces", ["id"])
    op.create_index("ix_eval_traces_eval_run_item_id", "eval_traces",
                    ["eval_run_item_id"])
    op.create_index("ix_eval_traces_run_id", "eval_traces", ["run_id"])
    op.create_index("ix_eval_traces_scope", "eval_traces", ["scope"])
    op.create_index("ix_eval_traces_trace_digest", "eval_traces",
                    ["trace_digest"])
    op.create_index("ix_eval_trace_item_run_scope", "eval_traces",
                    ["eval_run_item_id", "run_id", "scope"])


def downgrade() -> None:
    op.drop_index("ix_eval_trace_item_run_scope", table_name="eval_traces")
    op.drop_index("ix_eval_traces_trace_digest", table_name="eval_traces")
    op.drop_index("ix_eval_traces_scope", table_name="eval_traces")
    op.drop_index("ix_eval_traces_run_id", table_name="eval_traces")
    op.drop_index("ix_eval_traces_eval_run_item_id", table_name="eval_traces")
    op.drop_index("ix_eval_traces_id", table_name="eval_traces")
    op.drop_table("eval_traces")

    op.drop_index("ix_eval_grade_trial_metric", table_name="eval_grades")
    op.drop_index("ix_eval_grades_profile_version_id", table_name="eval_grades")
    op.drop_index("ix_eval_grades_trace_id", table_name="eval_grades")
    op.drop_index("ix_eval_grades_metric_key", table_name="eval_grades")
    op.drop_index("ix_eval_grades_engine", table_name="eval_grades")
    with op.batch_alter_table("eval_grades") as batch_op:
        batch_op.drop_constraint("fk_eval_grades_profile_version",
                                 type_="foreignkey")
        batch_op.drop_column("profile_version_id")
        batch_op.drop_column("trace_id")
        batch_op.drop_column("latency_ms")
        batch_op.drop_column("threshold")
        batch_op.drop_column("metric_version")
        batch_op.drop_column("metric_key")
        batch_op.drop_column("engine_version")
        batch_op.drop_column("engine")

    op.drop_index("ix_eval_runs_metric_profile_version_id", table_name="eval_runs")
    op.drop_index("ix_eval_runs_metric_profile_id", table_name="eval_runs")
    with op.batch_alter_table("eval_runs") as batch_op:
        batch_op.drop_constraint("fk_eval_runs_metric_profile_version",
                                 type_="foreignkey")
        batch_op.drop_constraint("fk_eval_runs_metric_profile",
                                 type_="foreignkey")
        batch_op.drop_column("engine_mode")
        batch_op.drop_column("metric_profile_version_id")
        batch_op.drop_column("metric_profile_id")

    op.drop_index("ix_eval_metric_profile_versions_digest",
                  table_name="eval_metric_profile_versions")
    op.drop_index("ix_eval_metric_profile_versions_profile_id",
                  table_name="eval_metric_profile_versions")
    op.drop_index("ix_eval_metric_profile_versions_id",
                  table_name="eval_metric_profile_versions")
    op.drop_table("eval_metric_profile_versions")

    op.drop_index("ix_eval_metric_profiles_key", table_name="eval_metric_profiles")
    op.drop_index("ix_eval_metric_profiles_id", table_name="eval_metric_profiles")
    op.drop_table("eval_metric_profiles")
