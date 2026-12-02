"""验收契约与缺陷记录 API（任务书 §3.2 / §3.4）。

核心约束：
- 契约冻结后预期/优先级/业务规则不可由实现方修改；
- ``passed`` 必须绑定与契约一致的 source_digest、run_id、test_version 和证据引用；
- ``blocked`` / ``skipped`` 不计为通过；
- 源码摘要变化时，已冻结契约的历史通过结果自动失效（回到 pending）；
- 缺陷修复必须记录每轮尝试，``fixed`` / ``verified`` / ``closed`` 有证据门槛。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.acceptance import (
    DEFECT_CATEGORIES, DEFECT_SEVERITIES, DEFECT_STATUSES, REQUIREMENT_PRIORITIES,
    REQUIREMENT_STATUSES, AcceptanceContract, AcceptanceRequirement, DefectRecord,
    DefectRepairAttempt,
)
from app.models.user import User
from app.services.sandbox import acl

router = APIRouter(prefix="/acceptance", tags=["acceptance"])

_REQUIRED_DIGEST_STATUSES = {"passed"}
_SEVERE_SEVERITIES = {"blocker", "critical"}
_RESOLVED_DEFECT_STATUSES = {"verified", "closed"}


# ────────────────────────────── 权限 ──────────────────────────────


async def _require_project(db: AsyncSession, user: User, project_id: int,
                           min_role: str = "viewer") -> None:
    if bool(getattr(user, "is_superuser", False)):
        return
    try:
        await acl.require_project_access(db, project_id, user, min_role)
    except Exception as exc:  # noqa: BLE001 统一转换为 HTTP 语义
        from app.services.sandbox.common import SandboxAccessDenied, SandboxNotFoundError

        if isinstance(exc, SandboxAccessDenied):
            raise HTTPException(403, str(exc))
        if isinstance(exc, SandboxNotFoundError):
            raise HTTPException(404, str(exc))
        raise


async def _require_contract(db: AsyncSession, user: User, contract_id: int,
                            min_role: str = "viewer") -> AcceptanceContract:
    contract = (await db.execute(
        select(AcceptanceContract).where(AcceptanceContract.id == contract_id)
    )).scalar_one_or_none()
    if contract is None:
        raise HTTPException(404, "验收契约不存在")
    await _require_project(db, user, int(contract.project_id), min_role)
    return contract


# ────────────────────────────── 数据模型 ──────────────────────────────


class RequirementInput(BaseModel):
    requirement_id: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1)
    priority: str = Field(default="P0", pattern="^(P0|P1|P2)$")
    acceptance_type: str = Field(default="browser", max_length=32)
    module: str = ""
    page: str = ""
    api: str = ""
    business_rule: str = ""
    test_case_id: str = ""
    expected: str = ""
    required_evidence: List[str] = Field(default_factory=list)


class ContractCreate(BaseModel):
    project_id: int
    task_key: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=200)
    requirement_text: str = ""
    run_id: Optional[str] = None
    conversation_id: Optional[int] = None
    source_digest: Optional[str] = None
    test_version: Optional[str] = "v1"
    contract_metadata: Dict[str, Any] = Field(default_factory=dict)
    requirements: List[RequirementInput] = Field(default_factory=list)
    freeze: bool = True


class ContractFreeze(BaseModel):
    source_digest: str = Field(min_length=8, max_length=128)
    test_version: str = Field(default="v1", max_length=64)
    run_id: Optional[str] = None
    conversation_id: Optional[int] = None


class RequirementResultUpdate(BaseModel):
    status: str
    actual: str = ""
    evidence: Dict[str, Any] = Field(default_factory=dict)
    test_case_id: Optional[str] = None
    source_digest: Optional[str] = None
    test_version: Optional[str] = None
    run_id: Optional[str] = None
    executed_at: Optional[str] = None


class DefectCreate(BaseModel):
    project_id: int
    defect_id: Optional[str] = Field(default=None, max_length=64)
    contract_id: Optional[int] = None
    requirement_id: Optional[str] = None
    test_case_id: str = ""
    severity: str = "major"
    category: str = "backend"
    title: str = Field(min_length=1, max_length=300)
    expected: str = ""
    actual: str = ""
    reproduction_steps: str = ""
    evidence: Dict[str, Any] = Field(default_factory=dict)
    suspected_files: List[str] = Field(default_factory=list)
    root_cause: str = ""
    repair_plan: str = ""
    introduced_by: str = ""


class DefectUpdate(BaseModel):
    severity: Optional[str] = None
    category: Optional[str] = None
    title: Optional[str] = None
    expected: Optional[str] = None
    actual: Optional[str] = None
    reproduction_steps: Optional[str] = None
    evidence: Optional[Dict[str, Any]] = None
    suspected_files: Optional[List[str]] = None
    root_cause: Optional[str] = None
    repair_plan: Optional[str] = None
    status: Optional[str] = None
    introduced_by: Optional[str] = None
    fixed_commit: Optional[str] = None
    source_digest: Optional[str] = None
    regression_results: Optional[Dict[str, Any]] = None


class DefectAttemptCreate(BaseModel):
    attempt_no: Optional[int] = None
    diff_summary: str = ""
    changes: Dict[str, Any] = Field(default_factory=dict)
    verification: Dict[str, Any] = Field(default_factory=dict)
    result: str = "failed"
    failure_reason: str = ""
    source_digest: Optional[str] = None


# ────────────────────────────── 工具函数 ──────────────────────────────


def _iso(value: datetime | None) -> Optional[str]:
    return value.isoformat() if value else None


def _parse_time(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise HTTPException(422, f"executed_at 不是合法时间：{value}")
    return parsed.replace(tzinfo=None) if parsed.tzinfo else parsed


def _has_value(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_has_value(item) for item in value.values())
    if isinstance(value, (list, tuple, set)):
        return any(_has_value(item) for item in value)
    if isinstance(value, str):
        return bool(value.strip())
    return value is not None


def _evidence_refs(evidence: Dict[str, Any]) -> bool:
    """证据必须带可追溯引用，而不是只有布尔标记。"""
    if not isinstance(evidence, dict) or not evidence:
        return False
    keys = {
        "ref", "file", "files", "url", "artifact", "artifacts", "screenshot",
        "screenshots", "network", "console", "backend_log", "log", "assertions",
        "run_evidence", "report",
    }
    return any(key in evidence and _has_value(evidence[key]) for key in keys)


def _requirement_dict(item: AcceptanceRequirement) -> Dict[str, Any]:
    return {
        "requirement_id": item.requirement_id,
        "description": item.description,
        "priority": item.priority,
        "acceptance_type": item.acceptance_type,
        "module": item.module or "",
        "page": item.page or "",
        "api": item.api or "",
        "business_rule": item.business_rule or "",
        "test_case_id": item.test_case_id or "",
        "expected": item.expected or "",
        "actual": item.actual or "",
        "required_evidence": list(item.required_evidence or []),
        "evidence": item.evidence or {},
        "status": item.status,
        "source_digest": item.source_digest,
        "test_version": item.test_version,
        "run_id": item.run_id,
        "executed_at": _iso(item.executed_at),
    }


def _contract_dict(contract: AcceptanceContract, requirements: List[AcceptanceRequirement],
                   defects: Optional[List[DefectRecord]] = None) -> Dict[str, Any]:
    return {
        "id": contract.id,
        "project_id": contract.project_id,
        "task_key": contract.task_key,
        "name": contract.name or "",
        "requirement_text": contract.requirement_text or "",
        "status": contract.status,
        "run_id": contract.run_id,
        "conversation_id": contract.conversation_id,
        "source_digest": contract.source_digest,
        "test_version": contract.test_version,
        "metadata": contract.contract_metadata or {},
        "frozen_at": _iso(contract.frozen_at),
        "created_at": _iso(contract.created_at),
        "updated_at": _iso(contract.updated_at),
        "requirements": [_requirement_dict(item) for item in requirements],
        "defects": [_defect_dict(item) for item in (defects or [])],
    }


def _defect_dict(item: DefectRecord) -> Dict[str, Any]:
    return {
        "defect_id": item.defect_id,
        "project_id": item.project_id,
        "contract_id": item.contract_id,
        "requirement_id": item.requirement_id,
        "test_case_id": item.test_case_id or "",
        "severity": item.severity,
        "category": item.category,
        "title": item.title,
        "expected": item.expected or "",
        "actual": item.actual or "",
        "reproduction_steps": item.reproduction_steps or "",
        "evidence": item.evidence or {},
        "suspected_files": list(item.suspected_files or []),
        "root_cause": item.root_cause or "",
        "repair_plan": item.repair_plan or "",
        "status": item.status,
        "repair_attempts": int(item.repair_attempts or 0),
        "introduced_by": item.introduced_by or "",
        "fixed_commit": item.fixed_commit or "",
        "source_digest": item.source_digest,
        "regression_results": item.regression_results or {},
        "verified_at": _iso(item.verified_at),
        "created_at": _iso(item.created_at),
        "updated_at": _iso(item.updated_at),
    }


def _attempt_dict(item: DefectRepairAttempt) -> Dict[str, Any]:
    return {
        "defect_id": item.defect_id,
        "attempt_no": item.attempt_no,
        "diff_summary": item.diff_summary or "",
        "changes": item.changes or {},
        "verification": item.verification or {},
        "result": item.result,
        "failure_reason": item.failure_reason or "",
        "source_digest": item.source_digest,
        "created_at": _iso(item.created_at),
    }


async def _contract_requirements(db: AsyncSession, contract_id: int) -> List[AcceptanceRequirement]:
    return (await db.execute(
        select(AcceptanceRequirement)
        .where(AcceptanceRequirement.contract_id == contract_id)
        .order_by(AcceptanceRequirement.id)
    )).scalars().all()


async def _contract_defects(db: AsyncSession, contract_id: int) -> List[DefectRecord]:
    return (await db.execute(
        select(DefectRecord)
        .where(DefectRecord.contract_id == contract_id)
        .order_by(DefectRecord.id)
    )).scalars().all()


def _freeze_contract(contract: AcceptanceContract, *, source_digest: str,
                     test_version: str, run_id: Optional[str],
                     conversation_id: Optional[int]) -> None:
    previous_digest = contract.source_digest
    changed = bool(previous_digest and previous_digest != source_digest)
    contract.status = "frozen"
    contract.source_digest = source_digest
    contract.test_version = test_version
    if run_id:
        contract.run_id = run_id
    if conversation_id is not None:
        contract.conversation_id = conversation_id
    if contract.frozen_at is None:
        contract.frozen_at = datetime.utcnow()
    if changed:
        metadata = dict(contract.contract_metadata or {})
        history = list(metadata.get("digest_invalidations") or [])
        history.append({
            "at": datetime.utcnow().isoformat(),
            "from": previous_digest,
            "to": source_digest,
        })
        metadata["digest_invalidations"] = history[-20:]
        contract.contract_metadata = metadata


# ────────────────────────────── 契约 API ──────────────────────────────


@router.post("/contracts")
async def create_contract(
    body: ContractCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    await _require_project(db, current_user, body.project_id, "operator")
    existing = (await db.execute(
        select(AcceptanceContract).where(
            AcceptanceContract.project_id == body.project_id,
            AcceptanceContract.task_key == body.task_key,
        )
    )).scalars().all()
    if existing:
        raise HTTPException(409, f"项目 {body.project_id} 已存在任务 {body.task_key} 的验收契约")
    if not body.requirements:
        raise HTTPException(422, "契约至少需要一个验收项")
    seen = set()
    for item in body.requirements:
        if item.requirement_id in seen:
            raise HTTPException(422, f"requirement_id 重复：{item.requirement_id}")
        seen.add(item.requirement_id)
        if item.priority not in REQUIREMENT_PRIORITIES:
            raise HTTPException(422, f"非法优先级：{item.priority}")
    contract = AcceptanceContract(
        project_id=body.project_id, task_key=body.task_key, name=body.name,
        requirement_text=body.requirement_text, status="draft",
        run_id=body.run_id, conversation_id=body.conversation_id,
        source_digest=body.source_digest, test_version=body.test_version or "v1",
        contract_metadata=dict(body.contract_metadata or {}),
        created_by=current_user.id,
    )
    db.add(contract)
    await db.flush()
    for item in body.requirements:
        db.add(AcceptanceRequirement(
            contract_id=contract.id,
            requirement_id=item.requirement_id,
            description=item.description,
            priority=item.priority,
            acceptance_type=item.acceptance_type,
            module=item.module,
            page=item.page,
            api=item.api,
            business_rule=item.business_rule,
            test_case_id=item.test_case_id,
            expected=item.expected,
            required_evidence=list(item.required_evidence or []),
            status="pending",
        ))
    if body.freeze:
        if not body.source_digest:
            raise HTTPException(422, "冻结契约必须提供 source_digest")
        _freeze_contract(
            contract, source_digest=body.source_digest,
            test_version=body.test_version or "v1",
            run_id=body.run_id, conversation_id=body.conversation_id,
        )
    await db.commit()
    await db.refresh(contract)
    return _contract_dict(contract, await _contract_requirements(db, contract.id))


@router.get("/contracts")
async def list_contracts(
    project_id: Optional[int] = None,
    task_key: Optional[str] = None,
    status: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    if project_id is None and not bool(getattr(current_user, "is_superuser", False)):
        raise HTTPException(422, "查询验收契约必须指定 project_id")
    if project_id is not None:
        await _require_project(db, current_user, project_id, "viewer")
    stmt = select(AcceptanceContract)
    if project_id is not None:
        stmt = stmt.where(AcceptanceContract.project_id == project_id)
    if task_key:
        stmt = stmt.where(AcceptanceContract.task_key == task_key)
    if status:
        stmt = stmt.where(AcceptanceContract.status == status)
    rows = (await db.execute(stmt.order_by(AcceptanceContract.id.desc()))).scalars().all()
    return {"items": [
        {
            "id": row.id, "project_id": row.project_id, "task_key": row.task_key,
            "name": row.name or "", "status": row.status,
            "run_id": row.run_id, "source_digest": row.source_digest,
            "test_version": row.test_version,
            "frozen_at": _iso(row.frozen_at), "created_at": _iso(row.created_at),
        }
        for row in rows
    ]}


@router.get("/contracts/{contract_id}")
async def get_contract(
    contract_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    contract = await _require_contract(db, current_user, contract_id)
    return _contract_dict(
        contract, await _contract_requirements(db, contract.id),
        await _contract_defects(db, contract.id),
    )


@router.post("/contracts/{contract_id}/freeze")
async def freeze_contract(
    contract_id: int,
    body: ContractFreeze,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    contract = await _require_contract(db, current_user, contract_id, "operator")
    if contract.status == "closed":
        raise HTTPException(409, "契约已关闭，不能重新冻结")
    requirements = await _contract_requirements(db, contract.id)
    if not requirements:
        raise HTTPException(422, "契约没有验收项，不能冻结")
    digest_changed = bool(
        contract.status == "frozen" and contract.source_digest
        and contract.source_digest != body.source_digest
    )
    _freeze_contract(
        contract, source_digest=body.source_digest,
        test_version=body.test_version, run_id=body.run_id,
        conversation_id=body.conversation_id,
    )
    if digest_changed:
        # 源码变化后旧结果失效，重新执行后才能再次 passed。
        for item in requirements:
            item.status = "pending"
            item.actual = ""
            item.evidence = {}
            item.source_digest = None
            item.test_version = None
            item.run_id = None
            item.executed_at = None
    await db.commit()
    await db.refresh(contract)
    return _contract_dict(contract, await _contract_requirements(db, contract.id))


@router.patch("/contracts/{contract_id}/requirements/{requirement_id}")
async def update_requirement_result(
    contract_id: int,
    requirement_id: str,
    body: RequirementResultUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    contract = await _require_contract(db, current_user, contract_id, "operator")
    if contract.status == "draft":
        raise HTTPException(409, "契约尚未冻结，不能写入验收结果")
    if body.status not in REQUIREMENT_STATUSES:
        raise HTTPException(422, f"非法状态：{body.status}")
    item = (await db.execute(
        select(AcceptanceRequirement).where(
            AcceptanceRequirement.contract_id == contract.id,
            AcceptanceRequirement.requirement_id == requirement_id,
        )
    )).scalar_one_or_none()
    if item is None:
        raise HTTPException(404, "验收项不存在")
    effective_digest = body.source_digest or contract.source_digest
    effective_run = body.run_id or contract.run_id
    effective_version = body.test_version or contract.test_version
    if body.status in _REQUIRED_DIGEST_STATUSES:
        if contract.status != "frozen":
            raise HTTPException(409, "契约未冻结，passed 不计入验收")
        if not contract.source_digest:
            raise HTTPException(422, "契约未绑定 source_digest，不能标记 passed")
        if not effective_digest or effective_digest != contract.source_digest:
            raise HTTPException(
                409,
                f"验收证据源码摘要 {effective_digest or '空'} 与契约 "
                f"{contract.source_digest} 不一致，旧结果不能用于新源码",
            )
        if not effective_run:
            raise HTTPException(422, "passed 必须绑定 run_id")
        if not effective_version:
            raise HTTPException(422, "passed 必须绑定 test_version")
        if not _evidence_refs(body.evidence):
            raise HTTPException(422, "passed 必须提供可追溯证据引用（file/ref/url/assertions 等）")
        missing = [name for name in (item.required_evidence or [])
                   if not _has_value(body.evidence.get(name))]
        if missing:
            raise HTTPException(422, f"缺少必需证据类型：{', '.join(missing)}")
    if body.status == "blocked" and len((body.actual or "").strip()) < 4 and not _has_value(body.evidence):
        raise HTTPException(422, "blocked 必须说明阻塞原因或提供阻塞证据")

    item.status = body.status
    item.actual = body.actual or ""
    item.evidence = dict(body.evidence or {})
    item.source_digest = effective_digest if body.status == "passed" else item.source_digest
    item.test_version = effective_version if body.status == "passed" else item.test_version
    item.run_id = effective_run if body.status == "passed" else item.run_id
    if body.test_case_id is not None:
        item.test_case_id = body.test_case_id
    executed_at = _parse_time(body.executed_at)
    if executed_at is None and body.status in ("passed", "failed"):
        executed_at = datetime.utcnow()
    if executed_at is not None:
        item.executed_at = executed_at
    await db.commit()
    await db.refresh(item)
    return _requirement_dict(item)


@router.get("/contracts/{contract_id}/gate")
async def contract_gate(
    contract_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    contract = await _require_contract(db, current_user, contract_id)
    requirements = await _contract_requirements(db, contract.id)
    defects = await _contract_defects(db, contract.id)
    metadata = dict(contract.contract_metadata or {})
    gate_priorities = metadata.get("gate_priorities") or ["P0"]
    required = [item for item in requirements if item.priority in gate_priorities]
    counts: Dict[str, int] = {status: 0 for status in REQUIREMENT_STATUSES}
    for item in requirements:
        counts[item.status] = counts.get(item.status, 0) + 1
    failures: List[str] = []
    if contract.status != "frozen":
        failures.append("契约未冻结")
    if not contract.source_digest:
        failures.append("契约未绑定 source_digest")
    if not contract.run_id:
        failures.append("契约未绑定 run_id")
    if not required:
        failures.append("没有强制验收项（gate_priorities）")
    for item in required:
        if item.status != "passed":
            failures.append(f"强制验收项 {item.requirement_id} 状态为 {item.status}")
            continue
        if item.source_digest and item.source_digest != contract.source_digest:
            failures.append(f"强制验收项 {item.requirement_id} 的源码摘要已过期")
        if not _evidence_refs(item.evidence or {}):
            failures.append(f"强制验收项 {item.requirement_id} 缺少证据引用")
    severe_unexplained = []
    for defect in defects:
        if defect.severity not in _SEVERE_SEVERITIES:
            continue
        if defect.status in _RESOLVED_DEFECT_STATUSES:
            continue
        explained = defect.status == "blocked" and bool(
            (defect.root_cause or "").strip() or (defect.repair_plan or "").strip()
        )
        if not explained:
            severe_unexplained.append(defect.defect_id)
    if severe_unexplained:
        failures.append("存在未解释的严重缺陷：" + ", ".join(severe_unexplained))
    status = "passed" if not failures else (
        "blocked" if any(item.status == "blocked" for item in required)
        and not any(item.status == "failed" for item in required)
        else "failed"
    )
    return {
        "contract_id": contract.id,
        "task_key": contract.task_key,
        "project_id": contract.project_id,
        "status": status,
        "counts": counts,
        "required_total": len(required),
        "required_passed": sum(1 for item in required if item.status == "passed"),
        "blocked_requirements": [item.requirement_id for item in required
                                 if item.status == "blocked"],
        "failed_requirements": [item.requirement_id for item in required
                                if item.status == "failed"],
        "severe_unexplained_defects": severe_unexplained,
        "failures": failures,
        "source_digest": contract.source_digest,
        "test_version": contract.test_version,
        "run_id": contract.run_id,
    }


# ────────────────────────────── 缺陷 API ──────────────────────────────


@router.post("/defects")
async def create_defect(
    body: DefectCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    await _require_project(db, current_user, body.project_id, "operator")
    if body.severity not in DEFECT_SEVERITIES:
        raise HTTPException(422, f"非法严重程度：{body.severity}")
    if body.category not in DEFECT_CATEGORIES:
        raise HTTPException(422, f"非法缺陷分类：{body.category}")
    contract = None
    if body.contract_id is not None:
        contract = await _require_contract(db, current_user, body.contract_id, "operator")
        if int(contract.project_id) != body.project_id:
            raise HTTPException(422, "缺陷与契约不属于同一项目")
        if body.requirement_id:
            exists = (await db.execute(
                select(AcceptanceRequirement.id).where(
                    AcceptanceRequirement.contract_id == contract.id,
                    AcceptanceRequirement.requirement_id == body.requirement_id,
                )
            )).scalar_one_or_none()
            if exists is None:
                raise HTTPException(422, f"契约中不存在验收项 {body.requirement_id}")
    defect_id = (body.defect_id or "").strip() or (
        f"DEF-{datetime.utcnow():%Y%m%d%H%M%S}-{int(datetime.utcnow().timestamp() * 1000) % 100000:05d}"
    )
    if (await db.execute(
        select(DefectRecord.id).where(DefectRecord.defect_id == defect_id)
    )).scalar_one_or_none() is not None:
        raise HTTPException(409, f"缺陷 ID 已存在：{defect_id}")
    defect = DefectRecord(
        defect_id=defect_id, project_id=body.project_id,
        contract_id=body.contract_id, requirement_id=body.requirement_id,
        test_case_id=body.test_case_id, severity=body.severity,
        category=body.category, title=body.title, expected=body.expected,
        actual=body.actual, reproduction_steps=body.reproduction_steps,
        evidence=dict(body.evidence or {}), suspected_files=list(body.suspected_files or []),
        root_cause=body.root_cause, repair_plan=body.repair_plan,
        status="open", introduced_by=body.introduced_by,
        created_by=current_user.id,
    )
    db.add(defect)
    await db.commit()
    await db.refresh(defect)
    return _defect_dict(defect)


@router.get("/defects")
async def list_defects(
    project_id: Optional[int] = None,
    contract_id: Optional[int] = None,
    status: Optional[str] = None,
    severity: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    if contract_id is not None:
        contract = await _require_contract(db, current_user, contract_id)
        project_id = int(contract.project_id)
    if project_id is None and not bool(getattr(current_user, "is_superuser", False)):
        raise HTTPException(422, "查询缺陷必须指定 project_id 或 contract_id")
    if project_id is not None:
        await _require_project(db, current_user, project_id, "viewer")
    stmt = select(DefectRecord)
    if project_id is not None:
        stmt = stmt.where(DefectRecord.project_id == project_id)
    if contract_id is not None:
        stmt = stmt.where(DefectRecord.contract_id == contract_id)
    if status:
        stmt = stmt.where(DefectRecord.status == status)
    if severity:
        stmt = stmt.where(DefectRecord.severity == severity)
    rows = (await db.execute(stmt.order_by(DefectRecord.id.desc()))).scalars().all()
    return {"items": [_defect_dict(row) for row in rows]}


async def _require_defect(db: AsyncSession, user: User, defect_id: str,
                          min_role: str = "viewer") -> DefectRecord:
    defect = (await db.execute(
        select(DefectRecord).where(DefectRecord.defect_id == defect_id)
    )).scalar_one_or_none()
    if defect is None:
        raise HTTPException(404, "缺陷不存在")
    await _require_project(db, user, int(defect.project_id), min_role)
    return defect


@router.get("/defects/{defect_id}")
async def get_defect(
    defect_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    defect = await _require_defect(db, current_user, defect_id)
    attempts = (await db.execute(
        select(DefectRepairAttempt)
        .where(DefectRepairAttempt.defect_id == defect.defect_id)
        .order_by(DefectRepairAttempt.attempt_no)
    )).scalars().all()
    return {**_defect_dict(defect), "attempts": [_attempt_dict(item) for item in attempts]}


@router.patch("/defects/{defect_id}")
async def update_defect(
    defect_id: str,
    body: DefectUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    defect = await _require_defect(db, current_user, defect_id, "operator")
    if body.severity is not None and body.severity not in DEFECT_SEVERITIES:
        raise HTTPException(422, f"非法严重程度：{body.severity}")
    if body.category is not None and body.category not in DEFECT_CATEGORIES:
        raise HTTPException(422, f"非法缺陷分类：{body.category}")
    if body.status is not None:
        if body.status not in DEFECT_STATUSES:
            raise HTTPException(422, f"非法缺陷状态：{body.status}")
        if body.status in ("fixed", "verified", "closed"):
            evidence = body.evidence if body.evidence is not None else (defect.evidence or {})
            digest = body.source_digest or defect.source_digest
            commit = body.fixed_commit or defect.fixed_commit
            regression = body.regression_results or defect.regression_results or {}
            if not (commit or digest):
                raise HTTPException(422, f"{body.status} 必须绑定 fixed_commit 或 source_digest")
            if not _evidence_refs(evidence):
                raise HTTPException(422, f"{body.status} 必须提供可追溯证据引用")
            if body.status == "fixed" and not regression and int(defect.repair_attempts or 0) < 1:
                raise HTTPException(422, "标记 fixed 前至少需要一轮修复尝试或回归结果")
            if body.status in ("verified", "closed"):
                if not regression or not bool(
                    regression.get("passed") or regression.get("result") == "passed"
                ):
                    raise HTTPException(422, "verified/closed 需要回归结果为 passed")
                defect.verified_at = datetime.utcnow()
        if body.status == "blocked" and not (
            (body.root_cause or defect.root_cause or "").strip()
            or (body.repair_plan or defect.repair_plan or "").strip()
            or (body.actual or defect.actual or "").strip()
        ):
            raise HTTPException(422, "blocked 必须说明根本原因或修复计划")
        defect.status = body.status
    for field in ("severity", "category", "title", "expected", "actual",
                  "reproduction_steps", "root_cause", "repair_plan",
                  "introduced_by", "fixed_commit", "source_digest"):
        value = getattr(body, field)
        if value is not None:
            setattr(defect, field, value)
    if body.evidence is not None:
        defect.evidence = dict(body.evidence)
    if body.suspected_files is not None:
        defect.suspected_files = list(body.suspected_files)
    if body.regression_results is not None:
        defect.regression_results = dict(body.regression_results)
    await db.commit()
    await db.refresh(defect)
    return _defect_dict(defect)


@router.post("/defects/{defect_id}/attempts")
async def add_defect_attempt(
    defect_id: str,
    body: DefectAttemptCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    defect = await _require_defect(db, current_user, defect_id, "operator")
    if body.result not in ("passed", "failed"):
        raise HTTPException(422, "修复尝试结果只能是 passed / failed")
    attempt_no = body.attempt_no or int(defect.repair_attempts or 0) + 1
    exists = (await db.execute(
        select(DefectRepairAttempt.id).where(
            DefectRepairAttempt.defect_id == defect.defect_id,
            DefectRepairAttempt.attempt_no == attempt_no,
        )
    )).scalar_one_or_none()
    if exists is not None:
        raise HTTPException(409, f"修复尝试 #{attempt_no} 已存在")
    attempt = DefectRepairAttempt(
        defect_id=defect.defect_id, attempt_no=attempt_no,
        diff_summary=body.diff_summary, changes=dict(body.changes or {}),
        verification=dict(body.verification or {}), result=body.result,
        failure_reason=body.failure_reason,
        source_digest=body.source_digest or defect.source_digest,
    )
    db.add(attempt)
    defect.repair_attempts = max(int(defect.repair_attempts or 0), attempt_no)
    if defect.status in ("open", "reopened"):
        defect.status = "in_progress"
    await db.commit()
    await db.refresh(attempt)
    return _attempt_dict(attempt)


@router.get("/defects/{defect_id}/attempts")
async def list_defect_attempts(
    defect_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    await _require_defect(db, current_user, defect_id)
    rows = (await db.execute(
        select(DefectRepairAttempt)
        .where(DefectRepairAttempt.defect_id == defect_id)
        .order_by(DefectRepairAttempt.attempt_no)
    )).scalars().all()
    return {"items": [_attempt_dict(item) for item in rows]}
