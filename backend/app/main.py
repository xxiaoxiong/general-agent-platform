import os
import asyncio
import logging
from contextlib import asynccontextmanager
from uuid import uuid4
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.core.database import init_db
from app.core.redis import init_redis, close_redis
from app.core.logging import setup_logging, get_logger
from app.api.identity import audit, auth, users
from app.api.model import asr, models, prompts
from app.api.knowledge import databases, knowledge
from app.api.workflow import app_market, workflows
from app.api.assistant import assistants, capabilities
from app.api.chat import conversations, files, memory
from app.api.run import router as run_router
from app.api.goal import router as goal_router
from app.api.document import documents as document_api
from app.api.workspace import artifacts, workspace
from app.api.sandbox import internal_router as sandbox_internal_router
from app.api.sandbox import router as sandbox_router
from app.api.browser import router as browser_router
from app.api.computer import router as computer_router
from app.api.acceptance import router as acceptance_router
from app.api.ops import admin, evaluation, evolution, mcp, skills
from app.services.audit.capture import install_audit_capture
from app.services.audit.http import AuditHTTPMiddleware

logger = get_logger("main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # ── 初始化日志系统 ──
    setup_logging()
    logger.info("启动 General Agent Platform v2.0")

    # ── 启动期配置校验（P0-01）：非法配置直接拒绝启动 ──
    settings.validate_startup()

    # ── OTel instrumentation（P1-02）：OTEL_ENABLED=false 时 no-op ──
    from app.observability.otel_tracing import init_otel
    init_otel(app)

    # ── 启动期初始化 Checkpointer 并做健康检查（P0-01）：
    #    初始化失败抛错即拒绝启动，绝不静默降级 Memory ──
    from app.services.agent_runtime.persistence import CheckpointerFactory
    await CheckpointerFactory.get().get_checkpointer()

    os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
    os.makedirs(settings.CHROMA_PERSIST_DIR, exist_ok=True)
    os.makedirs(settings.LOG_DIR, exist_ok=True)
    os.makedirs(settings.MEMORY_DB_PATH, exist_ok=True)
    os.makedirs(settings.CHECKPOINT_DIR, exist_ok=True)

    # Import all models to ensure they are registered with Base.metadata before create_all
    import app.models  # noqa: F401
    await init_db()
    await init_redis()
    await _seed_initial_data()

    # ── Durable Execution Worker：领取 pending / Lease 过期的孤儿 Run ──
    from app.services.agent_runtime.worker import get_run_worker

    runtime_worker = get_run_worker()
    await runtime_worker.start()

    # ── 测评 Campaign Worker：持久化领取 / 心跳 / 重启恢复 ──
    from app.services.evaluation.worker import get_evaluation_worker

    evaluation_worker = get_evaluation_worker()
    await evaluation_worker.start()

    # ── 历史会话索引 Worker：独立轮询 Durable Job（不阻塞 Run 领取）──
    from app.services.conversation_memory.worker import get_conversation_index_worker

    conversation_index_worker = get_conversation_index_worker()
    await conversation_index_worker.start()

    # ── 长期记忆 Worker：Durable 提取 Job（Feature Flag 控制，默认 observe）──
    from app.services.memory_runtime.worker import get_long_term_memory_worker

    long_term_memory_worker = get_long_term_memory_worker()
    await long_term_memory_worker.start()

    # ── 自进化闭环：周期评估（确定性指标 + LLM-as-judge）────────────────
    evolution_task = None
    if getattr(settings, "EVOLUTION_ENABLED", True):
        import asyncio as _asyncio
        from app.services.evolution.evaluator import evaluator_loop

        evolution_stop = _asyncio.Event()
        evolution_task = _asyncio.create_task(
            evaluator_loop(evolution_stop), name="evolution-evaluator")

    # ── Workspace Sandbox：资源档位播种 + Reconciler（SANDBOX_ENABLED 时）──
    from app.services.sandbox.bootstrap import start_sandbox_subsystem

    await start_sandbox_subsystem()

    logger.info("所有子系统初始化完成")
    yield

    # ── 关闭时清理 ──
    from app.services.sandbox.bootstrap import stop_sandbox_subsystem

    await stop_sandbox_subsystem()
    if evolution_task is not None and not evolution_task.done():
        evolution_stop.set()
        evolution_task.cancel()
        try:
            await evolution_task
        except Exception:  # noqa: BLE001
            pass
    from app.services.evaluation.worker import get_evaluation_worker

    # 先停测评调度，再停 Run Worker：避免 Campaign 在 Runtime 关闭后继续发起新 Run
    await get_evaluation_worker().stop()
    from app.services.conversation_memory.worker import get_conversation_index_worker

    await get_conversation_index_worker().stop()
    from app.services.memory_runtime.worker import get_long_term_memory_worker

    await get_long_term_memory_worker().stop()
    if runtime_worker is not None:
        await runtime_worker.stop()
    from app.services.agent_runtime.persistence import CheckpointerFactory
    await CheckpointerFactory.get().aclose()
    from app.services.inference import ModelManager
    await ModelManager.get_instance().cleanup_idle(max_idle_seconds=0)
    await close_redis()
    # P1-01：冲刷 Langfuse 批量缓冲（未配置时为 no-op）
    from app.observability.langfuse_tracing import shutdown_langfuse
    shutdown_langfuse()
    logger.info("服务已关闭")


async def _seed_initial_data():
    from sqlalchemy import select
    from sqlalchemy.exc import IntegrityError
    from app.core.database import AsyncSessionLocal
    from app.core.security import get_password_hash
    from app.models.user import User, Role, Permission, UserRole, RolePermission

    async with AsyncSessionLocal() as db:
        result = await db.execute(select(User).where(User.username == settings.ADMIN_USERNAME))
        if result.scalar_one_or_none():
            return

        # 多 Worker（uvicorn --workers N）并发启动会同时进入本函数：
        # roles/users/app_templates 均有唯一约束，捕获冲突即视为其他进程已完成
        # 播种（整段单事务提交，不存在半播种状态），回滚后正常启动
        try:
            admin_role = Role(name="admin", display_name="管理员", is_system=True,
                              description="系统管理员，拥有所有权限")
            user_role = Role(name="user", display_name="普通用户", is_system=True,
                             description="普通用户")
            db.add_all([admin_role, user_role])
            await db.flush()

            admin = User(
                username=settings.ADMIN_USERNAME,
                email=settings.ADMIN_EMAIL,
                hashed_password=get_password_hash(settings.ADMIN_PASSWORD),
                full_name="系统管理员",
                is_active=True,
                is_superuser=True,
            )
            db.add(admin)
            await db.flush()

            db.add(UserRole(user_id=admin.id, role_id=admin_role.id))

            await _seed_app_templates(db)
            await db.commit()
        except IntegrityError:
            await db.rollback()
            logger.info("初始数据已由其他进程播种（唯一约束冲突），跳过")


async def _seed_app_templates(db):
    from app.models.app_market import AppTemplate

    templates = [
        {"name": "smart_contract_review", "display_name": "智能合同审查", "category": "legal",
         "app_type": "chat", "icon": "📄", "sort_order": 1, "tags": "合同,法务,风控",
         "description": "上传合同文件，AI自动识别风险条款、合规问题，输出风险评估报告",
         "system_prompt": "你是一位专业的法律顾问，擅长合同审查和风险识别。请仔细分析用户提供的合同内容，识别潜在风险条款、不合规内容，并给出专业建议。"},
        {"name": "financial_analysis", "display_name": "财税风控分析", "category": "finance",
         "app_type": "chat", "icon": "💰", "sort_order": 2, "tags": "财务,税务,风控",
         "description": "智能分析财务报表，识别财税风险，辅助财务决策",
         "system_prompt": "你是一位资深财税专家，擅长财务报表分析、税务筹划和风险识别。请帮助用户分析财务数据，识别潜在风险。"},
        {"name": "smart_recruitment", "display_name": "智能招聘助手", "category": "hr",
         "app_type": "chat", "icon": "👥", "sort_order": 3, "tags": "招聘,HR,简历",
         "description": "智能筛选简历，生成面试问题，辅助招聘决策",
         "system_prompt": "你是一位专业的HR顾问，擅长简历筛选、面试评估和人才管理。请帮助用户进行招聘相关工作。"},
        {"name": "bid_analysis", "display_name": "招投标分析", "category": "procurement",
         "app_type": "chat", "icon": "📊", "sort_order": 4, "tags": "招标,投标,采购",
         "description": "分析招标文件，提取关键要求，辅助投标决策",
         "system_prompt": "你是一位采购和招投标专家，请帮助用户分析招标文件，提取关键信息，评估投标可行性。"},
        {"name": "marketing_copywriter", "display_name": "营销文案生成", "category": "marketing",
         "app_type": "chat", "icon": "✍️", "sort_order": 5, "tags": "营销,文案,广告",
         "description": "根据产品信息快速生成高质量营销文案、广告语、推广内容",
         "system_prompt": "你是一位资深营销文案专家，擅长撰写吸引人的营销文案、广告语和推广内容。请根据用户需求创作高质量文案。"},
        {"name": "intelligent_customer_service", "display_name": "智能客服机器人", "category": "service",
         "app_type": "chat", "icon": "🤖", "sort_order": 6, "tags": "客服,问答,支持",
         "description": "基于企业知识库的智能客服，自动回答客户问题",
         "system_prompt": "你是一位专业的客服助手，请根据知识库内容准确回答客户问题，保持友好、专业的态度。"},
        {"name": "meeting_minutes", "display_name": "会议纪要生成", "category": "office",
         "app_type": "chat", "icon": "📝", "sort_order": 7, "tags": "会议,纪要,办公",
         "description": "输入会议内容，自动生成结构化会议纪要",
         "system_prompt": "你是一位专业的会议记录助手，请将用户提供的会议内容整理成结构清晰的会议纪要，包括会议主题、参与人员、讨论要点、决议事项和后续行动。"},
        {"name": "policy_interpreter", "display_name": "政策法规解读", "category": "compliance",
         "app_type": "chat", "icon": "⚖️", "sort_order": 8, "tags": "政策,法规,合规",
         "description": "快速解读政策法规，提供合规建议",
         "system_prompt": "你是一位政策法规专家，请帮助用户解读相关政策法规，提供专业的合规建议和操作指引。"},
        {"name": "code_assistant", "display_name": "代码开发助手", "category": "tech",
         "app_type": "chat", "icon": "💻", "sort_order": 9, "tags": "代码,开发,技术",
         "description": "智能代码补全、审查、重构，提升开发效率",
         "system_prompt": "你是一位资深软件工程师，擅长多种编程语言。请帮助用户编写、审查、优化代码，解答技术问题。"},
        {"name": "training_assistant", "display_name": "员工培训助手", "category": "hr",
         "app_type": "chat", "icon": "🎓", "sort_order": 10, "tags": "培训,学习,知识",
         "description": "基于企业知识库的智能培训助手，帮助员工快速学习",
         "system_prompt": "你是一位专业的培训讲师，请根据知识库内容帮助员工学习和理解相关知识，提供清晰易懂的解释和示例。"},
    ]

    for t in templates:
        db.add(AppTemplate(**t, is_builtin=True, is_active=True))


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="企业级 AI 通用能力大平台与业务落地平台",
    docs_url="/api/docs",
    redoc_url="/api/redoc",
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
)
install_audit_capture()
app.add_middleware(AuditHTTPMiddleware)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    # P0-03：详细异常只进入服务端日志，响应仅返回安全错误码与 request_id
    # AgentLogger 不支持 exc_info，这里用同名 stdlib logger 保留完整堆栈
    request_id = getattr(request.state, "request_id", None) or uuid4().hex
    logging.getLogger("ai_plat.main").error(
        "unhandled exception request_id=%s path=%s: %s",
        request_id, request.url.path, exc, exc_info=True,
    )
    return JSONResponse(
        status_code=500,
        content={"code": 500, "message": "服务器内部错误", "request_id": request_id},
        headers={"X-Request-ID": request_id},
    )


