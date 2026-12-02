"""验收契约 / 缺陷记录 API：冻结、证据门槛、digest 失效与门禁语义。"""
import os
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models.acceptance import (
    AcceptanceContract, AcceptanceRequirement, DefectRecord, DefectRepairAttempt,
)
from app.models.user import User


@pytest.fixture(scope="module")
def client():
    from app.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def admin():
    engine = create_engine(os.environ["DATABASE_SYNC_URL"])
    with Session(engine) as s:
        user = User(username=f"acc_{uuid.uuid4().hex[:6]}",
                    email=f"{uuid.uuid4().hex[:6]}@test.dev",
                    hashed_password="x", is_active=True, is_superuser=True)
        s.add(user)
        s.commit()
        user_id = user.id
    yield user_id
    with Session(engine) as s:
        s.query(DefectRepairAttempt).delete()
        s.query(DefectRecord).delete()
        s.query(AcceptanceRequirement).delete()
        s.query(AcceptanceContract).delete()
        s.query(User).filter(User.id == user_id).delete()
        s.commit()
    engine.dispose()


def _auth(user_id: int) -> dict:
    from app.core.security import create_access_token

    return {"Authorization": f"Bearer {create_access_token(user_id)}"}


def _create(client, headers, *, digest="d" * 64, freeze=True):
    suffix = uuid.uuid4().hex[:6]
    payload = {
        "project_id": 9001,
        "task_key": f"T-{suffix}",
        "name": "验收契约测试",
        "requirement_text": "原始需求",
        "source_digest": digest,
        "test_version": "v1",
        "run_id": "run-001",
        "contract_metadata": {"gate_priorities": ["P0"]},
        "requirements": [
            {
                "requirement_id": "R1", "description": "新增记录",
                "priority": "P0", "acceptance_type": "browser",
                "expected": "新增后列表出现记录",
                "required_evidence": ["assertions"],
            },
            {
                "requirement_id": "R2", "description": "刷新后保留",
                "priority": "P1", "acceptance_type": "browser",
                "expected": "刷新后记录仍在",
            },
        ],
        "freeze": freeze,
    }
    response = client.post("/api/v2/acceptance/contracts", headers=headers, json=payload)
    return response


def test_freeze_required_before_result_write(client, admin):
    headers = _auth(admin)
    created = _create(client, headers, freeze=False)
    assert created.status_code == 200, created.text
    contract_id = created.json()["id"]
    assert created.json()["status"] == "draft"

    response = client.patch(
        f"/api/v2/acceptance/contracts/{contract_id}/requirements/R1",
        headers=headers,
        json={"status": "passed", "evidence": {"assertions": ["ok"]}},
    )
    assert response.status_code == 409

    freeze = client.post(
        f"/api/v2/acceptance/contracts/{contract_id}/freeze",
        headers=headers,
        json={"source_digest": "e" * 64, "test_version": "v1", "run_id": "run-002"},
    )
    assert freeze.status_code == 200, freeze.text
    assert freeze.json()["status"] == "frozen"


def test_passed_requires_matching_digest_run_and_evidence(client, admin):
    headers = _auth(admin)
    contract = _create(client, headers).json()
    contract_id = contract["id"]

    no_evidence = client.patch(
        f"/api/v2/acceptance/contracts/{contract_id}/requirements/R1",
        headers=headers,
        json={"status": "passed", "actual": "已新增", "run_id": "run-001"},
    )
    assert no_evidence.status_code == 422, no_evidence.text

    stale_digest = client.patch(
        f"/api/v2/acceptance/contracts/{contract_id}/requirements/R1",
        headers=headers,
        json={
            "status": "passed", "actual": "已新增", "run_id": "run-001",
            "source_digest": "f" * 64,
            "evidence": {"assertions": ["列表出现记录"], "file": "docs/evidence/a.json"},
        },
    )
    assert stale_digest.status_code == 409, stale_digest.text

    missing_type = client.patch(
        f"/api/v2/acceptance/contracts/{contract_id}/requirements/R1",
        headers=headers,
        json={
            "status": "passed", "actual": "已新增", "run_id": "run-001",
            "evidence": {"file": "docs/evidence/a.json"},
        },
    )
    assert missing_type.status_code == 422, missing_type.text

    passed = client.patch(
        f"/api/v2/acceptance/contracts/{contract_id}/requirements/R1",
        headers=headers,
        json={
            "status": "passed", "actual": "已新增", "run_id": "run-001",
            "evidence": {
                "assertions": ["列表出现记录"], "file": "docs/evidence/a.json",
            },
            "executed_at": "2026-12-02T09:00:00",
        },
    )
    assert passed.status_code == 200, passed.text
    assert passed.json()["status"] == "passed"
    assert passed.json()["source_digest"] == "d" * 64


