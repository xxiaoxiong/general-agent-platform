"""Prometheus 运行指标（P1-05）。

指标清单对齐任务书 §5.6；所有记录调用均防御式（指标故障不影响执行）。
`/metrics` 端点由 main.py 挂载供 Prometheus 抓取。
"""
from __future__ import annotations

import logging
import time
from typing import Optional

logger = logging.getLogger("ai_plat.observability.metrics")

try:
    from prometheus_client import (
        CONTENT_TYPE_LATEST,
        CollectorRegistry,
        Counter,
        Gauge,
        Histogram,
        generate_latest,
    )
    _AVAILABLE = True
except Exception:  # noqa: BLE001
    _AVAILABLE = False

# 独立注册表：避免与 prometheus_client 默认全局注册表互相干扰（测试可单独抓取）
REGISTRY = CollectorRegistry() if _AVAILABLE else None

if _AVAILABLE:
    # ── Run 生命周期 ─────────────────────────────────────────────────────
    AGENT_RUNS_TOTAL = Counter(
        "agent_runs_total", "Agent 运行总数（按终态）",
        ["status", "agent_type"], registry=REGISTRY,
    )
    AGENT_RUN_DURATION = Histogram(
        "agent_run_duration_seconds", "Agent 运行总耗时",
        ["status"], registry=REGISTRY,
        buckets=(0.5, 1, 2, 5, 10, 30, 60, 120, 300, 600, 1800),
    )
    AGENT_QUEUE_WAIT = Histogram(
        "agent_queue_wait_seconds", "Run 从创建到被 Worker 领取的排队等待",
        registry=REGISTRY,
        buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60),
    )
    AGENT_ACTIVE_RUNS = Gauge(
        "agent_active_runs", "当前执行中的 Run 数", registry=REGISTRY,
    )
    AGENT_RUN_RETRIES = Counter(
        "agent_run_retries_total", "Run 重试次数", ["reason"], registry=REGISTRY,
    )
    AGENT_RECOVERY = Counter(
        "agent_recovery_total", "恢复决策次数", ["decision"], registry=REGISTRY,
    )
    AGENT_LEASE_LOST = Counter(
        "agent_lease_lost_total", "执行权丢失（fencing）次数", registry=REGISTRY,
    )

    # ── 工具 ────────────────────────────────────────────────────────────
    AGENT_TOOL_CALLS = Counter(
        "agent_tool_calls_total", "工具调用次数", ["tool", "status"], registry=REGISTRY,
    )
    AGENT_TOOL_DURATION = Histogram(
        "agent_tool_duration_seconds", "工具调用耗时", ["tool"], registry=REGISTRY,
        buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60),
    )

    # ── 模型 ────────────────────────────────────────────────────────────
    AGENT_MODEL_CALLS = Counter(
        "agent_model_calls_total", "模型调用次数", ["provider", "model", "status"], registry=REGISTRY,
    )
    AGENT_MODEL_LATENCY = Histogram(
        "agent_model_latency_seconds", "模型调用延迟", ["provider", "model"], registry=REGISTRY,
        buckets=(0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60, 120),
    )
    AGENT_TOKENS = Counter(
        "agent_tokens_total", "Token 用量", ["provider", "model", "direction"], registry=REGISTRY,
    )

    # ── 事件流 / 存储 ───────────────────────────────────────────────────
    AGENT_SSE_RECONNECT = Counter(
        "agent_sse_reconnect_total", "SSE 断线重连（after_seq / Last-Event-ID）次数",
        registry=REGISTRY,
    )
    AGENT_EVENT_LAG = Histogram(
        "agent_event_lag_seconds", "事件产生到持久化的滞后", registry=REGISTRY,
        buckets=(0.005, 0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5),
    )
    AGENT_CHECKPOINT_WRITE = Histogram(
        "agent_checkpoint_write_seconds", "Checkpoint 写入耗时", registry=REGISTRY,
        buckets=(0.005, 0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5),
    )
    DOCUMENT_STAGE_DURATION = Histogram(
        "document_stage_duration_seconds", "文档任务节点耗时",
        ["task_type", "stage", "outcome"], registry=REGISTRY,
        buckets=(0.05, 0.1, 0.5, 1, 2, 5, 15, 30, 90, 300),
    )
    DOCUMENT_VALIDATION = Counter(
        "document_validation_total", "文档质量检查结果",
        ["task_type", "outcome"], registry=REGISTRY,
    )

    # ── Workspace Sandbox Runtime（任务书 §14）──────────────────────────
    SANDBOX_RUNNER_ONLINE = Gauge(
        "sandbox_runner_online", "在线 Sandbox Runner 数", registry=REGISTRY,
    )
    SANDBOX_RUNNER_HEARTBEAT_AGE = Gauge(
        "sandbox_runner_heartbeat_age_seconds", "Runner 最近心跳距今秒数",
        ["node"], registry=REGISTRY,
    )
    SANDBOX_ACTIVE_COUNT = Gauge(
        "sandbox_active_count", "活动 Sandbox 数", registry=REGISTRY,
    )
    SANDBOX_QUEUE_DEPTH = Gauge(
        "sandbox_queue_depth", "Sandbox Job 队列深度", registry=REGISTRY,
    )
    SANDBOX_QUEUE_WAIT = Histogram(
        "sandbox_queue_wait_seconds", "Job 从入队到被领取的等待",
        registry=REGISTRY, buckets=(0.1, 0.5, 1, 2, 5, 10, 30, 60, 120),
    )
    SANDBOX_PROVISION_DURATION = Histogram(
        "sandbox_provision_duration_seconds", "Sandbox 创建到 Ready 耗时",
        registry=REGISTRY, buckets=(1, 2, 5, 10, 20, 30, 60, 120),
    )
    SANDBOX_START_DURATION = Histogram(
        "sandbox_start_duration_seconds", "Sandbox 启动耗时",
        registry=REGISTRY, buckets=(0.5, 1, 2, 5, 10, 20, 30, 60),
    )
    SANDBOX_CPU_RESERVED = Gauge(
        "sandbox_cpu_reserved", "Sandbox CPU 预留（核）", registry=REGISTRY,
    )
    SANDBOX_CPU_USAGE = Gauge(
        "sandbox_cpu_usage", "Sandbox CPU 实际使用（核）", registry=REGISTRY,
    )
    SANDBOX_MEMORY_RESERVED = Gauge(
        "sandbox_memory_reserved_bytes", "Sandbox 内存预留字节", registry=REGISTRY,
    )
    SANDBOX_MEMORY_USAGE = Gauge(
        "sandbox_memory_usage_bytes", "Sandbox 内存实际使用字节", registry=REGISTRY,
    )
    SANDBOX_VOLUME_USAGE = Gauge(
        "sandbox_volume_usage_bytes", "Workspace Volume 使用字节", registry=REGISTRY,
    )
    SANDBOX_JOB_RETRY = Counter(
        "sandbox_job_retry_total", "Sandbox Job 重试次数", registry=REGISTRY,
    )
    SANDBOX_RECONCILE_MISMATCH = Counter(
        "sandbox_reconcile_mismatch_total", "Desired/Observed 不一致次数",
        registry=REGISTRY,
    )
    SANDBOX_OOM = Counter(
        "sandbox_oom_total", "Sandbox OOM 次数", registry=REGISTRY,
    )
    SERVICE_RESTART = Counter(
        "workspace_service_restart_total", "Service 重启次数",
        ["result"], registry=REGISTRY,
    )
    SERVICE_HEALTH = Gauge(
        "workspace_service_health", "Service 健康状态（1=healthy）",
        ["workspace", "service"], registry=REGISTRY,
    )
    PREVIEW_REQUESTS = Counter(
        "preview_request_total", "Preview 请求数", ["result"], registry=REGISTRY,
    )
    # ── Knowledge Ingestion & RAG（任务书 §14）──────────────────────────
    KNOWLEDGE_JOBS_TOTAL = Counter(
        "knowledge_ingestion_jobs_total", "知识构建 Job 数",
        ["status", "stage"], registry=REGISTRY,
    )
    KNOWLEDGE_JOBS_PENDING = Gauge(
        "knowledge_ingestion_jobs_pending", "待处理 / 运行中的知识构建 Job 数",
        registry=REGISTRY,
    )
    KNOWLEDGE_JOB_DURATION = Histogram(
        "knowledge_ingestion_job_duration_seconds", "知识构建 Job 总耗时",
        buckets=(1, 5, 15, 30, 60, 120, 300, 600, 1800), registry=REGISTRY,
    )
    KNOWLEDGE_PARSE_DURATION = Histogram(
        "knowledge_parse_duration_seconds", "文档解析耗时",
        buckets=(0.1, 0.5, 1, 3, 10, 30, 60, 180, 600), registry=REGISTRY,
    )
    KNOWLEDGE_OCR_DURATION = Histogram(
        "knowledge_ocr_duration_seconds", "OCR 耗时",
        buckets=(0.5, 1, 3, 10, 30, 60, 180), registry=REGISTRY,
    )
    KNOWLEDGE_EMBEDDING_DURATION = Histogram(
        "knowledge_embedding_duration_seconds", "Embedding 耗时",
        buckets=(0.1, 0.5, 1, 3, 10, 30, 60, 180), registry=REGISTRY,
    )
    KNOWLEDGE_INDEX_WRITE_DURATION = Histogram(
        "knowledge_index_write_duration_seconds", "向量写入耗时",
        buckets=(0.1, 0.5, 1, 3, 10, 30, 60, 180), registry=REGISTRY,
    )
    KNOWLEDGE_PARSE_FAILURE = Counter(
        "knowledge_parse_failure_total", "解析失败次数", ["code"], registry=REGISTRY,
    )
    KNOWLEDGE_OCR_FAILURE = Counter(
        "knowledge_ocr_failure_total", "OCR 失败次数", ["code"], registry=REGISTRY,
    )
    KNOWLEDGE_EMPTY_EXTRACTION = Counter(
        "knowledge_empty_extraction_total", "空内容提取次数", registry=REGISTRY,
    )
    KNOWLEDGE_CHUNK_COUNT = Gauge(
        "knowledge_chunk_count", "知识库 Chunk 数", ["knowledge_base_id"], registry=REGISTRY,
    )
    KNOWLEDGE_VECTOR_COUNT = Gauge(
        "knowledge_vector_count", "知识库向量点数", ["knowledge_base_id"], registry=REGISTRY,
    )
    KNOWLEDGE_RETRIEVAL_DURATION = Histogram(
        "knowledge_retrieval_duration_seconds", "检索耗时",
        ["mode"], buckets=(0.01, 0.05, 0.1, 0.3, 0.5, 1, 3, 10), registry=REGISTRY,
    )
    KNOWLEDGE_RETRIEVAL_CANDIDATES = Histogram(
        "knowledge_retrieval_candidates", "检索候选数",
        buckets=(0, 1, 5, 10, 20, 30, 60, 100), registry=REGISTRY,
    )
    KNOWLEDGE_RETRIEVAL_EMPTY = Counter(
        "knowledge_retrieval_empty_total", "无可靠证据（拒答）次数", registry=REGISTRY,
    )
    KNOWLEDGE_RERANKER_DURATION = Histogram(
        "knowledge_reranker_duration_seconds", "Reranker 耗时",
        buckets=(0.01, 0.05, 0.1, 0.3, 0.5, 1, 3), registry=REGISTRY,
    )

    # ── Work Orchestrator（任务书 §15）──────────────────────────────────
    WORK_PLAN_GENERATION_LATENCY = Histogram(
        "work_plan_generation_latency_seconds", "WorkPlan 生成耗时",
        ["mode", "outcome"], registry=REGISTRY,
        buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 40),
    )
    WORK_PLAN_INVALID = Counter(
        "work_plan_invalid_total", "WorkPlan 非法/校验失败次数",
        ["reason"], registry=REGISTRY,
    )
    WORK_PLAN_FALLBACK = Counter(
        "work_plan_fallback_total", "WorkPlan 安全回退次数",
        ["reason"], registry=REGISTRY,
    )
    WORK_PLAN_STEP_COUNT = Histogram(
        "work_plan_step_count", "WorkPlan 步骤数",
        buckets=(1, 2, 3, 4, 5, 6), registry=REGISTRY,
    )
    WORK_STEP_COMPLETION = Counter(
        "work_step_completion_total", "工作步骤完成情况",
        ["executor_profile", "status"], registry=REGISTRY,
    )
    WORK_PLAN_FINAL_VERIFICATION = Counter(
        "work_plan_final_verification_total", "WorkPlan 最终验收结果",
        ["status"], registry=REGISTRY,
    )
    WORK_PLAN_RECOVERY = Counter(
        "work_plan_recovery_total", "WorkPlan 恢复次数",
        ["result"], registry=REGISTRY,
    )
    WORK_PLAN_DUPLICATE_EXECUTION = Counter(
        "work_plan_duplicate_execution_total", "WorkPlan 重复执行检测次数",
        registry=REGISTRY,
    )
    WORK_PLAN_MODEL_CALL_OVERHEAD = Counter(
        "work_plan_model_call_overhead_total", "编排层额外模型调用数",
        ["kind"], registry=REGISTRY,
    )

    # ── Conversation Memory（历史会话检索）────────────────────────────────
    CONVERSATION_INDEX_JOBS = Counter(
        "conversation_memory_index_jobs_total", "会话索引任务结果",
        ["job_type", "status"], registry=REGISTRY,
    )
    CONVERSATION_INDEX_DURATION = Histogram(
        "conversation_memory_index_duration_seconds", "会话索引任务耗时",
        ["job_type"], registry=REGISTRY,
        buckets=(0.05, 0.1, 0.5, 1, 3, 10, 30, 60, 180),
    )
    CONVERSATION_INDEX_LAG = Histogram(
        "conversation_memory_index_lag_seconds", "消息写入到索引完成的滞后",
        registry=REGISTRY, buckets=(0.5, 1, 3, 5, 10, 30, 60, 180, 600),
    )
    CONVERSATION_RETRIEVAL_DURATION = Histogram(
        "conversation_memory_retrieval_duration_seconds", "历史会话检索耗时",
        ["mode"], registry=REGISTRY,
        buckets=(0.01, 0.05, 0.1, 0.3, 0.5, 1, 3, 10),
    )
    CONVERSATION_RETRIEVAL_RESULTS = Histogram(
        "conversation_memory_retrieval_results", "历史会话检索命中数",
        registry=REGISTRY, buckets=(0, 1, 2, 3, 5, 8, 12, 20),
    )
    CONVERSATION_RETRIEVAL_EMPTY = Counter(
        "conversation_memory_retrieval_empty_total", "历史会话检索无结果次数",
        ["reason"], registry=REGISTRY,
    )
    CONVERSATION_PLANNER = Counter(
        "conversation_memory_planner_total", "历史检索规划结果",
        ["result"], registry=REGISTRY,
    )
    CONVERSATION_CONTEXT_TOKENS = Histogram(
        "conversation_memory_context_tokens", "注入的历史上下文 Token 数",
        registry=REGISTRY, buckets=(0, 100, 200, 400, 800, 1200, 2000, 4000),
    )
    CONVERSATION_SOURCE_VIOLATION = Counter(
        "conversation_memory_blocked_sources_total", "检索时被 ACL/存在性校验拦截的来源数",
        registry=REGISTRY,
    )

    # ── Context & Memory Runtime（任务书 §10）────────────────────────────
    CONTEXT_INPUT_TOKENS = Histogram(
        "context_input_tokens_estimated", "每次模型调用的输入 Token 估算",
        ["level"], registry=REGISTRY,
        buckets=(100, 500, 1000, 2000, 4000, 8000, 16000, 32000, 64000, 128000),
    )
    CONTEXT_OVERFLOW = Counter(
        "context_overflow_total", "上下文超出模型窗口（显式失败）",
        ["reason"], registry=REGISTRY,
    )
    CONTEXT_COMPACTIONS = Counter(
        "context_compactions_total", "上下文压缩次数",
        ["trigger"], registry=REGISTRY,
    )
    CONTEXT_COMPACTION_TOKENS = Histogram(
        "context_compaction_before_tokens", "压缩前输入 Token 估算",
        ["trigger"], registry=REGISTRY,
        buckets=(1000, 2000, 4000, 8000, 16000, 32000, 64000, 128000),
    )
    CONTEXT_SNAPSHOTS = Counter(
        "context_snapshot_saved_total", "Working Context 快照落盘次数",
        ["reason"], registry=REGISTRY,
    )
    CONTEXT_RESTORES = Counter(
        "context_restore_total", "恢复时快照核验结果",
        ["result"], registry=REGISTRY,
    )
    CONTEXT_SECTION_TOKENS = Gauge(
        "context_section_tokens", "最近一次上下文中各 Section Token 估算",
        ["section"], registry=REGISTRY,
    )
    MEMORY_EVENTS = Counter(
        "memory_events_total", "长期记忆生命周期事件",
        ["event"], registry=REGISTRY,
    )
    MEMORY_JOBS = Counter(
        "memory_extraction_jobs_total", "长期记忆提取 Job 结果",
        ["job_type", "status"], registry=REGISTRY,
    )
    MEMORY_JOB_DURATION = Histogram(
        "memory_extraction_job_duration_seconds", "长期记忆提取 Job 耗时",
        ["job_type"], registry=REGISTRY,
        buckets=(0.1, 0.5, 1, 3, 10, 30, 60, 120, 300),
    )
    MEMORY_RETRIEVAL_DURATION = Histogram(
        "memory_retrieval_duration_seconds", "长期记忆检索耗时",
        ["mode"], registry=REGISTRY,
        buckets=(0.01, 0.05, 0.1, 0.3, 0.5, 1, 3, 10),
    )
    MEMORY_RETRIEVAL_HITS = Histogram(
        "memory_retrieval_hits", "长期记忆检索命中数",
        registry=REGISTRY, buckets=(0, 1, 2, 3, 5, 8, 12, 20),
    )
    MEMORY_CONTEXT_TOKENS = Histogram(
        "memory_context_tokens", "注入上下文的长期记忆 Token 数",
        registry=REGISTRY, buckets=(0, 100, 200, 400, 800, 1200, 2000),
    )
    MEMORY_CONFLICTS = Counter(
        "memory_conflicts_total", "长期记忆冲突检测次数", registry=REGISTRY,
    )
    AGENT_TOKEN_ESTIMATE_DELTA = Histogram(
        "agent_token_estimate_delta", "输入 Token 估算与真实 usage 的差异",
        registry=REGISTRY, buckets=(-2000, -500, -100, -20, 0, 20, 100, 500, 2000, 8000),
    )


