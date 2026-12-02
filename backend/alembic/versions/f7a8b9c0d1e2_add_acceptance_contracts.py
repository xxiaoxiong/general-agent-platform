"""验收契约与缺陷记录（任务书 §3.2 / §3.4）。

Revision ID: f7a8b9c0d1e2
Revises: b9c0d1e2f3a4
Create Date: 2026-12-02

说明：
- acceptance_contracts / acceptance_requirements 保存冻结契约与逐项证据；
- defect_records / defect_repair_attempts 保存结构化缺陷与每轮修复记录；
- 新表由 init_db() 在开发环境自动创建，生产环境由本迁移创建。
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "f7a8b9c0d1e2"
down_revision = "b9c0d1e2f3a4"
branch_labels = None
depends_on = None


def _has_table(name: str) -> bool:
    try:
        return sa.inspect(op.get_bind()).has_table(name)
    except Exception:  # noqa: BLE001
        return False


def upgrade() -> None:
    if not _has_table("acceptance_contracts"):
        op.create_table(
            "acceptance_contracts",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("project_id", sa.Integer(), nullable=False),
            sa.Column("task_key", sa.String(length=64), nullable=False),
            sa.Column("name", sa.String(length=200), nullable=False, server_default=""),
            sa.Column("requirement_text", sa.Text(), nullable=True),
            sa.Column("status", sa.String(length=16), nullable=False, server_default="draft"),
            sa.Column("run_id", sa.String(length=80), nullable=True),
            sa.Column("conversation_id", sa.Integer(), nullable=True),
            sa.Column("source_digest", sa.String(length=128), nullable=True),
            sa.Column("test_version", sa.String(length=64), nullable=True),
            sa.Column("contract_metadata", sa.JSON(), nullable=True),
            sa.Column("created_by", sa.Integer(), nullable=True),
            sa.Column("frozen_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
        )
        op.create_index("ix_acceptance_contracts_project_id", "acceptance_contracts",
                        ["project_id"])
        op.create_index("ix_acceptance_contracts_task_key", "acceptance_contracts",
                        ["task_key"])
        op.create_index("ix_acceptance_contracts_status", "acceptance_contracts",
                        ["status"])
        op.create_index("ix_acceptance_contracts_run_id", "acceptance_contracts",
                        ["run_id"])
        op.create_index("ix_acceptance_contract_project_task", "acceptance_contracts",
                        ["project_id", "task_key"])
    if not _has_table("acceptance_requirements"):
        op.create_table(
            "acceptance_requirements",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("contract_id", sa.Integer(), nullable=False),
            sa.Column("requirement_id", sa.String(length=64), nullable=False),
            sa.Column("description", sa.Text(), nullable=False),
            sa.Column("priority", sa.String(length=8), nullable=False, server_default="P0"),
            sa.Column("acceptance_type", sa.String(length=32), nullable=False,
                      server_default="browser"),
            sa.Column("module", sa.String(length=120), nullable=True),
            sa.Column("page", sa.String(length=160), nullable=True),
            sa.Column("api", sa.String(length=200), nullable=True),
            sa.Column("business_rule", sa.Text(), nullable=True),
            sa.Column("test_case_id", sa.String(length=120), nullable=True),
            sa.Column("expected", sa.Text(), nullable=True),
            sa.Column("actual", sa.Text(), nullable=True),
            sa.Column("required_evidence", sa.JSON(), nullable=True),
            sa.Column("evidence", sa.JSON(), nullable=True),
            sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
            sa.Column("source_digest", sa.String(length=128), nullable=True),
            sa.Column("test_version", sa.String(length=64), nullable=True),
            sa.Column("run_id", sa.String(length=80), nullable=True),
            sa.Column("executed_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
            sa.ForeignKeyConstraint(["contract_id"], ["acceptance_contracts.id"]),
            sa.UniqueConstraint("contract_id", "requirement_id",
                                name="uq_acceptance_requirement_contract_rid"),
        )
        op.create_index("ix_acceptance_requirements_contract_id", "acceptance_requirements",
                        ["contract_id"])
        op.create_index("ix_acceptance_requirements_status", "acceptance_requirements",
                        ["status"])
    if not _has_table("defect_records"):
        op.create_table(
            "defect_records",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("defect_id", sa.String(length=64), nullable=False),
            sa.Column("project_id", sa.Integer(), nullable=False),
            sa.Column("contract_id", sa.Integer(), nullable=True),
            sa.Column("requirement_id", sa.String(length=64), nullable=True),
            sa.Column("test_case_id", sa.String(length=120), nullable=True),
            sa.Column("severity", sa.String(length=16), nullable=False, server_default="major"),
            sa.Column("category", sa.String(length=24), nullable=False, server_default="backend"),
            sa.Column("title", sa.String(length=300), nullable=False),
            sa.Column("expected", sa.Text(), nullable=True),
            sa.Column("actual", sa.Text(), nullable=True),
            sa.Column("reproduction_steps", sa.Text(), nullable=True),
            sa.Column("evidence", sa.JSON(), nullable=True),
            sa.Column("suspected_files", sa.JSON(), nullable=True),
            sa.Column("root_cause", sa.Text(), nullable=True),
            sa.Column("repair_plan", sa.Text(), nullable=True),
            sa.Column("status", sa.String(length=16), nullable=False, server_default="open"),
            sa.Column("repair_attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("introduced_by", sa.String(length=64), nullable=True),
            sa.Column("fixed_commit", sa.String(length=64), nullable=True),
            sa.Column("source_digest", sa.String(length=128), nullable=True),
            sa.Column("regression_results", sa.JSON(), nullable=True),
            sa.Column("created_by", sa.Integer(), nullable=True),
            sa.Column("verified_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
            sa.ForeignKeyConstraint(["contract_id"], ["acceptance_contracts.id"]),
        )
        op.create_index("ix_defect_records_defect_id", "defect_records", ["defect_id"],
                        unique=True)
        op.create_index("ix_defect_records_project_id", "defect_records", ["project_id"])
        op.create_index("ix_defect_records_contract_id", "defect_records", ["contract_id"])
        op.create_index("ix_defect_records_requirement_id", "defect_records",
                        ["requirement_id"])
        op.create_index("ix_defect_records_severity", "defect_records", ["severity"])
        op.create_index("ix_defect_records_category", "defect_records", ["category"])
        op.create_index("ix_defect_records_status", "defect_records", ["status"])
        op.create_index("ix_defect_record_contract_status", "defect_records",
                        ["contract_id", "status"])
    if not _has_table("defect_repair_attempts"):
        op.create_table(
            "defect_repair_attempts",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("defect_id", sa.String(length=64), nullable=False),
            sa.Column("attempt_no", sa.Integer(), nullable=False),
            sa.Column("diff_summary", sa.Text(), nullable=True),
            sa.Column("changes", sa.JSON(), nullable=True),
            sa.Column("verification", sa.JSON(), nullable=True),
            sa.Column("result", sa.String(length=16), nullable=False, server_default="failed"),
            sa.Column("failure_reason", sa.Text(), nullable=True),
            sa.Column("source_digest", sa.String(length=128), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
            sa.ForeignKeyConstraint(["defect_id"], ["defect_records.defect_id"]),
            sa.UniqueConstraint("defect_id", "attempt_no",
                                name="uq_defect_attempt_defect_no"),
        )
        op.create_index("ix_defect_repair_attempts_defect_id", "defect_repair_attempts",
                        ["defect_id"])


def downgrade() -> None:
    for table in ("defect_repair_attempts", "defect_records",
                  "acceptance_requirements", "acceptance_contracts"):
        if _has_table(table):
            op.drop_table(table)
