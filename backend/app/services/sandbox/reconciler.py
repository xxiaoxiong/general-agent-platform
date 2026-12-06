"""Sandbox Reconciler（后台循环）。

周期任务：
- Runner 心跳超时 -> offline；
- Job 租约过期 -> 重新入队 / 终态失败；
- 空闲 Sandbox -> 入队 stop（只释放计算资源，保留 Volume）；
- Ready Sandbox 的 Service Observed State 同步；
- Desired / Observed 不一致告警与指标；
- 运行指标（Runner 在线、队列、预留资源）。
"""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import func, select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.sandbox import (
    SandboxInstance, SandboxJob, SandboxRunnerNode, SandboxRuntimeTemplate, Workspace,
)
from app.observability import metrics
from app.services.sandbox import jobs, runtime, scheduler
from app.services.sandbox.common import emit_event, utcnow
from app.services.sandbox.service_manager import sync_service_states

logger = logging.getLogger("ai_plat.sandbox.reconciler")


class SandboxReconciler:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._loop(), name="sandbox-reconciler")
        logger.info(
            "Sandbox Reconciler 启动（interval=%.1fs）",
            float(settings.SANDBOX_RECONCILE_INTERVAL),
        )

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("Sandbox Reconciler 本轮失败（下轮继续）: %s", exc)
            try:
                await asyncio.wait_for(
                    self._stop.wait(),
                    timeout=max(5.0, float(settings.SANDBOX_RECONCILE_INTERVAL)),
                )
            except asyncio.TimeoutError:
                continue

    async def run_once(self) -> dict:
        summary = {
            "offline": 0, "recovered": 0, "idle": 0, "services": 0,
            "mismatch": 0, "reconcile_queued": 0, "auto_recover": 0,
            "computer_probes": 0, "control_expired": 0,
        }
        async with AsyncSessionLocal() as db:
            now = utcnow()
            summary["offline"] = await runtime.mark_stale_runners_offline(db)
            summary["recovered"] = await jobs.recover_expired_jobs(db)
            if summary["recovered"]:
                metrics.inc_sandbox_job_retry()
            summary["idle"] = await runtime.idle_reclaim(db)

            # Service Observed State 同步（每轮限量，避免阻塞 API 事件循环）
            ready_rows = (await db.execute(
                select(SandboxInstance, Workspace)
                .join(Workspace, Workspace.id == SandboxInstance.workspace_id)
                .where(
                    SandboxInstance.observed_state == "ready",
                    Workspace.deleted_at.is_(None),
                )
                .order_by(SandboxInstance.last_observed_at.asc())
                .limit(5)
            )).all()
            for sandbox, workspace in ready_rows:
                changed = await sync_service_states(db, workspace, sandbox)
                summary["services"] += changed

            # 长时间无 Runner 上报的 Ready Sandbox：入队 reconcile 探查真实容器
            stale_threshold = now - timedelta(
                seconds=max(90.0, float(settings.SANDBOX_RECONCILE_INTERVAL) * 3))
            stale_rows = (await db.execute(
                select(SandboxInstance).where(
                    SandboxInstance.observed_state == "ready",
                    SandboxInstance.desired_state == "running",
                    (SandboxInstance.last_observed_at.is_(None))
                    | (SandboxInstance.last_observed_at < stale_threshold),
                ).limit(10)
            )).scalars().all()
            for sandbox in stale_rows:
                if await jobs.has_active_job(db, sandbox.id):
                    continue
                job, created = await jobs.enqueue_job(
                    db, job_type="reconcile", workspace_id=sandbox.workspace_id,
                    sandbox_id=sandbox.id, runner_id=sandbox.runner_id,
                    payload={
                        "workspace_id": sandbox.workspace_id,
                        "sandbox_id": sandbox.id,
                        "generation": sandbox.generation,
                    },
                    idempotency_key=(
                        f"reconcile:{sandbox.id}:{sandbox.generation}:"
                        f"{int(now.timestamp() // 600)}"
                    ),
                    priority=110,
                )
                if created:
                    summary["reconcile_queued"] += 1
                    await emit_event(
                        db, "sandbox.reconcile_queued",
                        workspace_id=sandbox.workspace_id, sandbox_id=sandbox.id,
                        generation=sandbox.generation, job_id=job.id,
                        payload={"reason": "stale_observed_state",
                                 "last_observed_at": sandbox.last_observed_at},
                    )

            # Desired / Observed 不一致：告警 + 指标；容器缺失自动恢复（10 分钟冷却）
            mismatched = (await db.execute(
                select(SandboxInstance).where(
                    SandboxInstance.desired_state == "running",
                    SandboxInstance.observed_state.in_(("failed", "stopped")),
                )
            )).scalars().all()
            for sandbox in mismatched:
                last = sandbox.last_observed_at or sandbox.created_at
                if last is not None and now - last < timedelta(seconds=60):
                    continue
                summary["mismatch"] += 1
                metrics.inc_sandbox_reconcile_mismatch()
                await emit_event(
                    db, "sandbox.reconcile_mismatch",
                    workspace_id=sandbox.workspace_id, sandbox_id=sandbox.id,
                    generation=sandbox.generation,
                    payload={"desired_state": sandbox.desired_state,
                             "observed_state": sandbox.observed_state,
                             "failure_code": sandbox.failure_code},
                )
                if sandbox.failure_code != "container_missing":
                    continue
                workspace = await db.get(Workspace, sandbox.workspace_id)
                if workspace is None or workspace.deleted_at is not None:
                    continue
                if await jobs.has_active_job(db, sandbox.id):
                    continue
                last_start = await jobs.last_job_created_at(
                    db, sandbox.id, ("start",))
                if last_start is not None and (now - last_start).total_seconds() < 600:
                    continue
                try:
                    await runtime.request_lifecycle(
                        db, workspace, sandbox, "start",
                        workspace.owner_user_id,
                    )
                except Exception as exc:  # noqa: BLE001 资源不足等：记录，下轮再试
                    await emit_event(
                        db, "sandbox.auto_recover_failed",
                        workspace_id=sandbox.workspace_id, sandbox_id=sandbox.id,
                        generation=sandbox.generation,
                        payload={"error": str(exc)[:500]},
                    )
                else:
                    summary["auto_recover"] += 1
                    await emit_event(
                        db, "sandbox.auto_recover_queued",
                        workspace_id=workspace.id, sandbox_id=sandbox.id,
                        generation=sandbox.generation,
                        payload={"reason": "container_missing"},
                    )

            # Computer 控制租约过期：释放控制权、同步 BrowserSession 并写审计事件
            from app.services.computer_gateway import control_lease

            summary["control_expired"] = await control_lease.expire_stale(db)
            await self._refresh_metrics(db)
            if settings.COMPUTER_RUNTIME_ENABLED:
                summary["computer_probes"] = await self._probe_computer_capabilities(db, now)
            await db.commit()
        return summary

    async def _probe_computer_capabilities(self, db, now) -> int:
        """Computer 能力 / Daemon / Browser / Desktop 健康对账（任务书 §10）。"""
        from app.services.computer_runtime import capabilities

        interval = max(30, int(settings.COMPUTER_CAPABILITY_PROBE_INTERVAL))
        threshold = now - timedelta(seconds=interval)
        rows = (await db.execute(
            select(SandboxInstance)
            .where(
                SandboxInstance.observed_state == "ready",
                SandboxInstance.desired_state == "running",
                SandboxInstance.runtime_template_id.isnot(None),
                (SandboxInstance.last_capability_probe_at.is_(None))
                | (SandboxInstance.last_capability_probe_at < threshold),
            )
            .order_by(SandboxInstance.last_capability_probe_at.asc())
            .limit(3)
        )).scalars().all()
        probed = 0
        for sandbox in rows:
            template = await db.get(
                SandboxRuntimeTemplate, int(sandbox.runtime_template_id))
            if template is None or not (
                template.browser_enabled or template.desktop_enabled
            ):
                continue
            declared = dict((template.capabilities_json or {}).get("declared") or {})
            snapshot = await capabilities.probe(sandbox, declared)
            previous = sandbox.runtime_health_status
            await runtime.record_capabilities(
                db, sandbox, snapshot, health_status=str(snapshot.get("health")),
            )
            probed += 1
            if previous != sandbox.runtime_health_status:
                await emit_event(
                    db, "computer.health_changed",
                    workspace_id=sandbox.workspace_id, sandbox_id=sandbox.id,
                    generation=sandbox.generation,
                    payload={
                        "previous": previous,
                        "current": sandbox.runtime_health_status,
                        "capabilities": snapshot.get("healthy"),
                    },
                )
        return probed

    async def _refresh_metrics(self, db) -> None:
        runners = (await db.execute(select(SandboxRunnerNode))).scalars().all()
        now = utcnow()
        online = 0
        cpu_reserved = 0
        memory_reserved = 0
        for runner in runners:
            if runner.status == "online":
                online += 1
            age = (now - runner.last_heartbeat_at).total_seconds() if runner.last_heartbeat_at else 0
            metrics.set_runner_heartbeat_age(runner.node_name, age)
            cpu_reserved += int(runner.cpu_reserved_millis or 0)
            memory_reserved += int(runner.memory_reserved_bytes or 0)
        active_count = (await db.execute(
            select(func.count(SandboxInstance.id)).where(
                SandboxInstance.observed_state.in_(scheduler.ACTIVE_OBSERVED_STATES),
                SandboxInstance.desired_state != "deleted",
            )
        )).scalar() or 0
        queue_depth = (await db.execute(
            select(func.count(SandboxJob.id)).where(SandboxJob.status == "queued")
        )).scalar() or 0
        metrics.set_sandbox_capacity(
            online, int(active_count), int(queue_depth), cpu_reserved, memory_reserved,
        )


_reconciler = SandboxReconciler()


def get_reconciler() -> SandboxReconciler:
    return _reconciler
