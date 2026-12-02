"""验收契约与缺陷记录（任务书 §3.2 / §3.4）。

- AcceptanceContract：一次任务/一次 Run 的验收契约，冻结后实现方不能降低标准；
- AcceptanceRequirement：可追踪验收项（requirement_id / 优先级 / 类型 / 预期 / 证据 / 状态）；
- DefectRecord：结构化缺陷（证据引用 / 根因 / 修复计划 / 状态 / 回归结果）；
- DefectRepairAttempt：每轮修复的 diff 摘要与验证结果。

所有通过（passed）必须绑定 source_digest、run_id、test_version 与非空证据；
skipped / blocked / 未执行不计为通过。
"""
from datetime import datetime

from sqlalchemy import (
    JSON, Column, DateTime, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint, func,
)

from app.models.base import Base

CONTRACT_STATUSES = ("draft", "frozen", "closed")
REQUIREMENT_STATUSES = ("pending", "passed", "failed", "blocked", "skipped")
REQUIREMENT_PRIORITIES = ("P0", "P1", "P2")
DEFECT_STATUSES = (
    "open", "in_progress", "fixed", "verified", "closed", "reopened", "blocked",
)
DEFECT_SEVERITIES = ("blocker", "critical", "major", "minor", "trivial")
DEFECT_CATEGORIES = (
    "frontend", "api_contract", "backend", "database", "permission",
    "environment", "browser_compat", "test",
)


class AcceptanceContract(Base):
    """任务验收契约：一项任务一条（可带多次运行证据）。"""

    __tablename__ = "acceptance_contracts"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, nullable=False, index=True)
    task_key = Column(String(64), nullable=False, index=True)
    name = Column(String(200), nullable=False, default="")
    # 原始需求摘要（冻结后不得由实现方修改）
    requirement_text = Column(Text, default="")
    status = Column(String(16), nullable=False, default="draft", index=True)
    run_id = Column(String(80), nullable=True, index=True)
    conversation_id = Column(Integer, nullable=True)
    # 验收绑定的源码摘要 / 测试版本（冻结时固定）
    source_digest = Column(String(128), nullable=True)
    test_version = Column(String(64), nullable=True)
    contract_metadata = Column(JSON, default=dict)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    frozen_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow,
                        server_default=func.now())
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow,
                        server_default=func.now(), onupdate=datetime.utcnow)

    __table_args__ = (
        Index("ix_acceptance_contract_project_task", "project_id", "task_key"),
    )


class AcceptanceRequirement(Base):
    """契约中的单个验收项。冻结后只允许写结果，不允许改预期/优先级。"""

    __tablename__ = "acceptance_requirements"

    id = Column(Integer, primary_key=True, index=True)
    contract_id = Column(Integer, ForeignKey("acceptance_contracts.id"),
                         nullable=False, index=True)
    requirement_id = Column(String(64), nullable=False)
    description = Column(Text, nullable=False)
    priority = Column(String(8), nullable=False, default="P0")
    acceptance_type = Column(String(32), nullable=False, default="browser")
    module = Column(String(120), default="")
    page = Column(String(160), default="")
    api = Column(String(200), default="")
    business_rule = Column(Text, default="")
    test_case_id = Column(String(120), default="")
    expected = Column(Text, default="")
    actual = Column(Text, default="")
    required_evidence = Column(JSON, default=list)
    evidence = Column(JSON, default=dict)
    status = Column(String(16), nullable=False, default="pending", index=True)
    source_digest = Column(String(128), nullable=True)
    test_version = Column(String(64), nullable=True)
    run_id = Column(String(80), nullable=True)
    executed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow,
                        server_default=func.now())
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow,
                        server_default=func.now(), onupdate=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("contract_id", "requirement_id",
                         name="uq_acceptance_requirement_contract_rid"),
    )


class DefectRecord(Base):
    """结构化缺陷记录（浏览器证据 / 网络 / Console / 后端日志引用）。"""

    __tablename__ = "defect_records"

    id = Column(Integer, primary_key=True, index=True)
    defect_id = Column(String(64), nullable=False, unique=True, index=True)
    project_id = Column(Integer, nullable=False, index=True)
    contract_id = Column(Integer, ForeignKey("acceptance_contracts.id"),
                         nullable=True, index=True)
    requirement_id = Column(String(64), nullable=True, index=True)
    test_case_id = Column(String(120), default="")
    severity = Column(String(16), nullable=False, default="major", index=True)
    category = Column(String(24), nullable=False, default="backend", index=True)
    title = Column(String(300), nullable=False)
    expected = Column(Text, default="")
    actual = Column(Text, default="")
    reproduction_steps = Column(Text, default="")
    evidence = Column(JSON, default=dict)
    suspected_files = Column(JSON, default=list)
    root_cause = Column(Text, default="")
    repair_plan = Column(Text, default="")
    status = Column(String(16), nullable=False, default="open", index=True)
    repair_attempts = Column(Integer, nullable=False, default=0)
    introduced_by = Column(String(64), default="")
    fixed_commit = Column(String(64), default="")
    source_digest = Column(String(128), nullable=True)
    regression_results = Column(JSON, default=dict)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    verified_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow,
                        server_default=func.now())
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow,
                        server_default=func.now(), onupdate=datetime.utcnow)

    __table_args__ = (
        Index("ix_defect_record_contract_status", "contract_id", "status"),
    )


class DefectRepairAttempt(Base):
    """一轮修复记录：diff 摘要、涉及文件、验证结果与失败原因。"""

    __tablename__ = "defect_repair_attempts"

    id = Column(Integer, primary_key=True, index=True)
    defect_id = Column(String(64), ForeignKey("defect_records.defect_id"),
                       nullable=False, index=True)
    attempt_no = Column(Integer, nullable=False)
    diff_summary = Column(Text, default="")
    changes = Column(JSON, default=dict)
    verification = Column(JSON, default=dict)
    result = Column(String(16), nullable=False, default="failed")
    failure_reason = Column(Text, default="")
    source_digest = Column(String(128), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow,
                        server_default=func.now())

    __table_args__ = (
        UniqueConstraint("defect_id", "attempt_no",
                         name="uq_defect_attempt_defect_no"),
    )