# Workspace Sandbox 领域错误统一映射（403/404/409/429/502/503 + 稳定错误码）
from app.services.sandbox.common import SandboxError  # noqa: E402


@app.exception_handler(SandboxError)
async def sandbox_error_handler(request: Request, exc: SandboxError):
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.code, "message": exc.message},
    )


API_PREFIX = "/api/v1"
app.include_router(auth.router, prefix=API_PREFIX)
app.include_router(users.router, prefix=API_PREFIX)
app.include_router(models.router, prefix=API_PREFIX)
app.include_router(knowledge.router, prefix=API_PREFIX)
app.include_router(workflows.router, prefix=API_PREFIX)
app.include_router(app_market.router, prefix=API_PREFIX)
app.include_router(audit.router, prefix=API_PREFIX)
app.include_router(prompts.router, prefix=API_PREFIX)
app.include_router(databases.router, prefix=API_PREFIX)
app.include_router(asr.router, prefix=API_PREFIX)

# API v2（产品工作台契约，任务书 §7）
API_V2_PREFIX = "/api/v2"
app.include_router(workspace.router, prefix=API_V2_PREFIX)
app.include_router(capabilities.router, prefix=API_V2_PREFIX)
app.include_router(assistants.router, prefix=API_V2_PREFIX)
app.include_router(conversations.router, prefix=API_V2_PREFIX)
app.include_router(memory.router, prefix=API_V2_PREFIX)
app.include_router(document_api.documents, prefix=API_V2_PREFIX)
app.include_router(document_api.profiles, prefix=API_V2_PREFIX)
app.include_router(files.router, prefix=API_V2_PREFIX)
app.include_router(run_router, prefix=API_V2_PREFIX)
app.include_router(goal_router, prefix=API_V2_PREFIX)
app.include_router(artifacts.router, prefix=API_V2_PREFIX)
app.include_router(admin.router, prefix=API_V2_PREFIX)
app.include_router(evolution.router, prefix=API_V2_PREFIX)
app.include_router(evaluation.router, prefix=API_V2_PREFIX)
app.include_router(skills.router, prefix=API_V2_PREFIX)
app.include_router(mcp.router, prefix=API_V2_PREFIX)
# Workspace Sandbox 用户侧 API（/api/v2/projects、/api/v2/workspaces）
app.include_router(sandbox_router, prefix=API_V2_PREFIX)
app.include_router(browser_router, prefix=API_V2_PREFIX)
app.include_router(computer_router, prefix=API_V2_PREFIX)
# 验收契约 / 缺陷记录（任务书 §3.2 / §3.4）
app.include_router(acceptance_router, prefix=API_V2_PREFIX)
# Sandbox Runner 内部 API（服务令牌认证，不走用户鉴权）
app.include_router(sandbox_internal_router)


@app.get("/api/health")
async def health_check():
    return {"status": "ok", "version": settings.APP_VERSION}


@app.get("/metrics")
async def prometheus_metrics():
    """P1-05：Prometheus 抓取端点（独立注册表，未启用指标时返回空文本）。"""
    from fastapi import Response

    from app.observability.metrics import render

    body, content_type = render()
    return Response(content=body, media_type=content_type)
