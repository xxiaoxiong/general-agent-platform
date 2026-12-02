"""运行验收失败自动转 DefectRecord（任务书 §3.4）。"""
import asyncio
import os
import uuid

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models.acceptance import AcceptanceContract, DefectRecord
from app.services.acceptance.defect_autogen import (
    build_defect_candidates, record_run_failures,
)


def _verification(status="failed"):
    return {
        "version": 2,
        "status": status,
        "source_digest": "a" * 64,
        "verifier_version": "v2",
        "stop_reason": "verification_failed",
        "missing_items": ["移动端横向溢出"],
        "artifacts": [{"path": "web/index.html", "size": 1024, "sha256": "b" * 64}],
        "checks": [
            {"id": "browser_verified", "passed": False, "severity": "blocking",
             "detail": "移动视口下页面横向溢出", "evidence": {"viewport": "390x844"}},
            {"id": "answer_present", "passed": True, "severity": "blocking", "detail": ""},
            {"id": "style_hint", "passed": False, "severity": "warning", "detail": "建议补充空状态"},
        ],
    }


def test_builder_only_blocks_failed_and_keeps_evidence():
    candidates = build_defect_candidates(
        run_id="run_abc123def456", project_id=9001, session_id=77,
        verification=_verification(), error="验收未通过",
    )
    assert len(candidates) == 1
    item = candidates[0]
    assert item["defect_id"] == "AUTO-run_abc123de-00"
    assert item["category"] == "browser_compat"
    assert item["severity"] == "major"
    assert item["status"] == "open"
    assert item["source_digest"] == "a" * 64
    assert item["evidence"]["run_id"] == "run_abc123def456"
    assert item["evidence"]["check"]["evidence"]["viewport"] == "390x844"
    assert item["evidence"]["artifacts"][0]["path"] == "web/index.html"
    assert item["evidence"]["missing_items"] == ["移动端横向溢出"]
    # 根因/疑似文件留空，必须由后续复现与源码定位填写
    assert item["root_cause"] == "" and item["suspected_files"] == []


def test_builder_skips_partial_and_non_blocking_only():
    assert build_defect_candidates(
        run_id="run_x", project_id=1, verification=_verification(status="partial"),
    ) == []
    advisory_only = {
        "status": "failed",
        "checks": [{"id": "hint", "passed": False, "severity": "warning", "detail": "提示"}],
    }
    assert build_defect_candidates(
        run_id="run_x", project_id=1, verification=advisory_only,
    ) == []


def test_record_run_failures_is_idempotent():
    project_id = 9100 + uuid.uuid4().int % 500

    async def _init():
        from app.core.database import init_db

        await init_db()

    asyncio.run(_init())
    engine = create_engine(os.environ["DATABASE_SYNC_URL"])
    with Session(engine) as s:
        s.add(AcceptanceContract(
            project_id=project_id, task_key="AUTO-T", name="自动缺陷测试",
            status="frozen", source_digest="c" * 64, test_version="v1",
        ))
        s.commit()

    async def scenario():
        first = await record_run_failures(
            run_id="run_auto_test_0001", project_id=project_id, session_id=5,
            verification=_verification(),
        )
        second = await record_run_failures(
            run_id="run_auto_test_0001", project_id=project_id, session_id=5,
            verification=_verification(),
        )
        return first, second

    try:
        first, second = asyncio.run(scenario())
        assert (first, second) == (1, 0)
        with Session(engine) as s:
            row = s.query(DefectRecord).filter(
                DefectRecord.defect_id == "AUTO-run_auto_tes-00").one()
            assert row.project_id == project_id
            assert row.status == "open"
            assert row.source_digest == "a" * 64
            assert row.contract_id is not None
            assert row.evidence["run_id"] == "run_auto_test_0001"
    finally:
        with Session(engine) as s:
            s.query(DefectRecord).filter(DefectRecord.project_id == project_id).delete()
            s.query(AcceptanceContract).filter(
                AcceptanceContract.project_id == project_id).delete()
            s.commit()
        engine.dispose()