def _safe(fn):
    """指标记录防御式包装：任何指标异常只记日志、不影响业务。"""
    def wrapper(*args, **kwargs):
        if not _AVAILABLE:
            return None
        try:
            return fn(*args, **kwargs)
        except Exception as e:  # noqa: BLE001
            logger.debug("metrics record failed: %s", e)
            return None
    return wrapper


@_safe
def observe_run_finished(status: str, duration_seconds: float, agent_type: str = "assistant") -> None:
    AGENT_RUNS_TOTAL.labels(status=status, agent_type=agent_type).inc()
    AGENT_RUN_DURATION.labels(status=status).observe(max(0.0, duration_seconds))


@_safe
def observe_queue_wait(seconds: float) -> None:
    AGENT_QUEUE_WAIT.observe(max(0.0, seconds))


@_safe
def set_active_runs(count: int) -> None:
    AGENT_ACTIVE_RUNS.set(count)


@_safe
def inc_retry(reason: str) -> None:
    AGENT_RUN_RETRIES.labels(reason=reason).inc()


@_safe
def inc_recovery(decision: str) -> None:
    AGENT_RECOVERY.labels(decision=decision).inc()


@_safe
def inc_lease_lost() -> None:
    AGENT_LEASE_LOST.inc()


@_safe
def observe_tool(tool: str, status: str, duration_seconds: Optional[float] = None) -> None:
    AGENT_TOOL_CALLS.labels(tool=tool, status=status).inc()
    if duration_seconds is not None:
        AGENT_TOOL_DURATION.labels(tool=tool).observe(max(0.0, duration_seconds))


