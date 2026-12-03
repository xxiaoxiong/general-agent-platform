"""Working Context 快照：CAS 版本、恢复核验（任务书 §5.2.3）。"""
from __future__ import annotations

import hashlib

import pytest
import pytest_asyncio
from sqlalchemy import delete

from app.core.config import settings
from app.core.database import AsyncSessionLocal, init_db
from app.models.agent import Agent, AgentRun, AgentToolExecution
from app.models.context_snapshot import AgentRunContextSnapshot
from app.models.user import User
from app.services.agent_runtime.context import RunScope, RuntimeContext
from app.services.agent_runtime.context_manager.snapshot import (
    build_snapshot,
    persist_snapshot,
    verify_snapshot,
)
from app.services.agent_runtime.repositories.run_repository import RunRepository


@pytest_asyncio.fixture(autouse=True)
async def _db():
    await init_db()
    async with AsyncSessionLocal() as db:
        for model in (
            AgentRunContextSnapshot, AgentToolExecution, AgentRun,
        ):
            await db.execute(delete(model))
        await db.execute(delete(Agent))
        await db.execute(delete(User))
        db.add(Agent(id=1, name="context-agent"))
        db.add(User(id=1, username="owner", email="owner@test.local", hashed_password="x"))
        await db.commit()
    yield


async def _create_run(worker_id: str = "w-ctx") -> str:
    async with AsyncSessionLocal() as db:
        repo = RunRepository(db)
        run, _ = await repo.create_run(
            run_id="run-context-resume", agent_id=1, session_id=None,
            user_id=1, thread_id="thread-context-resume",
            input_payload={"messages": [{"role": "user", "content": "交付可运行服务"}]},
        )
        assert await repo.claim(run.id, worker_id, 300) is not None
        await db.commit()
    return "run-context-resume"


def _ctx(run_id: str) -> RuntimeContext:
    return RuntimeContext(
        scope=RunScope(user_id=1), run_id=run_id,
        thread_id="thread-context-resume", agent_id=1,
        goal_contract={"objective": "交付可运行服务", "constraints": ["使用 Python"]},
    )


@pytest.mark.asyncio
async def test_snapshot_persist_dedup_and_stale_detection():
    run_id = await _create_run()
    ctx = _ctx(run_id)
    async with AsyncSessionLocal() as db:
        run = await RunRepository(db).get_run(run_id)
        snapshot = await build_snapshot(run, ctx=ctx, db=db)
        assert snapshot and snapshot["goal"] == "交付可运行服务"
        saved = await persist_snapshot(
            db, run_id, snapshot, reason="milestone",
            worker_id="w-ctx", lease_version=run.lease_version,
        )
        await db.commit()
        assert saved is not None and saved["version"] == 1

        # 相同 digest：不新增版本
        again = await persist_snapshot(
            db, run_id, dict(snapshot), reason="final",
            worker_id="w-ctx", lease_version=run.lease_version,
        )
        await db.commit()
        assert again is not None and again["version"] == 1

        check = await verify_snapshot(db, run, saved)
        assert check["valid"]

        db.add(AgentToolExecution(
            run_id=run_id, tool_call_id="call-1", tool_name="write_file",
            status="succeeded", args_snapshot={"file_path": "/workspace/a.py"},
        ))
        await db.commit()
        await db.refresh(run)
        check = await verify_snapshot(db, run, saved)
        assert not check["valid"]
        assert "tool_ledger" in check["stale_sources"]