def test_gate_and_digest_change_invalidates_results(client, admin):
    headers = _auth(admin)
    contract = _create(client, headers).json()
    contract_id = contract["id"]

    client.patch(
        f"/api/v2/acceptance/contracts/{contract_id}/requirements/R1",
        headers=headers,
        json={
            "status": "passed", "actual": "已新增", "run_id": "run-001",
            "evidence": {"assertions": ["列表出现记录"]},
        },
    )
    # P1 未通过：P0 门禁仍应通过
    gate = client.get(f"/api/v2/acceptance/contracts/{contract_id}/gate", headers=headers)
    assert gate.status_code == 200, gate.text
    assert gate.json()["status"] == "passed", gate.json()

    # 源码变化 → 已通过项失效
    freeze = client.post(
        f"/api/v2/acceptance/contracts/{contract_id}/freeze",
        headers=headers,
        json={"source_digest": "1" * 64, "test_version": "v2", "run_id": "run-003"},
    )
    assert freeze.status_code == 200, freeze.text
    statuses = {item["requirement_id"]: item["status"]
                for item in freeze.json()["requirements"]}
    assert statuses["R1"] == "pending"

    gate = client.get(f"/api/v2/acceptance/contracts/{contract_id}/gate", headers=headers)
    assert gate.json()["status"] == "failed"
    assert any("R1" in item for item in gate.json()["failures"])


def test_blocked_is_not_pass_and_requires_reason(client, admin):
    headers = _auth(admin)
    contract = _create(client, headers).json()
    contract_id = contract["id"]

    response = client.patch(
        f"/api/v2/acceptance/contracts/{contract_id}/requirements/R1",
        headers=headers,
        json={"status": "blocked"},
    )
    assert response.status_code == 422

    response = client.patch(
        f"/api/v2/acceptance/contracts/{contract_id}/requirements/R1",
        headers=headers,
        json={"status": "blocked", "actual": "Browser Service 不可用"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "blocked"

    gate = client.get(f"/api/v2/acceptance/contracts/{contract_id}/gate", headers=headers)
    assert gate.json()["status"] == "blocked"
    assert gate.json()["status"] != "passed"


def test_defect_repair_flow_and_gate(client, admin):
    headers = _auth(admin)
    contract = _create(client, headers).json()
    contract_id = contract["id"]
    client.patch(
        f"/api/v2/acceptance/contracts/{contract_id}/requirements/R1",
        headers=headers,
        json={
            "status": "passed", "actual": "已新增", "run_id": "run-001",
            "evidence": {"assertions": ["列表出现记录"]},
        },
    )
    defect = client.post("/api/v2/acceptance/defects", headers=headers, json={
        "project_id": 9001,
        "contract_id": contract_id,
        "requirement_id": "R1",
        "severity": "critical",
        "category": "backend",
        "title": "刷新后记录丢失",
        "expected": "刷新后记录仍在",
        "actual": "刷新后列表为空",
        "reproduction_steps": "新增记录 → 刷新",
        "evidence": {"console": "无报错", "file": "docs/evidence/a.json"},
        "suspected_files": ["app.js"],
    })
    assert defect.status_code == 200, defect.text
    defect_id = defect.json()["defect_id"]

    gate = client.get(f"/api/v2/acceptance/contracts/{contract_id}/gate", headers=headers)
    assert gate.json()["status"] == "failed"
    assert defect_id in gate.json()["severe_unexplained_defects"]

    fixed_without_attempt = client.patch(
        f"/api/v2/acceptance/defects/{defect_id}", headers=headers,
        json={"status": "fixed", "source_digest": "d" * 64},
    )
    assert fixed_without_attempt.status_code == 422

    attempt = client.post(
        f"/api/v2/acceptance/defects/{defect_id}/attempts", headers=headers, json={
            "diff_summary": "修复 localStorage 读取顺序",
            "changes": {"files": ["app.js"], "reason": "读取顺序错误"},
            "verification": {"targeted": "通过", "failed_before": "通过"},
            "result": "passed",
        },
    )
    assert attempt.status_code == 200, attempt.text
    assert attempt.json()["attempt_no"] == 1

    fixed = client.patch(
        f"/api/v2/acceptance/defects/{defect_id}", headers=headers,
        json={
            "status": "fixed", "source_digest": "d" * 64,
            "fixed_commit": "abc123",
            "regression_results": {"targeted": "passed"},
        },
    )
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()["status"] == "fixed"

    verified = client.patch(
        f"/api/v2/acceptance/defects/{defect_id}", headers=headers,
        json={"status": "verified",
              "regression_results": {"passed": True, "checks": ["刷新后记录仍在"]}},
    )
    assert verified.status_code == 200, verified.text
    assert verified.json()["status"] == "verified"

    gate = client.get(f"/api/v2/acceptance/contracts/{contract_id}/gate", headers=headers)
    assert gate.json()["status"] == "passed", gate.json()
    assert gate.json()["severe_unexplained_defects"] == []