@_safe
def observe_model(provider: str, model: str, status: str,
                  latency_seconds: Optional[float] = None,
                  prompt_tokens: int = 0, completion_tokens: int = 0) -> None:
    AGENT_MODEL_CALLS.labels(provider=provider, model=model, status=status).inc()
    if latency_seconds is not None:
        AGENT_MODEL_LATENCY.labels(provider=provider, model=model).observe(max(0.0, latency_seconds))
    if prompt_tokens:
        AGENT_TOKENS.labels(provider=provider, model=model, direction="input").inc(prompt_tokens)
    if completion_tokens:
        AGENT_TOKENS.labels(provider=provider, model=model, direction="output").inc(completion_tokens)


@_safe
def inc_sse_reconnect() -> None:
    AGENT_SSE_RECONNECT.inc()


@_safe
def observe_event_lag(seconds: float) -> None:
    AGENT_EVENT_LAG.observe(max(0.0, seconds))


@_safe
def observe_checkpoint_write(seconds: float) -> None:
    AGENT_CHECKPOINT_WRITE.observe(max(0.0, seconds))


@_safe
def observe_document_stage(task_type: str, stage: str, outcome: str, seconds: float) -> None:
    DOCUMENT_STAGE_DURATION.labels(task_type=task_type, stage=stage, outcome=outcome).observe(seconds)