@pytest.mark.asyncio
async def test_snapshot_cas_recovers_from_version_conflict():
    run_id = await _create_run("w-cas")
    ctx = _ctx(run_id)
    async with AsyncSessionLocal() as db:
        run = await RunRepository(db).get_run(run_id)
        snapshot = await build_snapshot(run, ctx=ctx, db=db)
        first = await persist_snapshot(
            db, run_id, snapshot, reason="milestone",
            worker_id="w-cas", lease_version=run.lease_version,
        )
        await db.commit()
        assert first["version"] == 1

        # 另一个写入者抢先占了 version=2（模拟并发）
        db.add(AgentRunContextSnapshot(
            run_id=run_id, version=2, digest="other", reason="concurrent",
            snapshot={"goal": "other"}, source_watermarks={},
        ))
        await db.commit()

        # 重新构建（内容变化）→ version=2 冲突，应自动递增到 3
        ctx.goal_contract["objective"] = "交付可运行服务（修订）"
        await db.refresh(run)
        second_snapshot = await build_snapshot(run, ctx=ctx, db=db)
        second = await persist_snapshot(
            db, run_id, second_snapshot, reason="milestone",
            worker_id="w-cas", lease_version=run.lease_version,
        )
        await db.commit()
        assert second is not None and second["version"] == 3

        versions = (await db.execute(
            AgentRunContextSnapshot.__table__.select()
            .where(AgentRunContextSnapshot.run_id == run_id)
        )).all()
        assert sorted(row.version for row in versions) == [1, 2, 3]


@pytest.mark.asyncio
async def test_snapshot_resume_without_in_memory_summary_continues_version():
    """恢复后新 Worker 的 RunHandle 无 summary 时，版本仍以 DB 历史为权威。"""
    run_id = await _create_run("w-resume")
    ctx = _ctx(run_id)
    async with AsyncSessionLocal() as db:
        run = await RunRepository(db).get_run(run_id)
        for version in range(1, 5):
            db.add(AgentRunContextSnapshot(
                run_id=run_id, version=version, digest=f"digest-{version}",
                reason="periodic",
                snapshot={"goal": "交付可运行服务", "version": version},
                source_watermarks={},
            ))
        await db.commit()

        from app.services.agent_runtime.lifecycle import RunHandle

        handle = RunHandle(
            run_id=run_id, agent_id=1, session_id=None, user_id=1,
            thread_id="thread-context-resume",
        )
        assert handle.summary == {}
        snapshot = await build_snapshot(handle, ctx=ctx, db=db)
        assert snapshot is not None and snapshot["version"] == 5

        saved = await persist_snapshot(
            db, run_id, snapshot, reason="milestone",
            worker_id="w-resume", lease_version=run.lease_version,
        )
        await db.commit()
        assert saved is not None and saved["version"] == 5


@pytest.mark.asyncio
async def test_snapshot_verifies_artifacts_by_sha256(tmp_path, monkeypatch):
    """恢复前必须复核冻结产物的存在性与 SHA256（任务书 §5.2.3）。"""
    monkeypatch.setattr(settings, "AGENT_FILES_ROOT", str(tmp_path))
    run_id = await _create_run("w-artifact")
    workspace = tmp_path / "1" / "1" / "ephemeral"
    workspace.mkdir(parents=True)
    artifact = workspace / "report.txt"
    artifact.write_text("v1", encoding="utf-8")
    digest = hashlib.sha256(b"v1").hexdigest()

    async with AsyncSessionLocal() as db:
        run = await RunRepository(db).get_run(run_id)
        snapshot = await build_snapshot(
            run, ctx=_ctx(run_id), db=db,
            verification={
                "status": "passed",
                "artifacts": [{
                    "path": "/workspace/report.txt", "sha256": digest,
                    "name": "report.txt",
                }],
            },
        )
        saved = await persist_snapshot(
            db, run_id, snapshot, reason="final",
            worker_id="w-artifact", lease_version=run.lease_version,
        )
        await db.commit()
        assert saved is not None

        check = await verify_snapshot(db, run, saved)
        assert check["valid"], check
        assert check["artifacts_checked"] == 1

        # 内容变化：不能把旧快照当作仍然有效
        artifact.write_text("v2", encoding="utf-8")
        check = await verify_snapshot(db, run, saved)
        assert not check["valid"]
        assert any(
            item.startswith("artifact_changed:") for item in check["stale_sources"]
        )

        # 文件丢失：同样视为过期，需从权威记录重建
        artifact.unlink()
        check = await verify_snapshot(db, run, saved)
        assert not check["valid"]
        assert any(
            item.startswith("artifact_missing:") for item in check["stale_sources"]
        )
