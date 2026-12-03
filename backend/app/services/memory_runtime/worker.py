"""长期记忆 Durable Job Worker：独立轮询，不阻塞 Run / 请求进程（任务书 §5.3.3）。

- Job 由 Run 终态收尾入队（幂等键）；
- CAS 领取 + Lease 过期回收，多 Worker 安全；
- 失败按 attempts 重试，超限标记 failed（不静默成功）；
- Embedding/Qdrant 故障只降级为关键词检索，不阻断提取主流程。
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.long_term_memory import LongTermMemoryJob

from . import repository
from .extractor import extract_run_memories

logger = logging.getLogger("ai_plat.memory_runtime")


class LongTermMemoryWorker:
    def __init__(self) -> None:
        self._task: Optional[asyncio.Task] = None
        self._stopping = False
        self.interval = max(0.5, float(
            getattr(settings, "LONG_TERM_MEMORY_INTERVAL", 5.0) or 5.0
        ))
        self.batch = max(1, int(
            getattr(settings, "LONG_TERM_MEMORY_BATCH", 5) or 5
        ))
        self.lease_seconds = max(10, int(
            getattr(settings, "LONG_TERM_MEMORY_LEASE_SECONDS", 120) or 120
        ))
        self.max_attempts = max(1, int(
            getattr(settings, "LONG_TERM_MEMORY_MAX_ATTEMPTS", 3) or 3
        ))

    async def start(self) -> None:
        if self._task is not None:
            return
        if not bool(getattr(settings, "LONG_TERM_MEMORY_ENABLED", True)):
            logger.info("长期记忆 Worker 未启用（LONG_TERM_MEMORY_ENABLED=false）")
            return
        if not bool(getattr(settings, "LONG_TERM_MEMORY_WORKER_ENABLED", True)):
            logger.info("长期记忆 Worker 未启用（LONG_TERM_MEMORY_WORKER_ENABLED=false）")
            return
        self._stopping = False
        self._task = asyncio.create_task(self._loop(), name="long-term-memory-worker")
        logger.info(
            "长期记忆 Worker 启动（interval=%.1fs batch=%d）", self.interval, self.batch,
        )

    async def stop(self) -> None:
        self._stopping = True
        if self._task is None:
            return
        self._task.cancel()
        try:
            await asyncio.wait_for(self._task, timeout=5)
        except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
            pass
        self._task = None

    async def _loop(self) -> None:
        while not self._stopping:
            try:
                await self.pump()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 Worker 轮询失败不影响主链路
                logger.exception("长期记忆 Worker 轮询失败")
            await asyncio.sleep(self.interval)

    async def pump(self, limit: Optional[int] = None) -> int:
        processed = 0
        rounds = limit if limit is not None else self.batch
        for _ in range(max(1, rounds)):
            async with AsyncSessionLocal() as db:
                job = await repository.claim_next_job(
                    db, lease_seconds=self.lease_seconds,
                )
                await db.commit()
            if job is None:
                break
            processed += 1
            await self._run_job(job)
        return processed

    async def _run_job(self, job: LongTermMemoryJob) -> None:
        started = time.monotonic()
        try:
            async with AsyncSessionLocal() as db:
                result = await self._process(db, job)
                await repository.finish_job(db, int(job.id), result=result)
                await db.commit()
            self._record_metrics(job, "done", time.monotonic() - started)
            logger.info(
                "长期记忆任务完成 type=%s run=%s extracted=%s",
                job.job_type, job.run_id, (result or {}).get("extracted"),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "长期记忆任务失败 id=%s type=%s: %s", job.id, job.job_type, exc,
            )
            self._record_metrics(job, "failed", time.monotonic() - started)
            self._observe_event("memory.extraction_failed")
            async with AsyncSessionLocal() as db:
                fresh = await db.get(LongTermMemoryJob, int(job.id))
                if fresh is not None:
                    status = await repository.retry_or_fail_job(
                        db, fresh, error=str(exc), max_attempts=self.max_attempts,
                    )
                    await db.commit()
                    logger.info("长期记忆任务 id=%s 重试状态=%s", job.id, status)

    @staticmethod
    async def _process(db, job: LongTermMemoryJob) -> dict:
        if job.job_type == "extract_run":
            return await extract_run_memories(db, job)
        if job.job_type in {"expire_source", "expire_owner"}:
            owner = job.user_id if job.job_type == "expire_owner" else None
            rows = await repository.list_by_source(
                db, conversation_id=job.session_id, run_id=job.run_id,
                project_id=job.project_id, owner_user_id=owner,
            )
            count = await repository.expire_by_source(
                db,
                conversation_id=job.session_id,
                run_id=job.run_id,
                project_id=job.project_id,
                owner_user_id=owner,
            )
            # 派生索引同步清理：已删除/过期记忆不得继续被检索到
            from .retrieval import remove_memory_vector

            for row in rows:
                await remove_memory_vector(int(row.id))
                row.embedding_status = "stale"
            return {"expired": count, "vectors_removed": len(rows)}
        return {"skipped": f"unknown_job_type:{job.job_type}"}

    @staticmethod
    def _record_metrics(job: LongTermMemoryJob, status: str, elapsed: float) -> None:
        try:
            from app.observability import metrics

            metrics.observe_memory_job(job.job_type, status, elapsed)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _observe_event(event: str) -> None:
        try:
            from app.observability import metrics

            metrics.inc_memory_event(event)
        except Exception:  # noqa: BLE001
            pass


_WORKER: Optional[LongTermMemoryWorker] = None


def get_long_term_memory_worker() -> LongTermMemoryWorker:
    global _WORKER
    if _WORKER is None:
        _WORKER = LongTermMemoryWorker()
    return _WORKER