@_safe
def record_document_validation(task_type: str, passed: bool) -> None:
    DOCUMENT_VALIDATION.labels(task_type=task_type, outcome="passed" if passed else "failed").inc()


# ── Workspace Sandbox Runtime ─────────────────────────────────────────────

@_safe
def set_sandbox_capacity(runner_count: int, active_count: int, queue_depth: int,
                         cpu_reserved_millis: int = 0, memory_reserved_bytes: int = 0) -> None:
    SANDBOX_RUNNER_ONLINE.set(runner_count)
    SANDBOX_ACTIVE_COUNT.set(active_count)
    SANDBOX_QUEUE_DEPTH.set(queue_depth)
    SANDBOX_CPU_RESERVED.set(cpu_reserved_millis / 1000.0)
    SANDBOX_MEMORY_RESERVED.set(memory_reserved_bytes)


@_safe
def set_runner_heartbeat_age(node: str, seconds: float) -> None:
    SANDBOX_RUNNER_HEARTBEAT_AGE.labels(node=node).set(max(0.0, seconds))


@_safe
def observe_sandbox_queue_wait(seconds: float) -> None:
    SANDBOX_QUEUE_WAIT.observe(max(0.0, seconds))


@_safe
def observe_sandbox_provision(seconds: float) -> None:
    SANDBOX_PROVISION_DURATION.observe(max(0.0, seconds))


@_safe
def observe_sandbox_start(seconds: float) -> None:
    SANDBOX_START_DURATION.observe(max(0.0, seconds))


@_safe
def set_sandbox_usage(cpu_cores: float = 0.0, memory_bytes: int = 0,
                      volume_bytes: int = 0) -> None:
    SANDBOX_CPU_USAGE.set(max(0.0, cpu_cores))
    SANDBOX_MEMORY_USAGE.set(max(0, memory_bytes))
    SANDBOX_VOLUME_USAGE.set(max(0, volume_bytes))


@_safe
def inc_sandbox_job_retry() -> None:
    SANDBOX_JOB_RETRY.inc()


@_safe
def inc_sandbox_reconcile_mismatch() -> None:
    SANDBOX_RECONCILE_MISMATCH.inc()


@_safe
def inc_sandbox_oom() -> None:
    SANDBOX_OOM.inc()


@_safe
def inc_service_restart(result: str = "ok") -> None:
    SERVICE_RESTART.labels(result=result).inc()


@_safe
def set_service_health(workspace_id: int, service: str, healthy: bool) -> None:
    SERVICE_HEALTH.labels(workspace=str(workspace_id), service=service).set(
        1 if healthy else 0)


@_safe
def inc_preview_request(denied: bool = False) -> None:
    PREVIEW_REQUESTS.labels(result="denied" if denied else "ok").inc()


# ── Knowledge Ingestion & RAG ────────────────────────────────────────────

@_safe
def observe_knowledge_job(status: str, stage: str, duration_seconds: Optional[float] = None) -> None:
    KNOWLEDGE_JOBS_TOTAL.labels(status=status, stage=stage).inc()
    if duration_seconds is not None:
        KNOWLEDGE_JOB_DURATION.observe(max(0.0, duration_seconds))


@_safe
def set_knowledge_pending_jobs(count: int) -> None:
    KNOWLEDGE_JOBS_PENDING.set(max(0, int(count)))


@_safe
def observe_knowledge_parse(seconds: float) -> None:
    KNOWLEDGE_PARSE_DURATION.observe(max(0.0, seconds))


@_safe
def observe_knowledge_ocr(seconds: float) -> None:
    KNOWLEDGE_OCR_DURATION.observe(max(0.0, seconds))


@_safe
def observe_knowledge_embedding(seconds: float) -> None:
    KNOWLEDGE_EMBEDDING_DURATION.observe(max(0.0, seconds))


@_safe
def observe_knowledge_index_write(seconds: float) -> None:
    KNOWLEDGE_INDEX_WRITE_DURATION.observe(max(0.0, seconds))


@_safe
def inc_knowledge_parse_failure(code: str = "parse_failed") -> None:
    KNOWLEDGE_PARSE_FAILURE.labels(code=code or "parse_failed").inc()


@_safe
def inc_knowledge_ocr_failure(code: str = "ocr_failed") -> None:
    KNOWLEDGE_OCR_FAILURE.labels(code=code or "ocr_failed").inc()


@_safe
def inc_knowledge_empty_extraction() -> None:
    KNOWLEDGE_EMPTY_EXTRACTION.inc()


@_safe
def set_knowledge_counts(knowledge_base_id: int, chunk_count: int, vector_count: int) -> None:
    KNOWLEDGE_CHUNK_COUNT.labels(knowledge_base_id=str(knowledge_base_id)).set(max(0, chunk_count))
    KNOWLEDGE_VECTOR_COUNT.labels(knowledge_base_id=str(knowledge_base_id)).set(max(0, vector_count))


@_safe
def observe_knowledge_retrieval(mode: str, seconds: float, candidates: int = 0,
                                empty: bool = False) -> None:
    KNOWLEDGE_RETRIEVAL_DURATION.labels(mode=mode or "hybrid").observe(max(0.0, seconds))
    KNOWLEDGE_RETRIEVAL_CANDIDATES.observe(max(0, int(candidates)))
    if empty:
        KNOWLEDGE_RETRIEVAL_EMPTY.inc()


@_safe
def observe_knowledge_reranker(seconds: float) -> None:
    KNOWLEDGE_RERANKER_DURATION.observe(max(0.0, seconds))


# ── Work Orchestrator 指标 ──────────────────────────────────────────────

@_safe
def observe_work_plan_generation(seconds: float, *, mode: str = "auto", outcome: str = "ok") -> None:
    WORK_PLAN_GENERATION_LATENCY.labels(mode=mode or "auto", outcome=outcome or "ok").observe(
        max(0.0, seconds)
    )


@_safe
def inc_work_plan_invalid(reason: str = "invalid") -> None:
    WORK_PLAN_INVALID.labels(reason=(reason or "invalid")[:60]).inc()


@_safe
def inc_work_plan_fallback(reason: str = "unknown") -> None:
    WORK_PLAN_FALLBACK.labels(reason=(reason or "unknown")[:60]).inc()


@_safe
def observe_work_plan_steps(count: int) -> None:
    WORK_PLAN_STEP_COUNT.observe(max(1, int(count)))


@_safe
def observe_work_step(executor_profile: str, status: str) -> None:
    WORK_STEP_COMPLETION.labels(
        executor_profile=executor_profile or "unknown", status=status or "unknown",
    ).inc()


@_safe
def inc_work_plan_verification(status: str) -> None:
    WORK_PLAN_FINAL_VERIFICATION.labels(status=status or "unknown").inc()


@_safe
def inc_work_plan_recovery(result: str = "resumed") -> None:
    WORK_PLAN_RECOVERY.labels(result=(result or "resumed")[:40]).inc()


@_safe
def inc_work_plan_duplicate_execution() -> None:
    WORK_PLAN_DUPLICATE_EXECUTION.inc()


@_safe
def inc_work_plan_model_overhead(kind: str = "planner") -> None:
    WORK_PLAN_MODEL_CALL_OVERHEAD.labels(kind=(kind or "planner")[:40]).inc()


# ── Conversation Memory ──────────────────────────────────────────────────

@_safe
def observe_conversation_index(job_type: str, status: str, seconds: float = 0.0) -> None:
    CONVERSATION_INDEX_JOBS.labels(
        job_type=job_type or "index", status=status or "unknown",
    ).inc()
    if seconds > 0:
        CONVERSATION_INDEX_DURATION.labels(job_type=job_type or "index").observe(
            max(0.0, seconds)
        )


@_safe
def observe_conversation_index_lag(seconds: float) -> None:
    CONVERSATION_INDEX_LAG.observe(max(0.0, seconds))


@_safe
def observe_conversation_retrieval(mode: str, seconds: float, results: int, *,
                                   empty_reason: str = "") -> None:
    CONVERSATION_RETRIEVAL_DURATION.labels(mode=mode or "hybrid").observe(max(0.0, seconds))
    CONVERSATION_RETRIEVAL_RESULTS.observe(max(0, int(results)))
    if empty_reason:
        CONVERSATION_RETRIEVAL_EMPTY.labels(reason=empty_reason[:60]).inc()


@_safe
def inc_conversation_planner(result: str) -> None:
    CONVERSATION_PLANNER.labels(result=(result or "unknown")[:40]).inc()


@_safe
def observe_conversation_context_tokens(tokens: int) -> None:
    CONVERSATION_CONTEXT_TOKENS.observe(max(0, int(tokens)))


@_safe
def inc_conversation_blocked_sources(count: int = 1) -> None:
    CONVERSATION_SOURCE_VIOLATION.inc(max(0, int(count)))


# ── Context & Memory Runtime ────────────────────────────────────────────

@_safe
def observe_context_input(tokens: int, *, level: str = "ok") -> None:
    CONTEXT_INPUT_TOKENS.labels(level=level or "ok").observe(max(0, int(tokens)))


@_safe
def inc_context_overflow(reason: str = "unknown") -> None:
    CONTEXT_OVERFLOW.labels(reason=(reason or "unknown")[:60]).inc()


@_safe
def observe_context_compaction(trigger: str, before_tokens: int) -> None:
    label = (trigger or "unknown")[:40]
    CONTEXT_COMPACTIONS.labels(trigger=label).inc()
    CONTEXT_COMPACTION_TOKENS.labels(trigger=label).observe(max(0, int(before_tokens)))


@_safe
def inc_context_snapshot(reason: str = "periodic") -> None:
    CONTEXT_SNAPSHOTS.labels(reason=(reason or "periodic")[:40]).inc()


@_safe
def inc_context_restore(result: str = "valid") -> None:
    CONTEXT_RESTORES.labels(result=(result or "unknown")[:40]).inc()


@_safe
def set_context_section_tokens(section: str, tokens: int) -> None:
    CONTEXT_SECTION_TOKENS.labels(section=(section or "unknown")[:60]).set(
        max(0, int(tokens))
    )


@_safe
def inc_memory_event(event: str) -> None:
    MEMORY_EVENTS.labels(event=(event or "unknown")[:80]).inc()


@_safe
def observe_memory_job(job_type: str, status: str, seconds: float = 0.0) -> None:
    MEMORY_JOBS.labels(
        job_type=(job_type or "extract_run")[:40], status=(status or "unknown")[:20],
    ).inc()
    if seconds > 0:
        MEMORY_JOB_DURATION.labels(job_type=(job_type or "extract_run")[:40]).observe(
            max(0.0, seconds)
        )


@_safe
def observe_memory_retrieval(mode: str, seconds: float, hits: int) -> None:
    MEMORY_RETRIEVAL_DURATION.labels(mode=(mode or "hybrid")[:40]).observe(
        max(0.0, seconds)
    )
    MEMORY_RETRIEVAL_HITS.observe(max(0, int(hits)))


@_safe
def observe_memory_context_tokens(tokens: int) -> None:
    MEMORY_CONTEXT_TOKENS.observe(max(0, int(tokens)))


@_safe
def inc_memory_conflict(count: int = 1) -> None:
    MEMORY_CONFLICTS.inc(max(0, int(count)))


@_safe
def observe_token_estimate_delta(delta: int) -> None:
    AGENT_TOKEN_ESTIMATE_DELTA.observe(int(delta))


def render() -> tuple[bytes, str]:
    """/metrics 响应体（未安装 prometheus_client 时返回空文本）。"""
    if not _AVAILABLE:
        return b"", "text/plain; charset=utf-8"
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST
