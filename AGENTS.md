# AGENTS.md — AI 编码代理协作指南

本文件面向在本仓库（General Agent Platform）中工作的 AI 编码代理，描述架构约定、常用命令与已知陷阱。动手改代码前请先通读「已知陷阱」一节。

## 项目概述

可私有化部署的企业级通用 Agent 平台：多模型对话、Agent 智能体（LangGraph 执行内核 + Durable Execution）、企业知识库（RAG）、可视化流程编排、提示词工程、应用市场，以及 Langfuse 全链路可观测与 Agent 自进化闭环。

- 代码注释、提交信息、文档统一使用**中文**（标识符用英文）。
- 后端 Python 3.11 + FastAPI + SQLAlchemy(async)，前端 Vue 3 + TypeScript + Element Plus。

## 目录结构

```
backend/
  app/api/            # 路由按产品模块分包（URL 前缀保持 /api/v1、/api/v2 不变）
    identity/         # auth / users / audit
    model/            # models / prompts / asr
    knowledge/        # knowledge / databases
    workflow/         # workflows / app_market
    assistant/        # assistants / capabilities
    chat/             # conversations / files
    run/              # Run 域（core 生命周期 / admin 核对与返工 / review 文档审阅）
    document/         # documents / document-profiles
    workspace/        # workspace / artifacts
    ops/              # admin / evaluation / evolution / skills / mcp
    common/           # schemas / serializers（无路由）
  app/core/           # config.py（全量配置，启动期校验）、database.py、security、redis
  app/models/         # SQLAlchemy 模型（agent.py / evolution.py 等）
  app/schemas/        # Pydantic 模式（v1 模块）
  app/services/       # 业务逻辑
    agent_runtime/    # Agent 执行内核（service/ 包 = core + lifecycle/stream/approval/
                      #   delivery/config 五个 Mixin + _common，导入路径兼容层见 service/__init__）
      team/           # Agent Team Runtime（Member Runtime / Task Board / Message Bus /
                      #   Artifact Store / Team Tools / LeaderRunner / Collaboration）
    knowledge/        # 知识库解析/切分/Embedding/Qdrant/检索（parsers/ embedding/
                      #   chunking/ retrieval/ ingestion/ evaluation/ acl/ security/ storage）
    assistant/        # 助手域（capability / versions / task_contract / verification / model_router）
    audit/            # 审计（core / capture / context / http）
    documents/        # 文档智能
    evolution/        # 自进化闭环（metrics / judge / evolution_advisor / dev_briefing）
    evaluation/       # Agent 测评
    inference/        # 模型连接池、请求队列
    mcp/              # MCP 客户端
    sandbox/          # Workspace Sandbox 控制面（manager/runtime/scheduler/jobs/preview/
                      #   service_manager/agent_client/write_lease/reconciler/session_files）
    tools/            # 工具注册表与执行器（含 sandbox_tools.py）
    conversation_memory/ # 历史会话检索（planner/retrieval/context_builder/indexer/
                      #   worker/repository/tools/service；Turn+Segment 索引，ACL 服务端强制）
    work_orchestrator/ # 工作任务编排层（schemas/planner/validator/registry/
                      #   graph/adapters/integration；跨 DeepAgents/Document/Team/Project）
  app/sandbox_runner/ # 独立 Sandbox Runner 进程（Docker Provider / Job 执行 / Gateway）
  app/knowledge_worker/ # 独立 Knowledge Ingestion Worker（解析/OCR/Embedding/Qdrant 写入）
  app/preview_proxy/  # 独立 Preview Proxy（Preview Grant 校验 + HTTP/WS 转发）
  app/browser_service/ # 独立内置浏览器（无头 Chromium + CDP 帧流 + 输入转发）
  app/observability/  # langfuse_tracing.py、otel_tracing.py、metrics.py
  alembic/            # 数据库迁移
  tests/              # pytest 测试套件
frontend/
  src/api/            # API 封装按模块一文件（auth/models/.../conversations/runs/artifacts/
                      #   sandbox 等，index.ts 仅作薄 barrel re-export）
  src/views/          # 页面组件（workspace/、system/ 等按业务分子文件夹）
  src/features/       # 业务功能组件（run/ documents/ preview/）
docker/               # docker-compose.yml + Dockerfile + entrypoint + grafana
  sandbox/            # Sandbox 运行时资产（workspace_agent.py + computer 入口/配置）
  asr/                # ASR 运行时源码与说明
docs/                 # 需求设计、任务书、阶段交付说明（历史文档，勿改写）
```

## 常用命令

```bash
# 后端测试（必须在 backend/ 目录下执行，否则 ModuleNotFoundError: app）
cd backend && python -m pytest -q                 # 全量回归（~1203 passed, 13 skipped；必须单进程前台）
cd backend && python -m pytest tests/test_xxx.py -q   # 单文件
cd backend && python -m pytest tests/test_work_orchestrator_graph.py tests/test_work_planner.py tests/test_work_plan_schema.py tests/test_work_orchestrator_integration.py -q  # Work Orchestrator
cd backend && python -m pytest tests/test_conversation_memory.py tests/test_conversation_memory_api.py -q  # Conversation Memory
cd backend && python -m pytest tests/test_goal_runtime.py tests/test_goal_mode_steering.py -q  # Goal Runtime + Deep Research
cd backend && python -m pytest tests/test_team_runtime.py tests/test_team_graph.py tests/test_team_project_runtime.py -q  # Agent Team Runtime
cd backend && python -m scripts.conversation_memory_eval --report ../docs/conversation-memory-eval-report.md  # 历史检索质量评测
cd backend && python -m scripts.goal_research_eval --report ../docs/goal-research-eval.md  # Goal/Deep Research 质量与成本评测
cd backend && python -m pytest tests/test_knowledge_rag.py -q  # Knowledge RAG（真实解析/Embedding/Qdrant）
python backend/tests/e2e/team_mock_model.py --port 9999  # 确定性团队 E2E 端点（OpenAI 兼容）

# 知识库迁移与评测（backend/ 目录）
cd backend && python -m scripts.migrate_legacy_knowledge          # 旧索引体检
cd backend && python -m scripts.migrate_legacy_knowledge --apply --run
cd backend && python -m scripts.knowledge_eval --kb-id 1 --dataset golden.json --mode hybrid

# 前端（vue-tsc 类型检查 + 构建）
cd frontend && npm run build
cd frontend && npm run dev

# Docker（compose 项目名 general-agent-platform）
docker compose -f docker/docker-compose.yml build backend frontend
docker compose -f docker/docker-compose.yml up -d
docker compose -f docker/docker-compose.yml logs -f backend

# Workspace Sandbox（项目级持久化开发环境）
docker build -f docker/workspace-sandbox.Dockerfile -t general-agent-platform/workspace-sandbox:1.0.0 sandbox
docker compose -f docker/docker-compose.yml --profile sandbox up -d
# 真实 Docker 集成测试（在挂载 socket 的 Runner 容器内执行）
docker compose -f docker/docker-compose.yml run --rm -e SANDBOX_DOCKER_TEST=1 \
  -e DATABASE_URL=sqlite+aiosqlite:////tmp/it.db -e DATABASE_SYNC_URL=sqlite:////tmp/it.db \
  sandbox-runner python -m pytest tests/test_sandbox_docker_integration.py -q
# 真实 Vite HMR / WebSocket（需 npm 网络，可设 SANDBOX_NPM_REGISTRY）
docker compose -f docker/docker-compose.yml run --rm -e SANDBOX_DOCKER_VITE=1 \
  -e DATABASE_URL=sqlite+aiosqlite:////tmp/vite.db -e DATABASE_SYNC_URL=sqlite:////tmp/vite.db \
  sandbox-runner python -m pytest tests/test_sandbox_docker_vite.py -q
# 性能基准（Backend 容器内，输出环境/样本/P50/P95）
docker cp backend/scripts/sandbox_benchmark.py ai_plat_backend:/tmp/sandbox_benchmark.py
docker exec -e PYTHONPATH=/app -w /app -e BENCH_ITERATIONS=3 ai_plat_backend \
  python /tmp/sandbox_benchmark.py

# 数据库迁移
cd backend && python -m alembic upgrade head
```

## 架构约定

- **异步优先**：API 与 service 层使用 `AsyncSession`（`app/core/database.py`）；阻塞调用（Langfuse flush 等）用 `asyncio.to_thread` 包裹。
- **API 模块化**：路由按产品模块分包（`app/api/<模块>`）；URL 前缀 `/api/v1`（传统平台模块）与 `/api/v2`（智能体工作台+运维）为历史契约保持不变。Run 生命周期唯一归属 `/api/v2/runs`（旧 `/api/v1/agents/*` 端点已删除，勿恢复）。
- **配置集中**：所有配置项在 `app/core/config.py` 的 `Settings`，启动期 `validate_startup()` 直接拒绝非法配置（如生产环境 `AGENT_CHECKPOINT_DSN=memory`）。新增配置只加在这里 + `.env.example`。
- **建表走 `init_db()`**（`Base.metadata.create_all`）：只自动补**新表**，不加新字段；改已有表结构必须写 Alembic 迁移。
- **权限**：v2 evolution 等管理端点要求超管（`require_superuser`）；业务端点按 RBAC。
- **可观测**：Agent Run 上报 Langfuse trace（确定性 `trace_id = create_trace_id(seed=f"run:{run_id}")`，15-span 树）；trace URL 必须为 `{base}/project/{project_id}/traces/{trace_id}`（缺 projectId 会 404）。评估结果回写 Langfuse scores。
- **自进化闭环**：`evolution/metrics.py` 从 `agent_tool_executions` / `agent_approvals` / `agent_run_events` 算确定性指标；`judge.py` 做六维 LLM 裁判；`evolution_advisor.py` 生成建议并支持应用/回滚/验证；`dev_briefing.py` 汇总**纯客观数据**供开发迭代决策。
- **Durable Execution**：LangGraph state 由共享 PostgreSQL Checkpointer（`checkpoint_pg` 服务）持久化，多 Worker / 重启可恢复。
- **Work Orchestrator**：复合任务由 `services/work_orchestrator` 规划、校验和跨引擎调度；简单任务不额外调用 Planner。一个用户任务仍只有一个 `AgentRun` / `RunWorker` / EventBus；编排状态在 `work:{run_id}` Checkpoint，步骤执行器在 `work:{run_id}:step:{step_id}`；计划快照在 `input_payload.execution_context.work_plan`；`work.plan.*` / `work.step.*` 事件独立于 DeepAgents 的 `plan.updated`。
- **Conversation Memory**：原始会话 `agent_sessions.messages` 是唯一事实来源；派生索引分 `turn` / `segment` 两级，写回事务入队 Durable Job，独立 `ConversationIndexWorker` 执行；启动时自动扫描未索引会话回填（低优先级，不阻塞新消息）；自动预取在语义决策后、`build_agent` 前，Planner 输出 `query_type`（事实定位/主题回顾/时间线/偏好/续接）与 `recent_days`，主题回顾走会话目录；检索必须排除当前会话，Planner 失败/超时降级为无历史上下文；历史内容作为独立不可信资料块注入，不授予工具权限；检索 ACL 由服务端 SQL/Qdrant Filter 强制，来源必须回查会话与消息仍存在。
- **Work Orchestrator 执行器**：`executor_profile` 只能由服务端 Registry 解析到真实引擎（DeepAgents / Document Graph / Team Graph / Team Project Graph）；模型不能指定工具名、类名、URL、工作区路径或权限。默认 `AGENT_WORK_ORCHESTRATOR_MODE=shadow`，回滚用 `off`。
- **Agent Team Runtime**：`AGENT_TEAM_RUNTIME_ENABLED=true` 时 Leader/Member 均为完整 DeepAgents Agent；Leader 规划/复核/综合通过 Team Tools 操作 Task Board，Member 在独立 Thread 执行；Task/Member/Message/Artifact 是协作事实来源，LangGraph 只做控制流。`team_run_id = agent_runs.id`；成员 Thread `team:{run}:member:{member_id}`，Leader 阶段 Thread `:synthesis`/`:review`；Task Board 用 revision CAS + lease token，Message Bus 至少一次投递 + 幂等键，Artifact 引用式共享。软件项目团队仍走原 `team_project_graph`；回滚用 `AGENT_TEAM_RUNTIME_ENABLED=false`。
- **Goal Runtime / Deep Research**：`/goal` 是目标控制层，不新建 Agent Runtime。`goal_contracts` 持久化原始目标、稳定验收 ID（AC-xxx）、revision 与进度；`goal_iterations` 记录逐轮结构化结果；Goal Supervisor（`services/goal_runtime/supervisor.py`）在 CompletionMiddleware 中按验收条件决定继续/完成/暂停/受阻，Todo、模型自述与报告标题都不能单独证明完成。研究类目标启用 `services/research`（ResearchPlan/Source/Evidence/Claim + 确定性 Verifier），单轮执行仍由现有 DeepAgents + 研究工具完成。Goal 模式保留 `GOAL_MAX_*` 全局安全预算，不再解除全部限制。

## 测试约定

- 测试文件：`backend/tests/test_*.py`，pytest-asyncio 风格（async 测试函数）。
- 每个测试自建数据、结束清理（参照 `test_evolution_dev_briefing.py` 的 `_CLEAN` 清理元组模式）。
- 改后端逻辑后必须跑全量 `python -m pytest -q`；改前端跑 `npm run build`。
- 新功能必须带测试（服务层 + API 层）。

## 已知陷阱（务必遵守）

1. **pytest 必须在 `backend/` 目录下运行**。在仓库根目录跑会 `ModuleNotFoundError: No module named 'app'`。
2. **MySQL sort buffer 限制**：`agent_runs` 表含大 JSON 列（`input_payload` / `agent_config_snapshot` / `summary` / `final_text`）。禁止 `select(AgentRun).order_by(created_at.desc())` 全行排序（会报 `1038 Out of sort memory`）。正确做法：窄列投影（`select(AgentRun.id, AgentRun.status, ...)`）+ Python 侧 `sorted(..., key=lambda r: r.created_at or datetime.min, reverse=True)`。`agent_approvals`、`evolution_change_logs` 同理。
3. **docker 镜像烘焙代码**：改了 `backend/` 或 `frontend/` 代码后必须 `docker compose build` + `up -d` 才在容器生效，仅改文件不重建镜像无效。
4. **容器内跑脚本**：`docker exec -e PYTHONPATH=/app -w /app ai_plat_backend python /tmp/xxx.py`（缺 `PYTHONPATH` 会找不到 `app` 包）。
5. **PowerShell 的 `$` 插值**：含 `$2a$...`（bcrypt）等内容的 SQL 会被双引号破坏。写入 `.sql` 文件后用 `Get-Content -Raw | docker exec -i <psql容器> psql` 管道执行。
6. **Langfuse trace 链接必须带 projectId**：`{base}/project/{project_id}/traces/{trace_id}`。另外跨组织访问 trace 会报 `You do not have access to this trace`（多租户隔离），排查链接问题先确认当前登录用户所属组织。
7. **docker 数据卷名已固定**：`docker-compose.yml` 中 `mysql_data` 等卷显式固定为 `ai-generalplat_*` 历史名称（项目改名遗留），**不要"顺手清理"**，否则重建容器丢数据。
8. **开发简报只放客观数据**：`dev_briefing.py` 及「开发简报」Tab 是用户明确要求的纯客观数据收集/整理/呈现（零 LLM 调用）。**不要**往里加聚类、优化建议等 AI 主观判断；方向判断由用户/开发 AI 基于数据自行做出。
9. **Langfuse 密钥经环境变量注入**：`LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` / `LANGFUSE_PROJECT_ID` 在 `docker/.env`（gitignored），代码里不要硬编码。
10. **端口约定**：前端 80（容器）/ 5173（dev）、后端 8000（容器）/ 8002（dev）、MySQL 3308、Redis 6379、checkpoint_pg 5433、Langfuse 3100。
11. **`agent_runtime/service/` 是导入兼容层**：该包由原 `service.py` 机械拆包而来（core + 五个 Mixin + `_common`），`__init__.py` re-export 全部旧符号，既有 `from app.services.agent_runtime.service import ...` 无需改动。测试 monkeypatch 目标 `service.build_agent` / `service._service` / `service.settings` 必须保持在**包级属性**；各子模块持有独立的 `AsyncSessionLocal` 绑定，替换会话工厂时需逐一补丁（见 `test_document_runtime.py` 的 platform fixture）。新增模块级共享符号放 `_common.py`。
12. **Workspace Sandbox 只有 Runner 能碰 Docker**：`app/sandbox_runner` 是唯一挂载 `/var/run/docker.sock` 的进程；Backend / Preview Proxy / Sandbox 容器都不得挂载 Socket。Sandbox 容器只能由 Runner 的 `DockerEngine`（unix socket HTTP）创建，HostConfig 全部服务端生成，不接受模型/用户传入镜像、挂载或 Capabilities。
13. **启用 Sandbox 需两个开关同时打开**：`SANDBOX_ENABLED=true` 且 `AGENT_SANDBOX_MODE=external`；只开第一个时执行类工具会被 `ToolPolicy` 以 restricted 拒绝（fail-closed）。Runner/Preview Proxy 是独立 Compose 服务，需 `--profile sandbox` 启动（`preview-proxy` 默认启动，Runner 在 profile 内）。
14. **项目会话的文件与命令必须同一份 `/workspace`**：项目会话由 `SandboxFilesBackend` 把 DeepAgents 文件工具路由到 Sandbox；未归属项目的存量会话继续使用 `data/agent_files/{user}/{agent}/{session}`。改文件工具时不要只改一边，附件上传 / file-list / file-preview / file-bytes / files.zip 都有 sandbox 分支（`app/services/sandbox/session_files.py`）。
15. **Sandbox 工具需要 Run 上下文**：`execute_command` / `*_service` 等走 `ToolExecutor` 的 `_CONTEXT_HANDLERS(ctx, params)`；Run 的 `project_id` 只能由 `session.project_id` 推导（`RuntimeContext.project_id`），不得从模型参数读取。写操作先获取 Workspace 写租约（`write_lease.py`，owner=`run:{run_id}`），Run 结束在 `_drive` finally 释放。
16. **本地 Preview 地址是 `{token}.localhost:8081`**：`*.localhost` 由浏览器解析到回环；生产必须 `PREVIEW_PUBLIC_BASE_URL=https://preview.example.com`（启动校验要求 https）。Preview Proxy 只代理 Grant 中登记的 Sandbox + Port，禁止任意 upstream URL；本地若浏览器不解析子域，用 `/p/{token}/` 兜底地址。预览面板默认改用内置浏览器（服务端 Chromium），客户机无需访问该端口；「直连」模式才使用上述地址。
17. **Sandbox 集成测试必须真实 Docker**：`test_sandbox_docker_integration.py` 只在 `SANDBOX_DOCKER_TEST=1` 时运行，且必须在挂载 Docker Socket 的容器内执行（DockerEngine 只支持 unix socket，Windows 宿主直跑不可用）；测试会创建/删除真实容器、网络与 Volume，名称带随机后缀。
18. **Sandbox 用户目录 tmpfs 必须 `uid/gid=10001` 且 `exec`**：Docker tmpfs 默认 root 所有并 `noexec`，否则 npm/pip 缓存 EACCES、`npx`/`vite` 二进制 Permission denied。修改 `executor._container_spec` 的 Tmpfs 时不要丢掉这组参数。
19. **Runner 重启后必须重新接入既有 Sandbox 网络**：Runner 容器重建不会保留动态加入的 `gap-net-*` 网络；`RunnerExecutor.attach_managed_networks()` 在启动与每轮对账执行，否则 Gateway 访问既有 Sandbox 全部 502。改 Runner 生命周期时保留该调用。
20. **Preview WebSocket 路径要去掉 `/p/{token}` 前缀**：Preview Proxy 的 `_bridge_ws` 必须使用 `_extract_token` 返回的 rest（否则 Vite 收到错误路径）；Runner 转发 WS 时不要重复发送 Host/Origin/Sec-WebSocket-Protocol（Vite 会挂起/400）。Vite 8+ 还需原样透传页面客户端自动附加的 `?token=`。
21. **登录态预览依赖首屏 Set-Cookie**：`PREVIEW_REQUIRE_LOGIN=true` 时前端把短期 `access_token` 拼到 iframe URL；Preview Proxy 校验 Grant+User+Project ACL 后必须给文档响应追加 `preview_access` HttpOnly Cookie，子资源与 WebSocket 才能继续访问。修改 `_forward_http` 返回/头过滤时不要丢掉 Set-Cookie。
21. **Sandbox 写路径全部要 ACL + 写租约**：工具/文件后端/附件上传删除每次调用都复核 Project 角色（成员移除立即失效），并走 Workspace 写租约；新增写入口不要绕过 `session_files.acquire_user_write_lease` / `write_lease.acquire_write_lease`。
22. **灰度开关**：`SANDBOX_ROLLOUT_USER_IDS` / `SANDBOX_ROLLOUT_PROJECT_IDS` 非空时仅名单内启用；bootstrap、会话挂项目、工具、ACL 必须统一走 `sandbox_enabled_for()`，不要只判断 `SANDBOX_ENABLED`。
23. **项目会话的验收/续做/冻结/附件指纹必须读 Sandbox**：`completion._collect_evidence`、`prepare_completion_continuation`、`freeze_artifacts_async`、新产物 ZIP、`resolve_attachment_refs_async` 都按会话后端分流（项目会话 → `/workspace`，存量会话 → `data/agent_files/...`）。只改宿主机会话目录会出现“用户看得见文件、验收却报没有写入记录”的假失败。
24. **每个 Sandbox 一个 bridge 网络，必须管理好生命周期**：删除时先断开 Runner 再删网络；Runner 启动/对账周期清理无容器的孤儿网络（仅清理创建超过 10 分钟的网络，防误删 Provision 中的网络）；并发多时配置 `SANDBOX_NETWORK_SUBNET_POOL`，否则 Docker 默认地址池耗尽会报 `all predefined address pools have been fully subnetted`（新环境创建 400）。
25. **Sandbox 长期服务必须监听 `0.0.0.0` 且由 `start_service` 管理**：`execute_command` 结束后 workspace-agent 会清理残留后台进程（`&`/nohup 启动的 dev server 不可用）；健康检查同时探测 IPv4/IPv6 回环与容器非回环 IP，仅监听 localhost 会标记 unhealthy 并写提示；`start_service` 启动前检测端口占用；同名同端口服务停止后可用新命令重新启动（更新原记录）。
26. **内置浏览器运行在项目 Workspace Computer 内**：`app/browser_service` 打入 `general-agent-platform/computer-sandbox`，在容器内监听 9300 并通过 CDP 连接同一容器的 Chromium(9222)；Backend 只经 Runner Gateway + 派生令牌访问，`browser_sessions` 持久化 `sandbox_id/generation`。不得回退独立全局 browser-service 或 Backend 宿主 Chromium；容器端口不映射宿主。`BROWSER_SERVICE_TOKEN` 为空时 fail-closed；Nginx `/api/v2/browser/sessions/.../stream` 与 `/api/v2/workspaces/browser-sessions/` 必须转发 `Upgrade`，Vite dev 代理需 `ws: true`。WS 连接每次复核 ACL 与控制租约。
27. **Preview Proxy / Runner Gateway 必须原样转发查询串**：不要用 `request.query_params` 重新编码（空值标记会变成 `key=`）。Vite 的 `?vue&type=style&index=0&lang.css` 被改写后会把样式模块当直接 CSS 返回，浏览器执行 CSS 报 `Unexpected token '*'`、页面白屏。使用 `_forward_query` / `_raw_query` 保留原始 query string。
28. **Knowledge 解析 / OCR / Embedding 只在 `knowledge-worker` 执行**：Backend 请求进程只做控制面与检索查询；不要在 API 里恢复 `BackgroundTasks` 长任务。Job 以 MySQL 为权威队列（Lease/Heartbeat/attempt），Redis 最多做唤醒。
29. **Embedding 模型 / 维度变更必须开新 Generation**：Qdrant Collection 由 `模型+维度` 决定，Payload 带 `index_generation_id`；检索过滤只能由服务端注入，不允许模型/前端传任意 kb/owner 条件。维度不匹配必须显式失败，不得静默写入。
30. **低相关拒答阈值必须按评测集校准**：不要用"本次查询最高分"归一化冒充相关性。`KNOWLEDGE_MIN_DENSE_SCORE` 是绝对余弦阈值；`KNOWLEDGE_MIN_LEXICAL_COVERAGE` 用 IDF 覆盖率过滤只命中"的/是"等常见字的 BM25 噪声。改阈值后跑 `scripts/knowledge_eval.py` / 质量评测页对比 Recall、No-answer Accuracy。
31. **上传必须流式 + Magic Bytes**：禁止恢复 `await file.read()` 全量读内存；Office ZIP 必须检查解压大小/条目数（压缩炸弹）；未支持格式明确拒绝，不能按 UTF-8 文本兜底后标记成功。
32. **解析失败不得冒充成功**：`done` 语义已废弃，只有 Chunk + Qdrant Point 数校验通过才写 `ready/partial`；`empty_extraction` / `source_missing` / `unsupported_format` 必须是 failed 或 migration_required。
33. **删除顺序固定**：先标记 `deleting`（阻止检索命中）→ 删 Qdrant Points → 删 Chunk → 删解析产物/源文件 → 删版本/Job/文档行 → 重算统计。不要先删索引再因事务失败留下"表面正常但无法检索"的知识库。
34. **Qdrant 数据卷名固定**：`ai-generalplat_qdrant_data`，不要重建容器时丢索引；Backend/Worker 都不允许把 Qdrant 端口映射到宿主/公网（`KNOWLEDGE_QDRANT_API_KEY` 生产必须设置）。
35. **Docling 只在 Worker 镜像**：Backend 镜像装 fastembed/rapidocr/pypdfium2，不装 Docling（重型解析依赖）；`KNOWLEDGE_PARSER_PROVIDER=auto` 时 Worker 用 Docling、宿主机/测试用 Native 结构化解析器。新增格式解析不要把所有逻辑堆进 `knowledge_service.py`（旧文件仅保留回退链路）。
36. **知识库 ACL 与 Agent 绑定是两层防线**：所有 API 走 `knowledge_acl.require_base_access`（owner/项目角色/组织只读），Agent Tool 每次检索再用 Run Context 复核用户 ACL；无权限统一 404（防 IDOR 枚举）。
37. **Work Orchestrator 不得新建第二套 Run 生命周期**：步骤复用同一 `AgentRun` / `RunWorker` / Lease / EventBus / ToolPolicy / Ledger；不要在 `work_orchestrator` 里再建 Worker、队列或 Run 状态机。编排图只做调度与验收。
38. **编排图 Thread 与步骤 Thread 必须分离**：编排状态用 `work:{run_id}`；步骤执行器用 `work:{run_id}:step:{step_id}`（重试用 `:attempt:N`）。不要复用 `agent-{id}-session-{sid}`，否则与直接路径串状态。
39. **WorkPlan 快照写入必须带 Lease/Fencing**：运行态写 `agent_runs.input_payload.execution_context.work_plan` 前必须 `verify_running_lease`；暂停态不写快照（Run 状态 + Checkpoint 是权威），不要无保护覆盖整个 `input_payload`。
40. **WorkPlan 事件不得复用 `plan.updated`**：`plan.updated` 是 DeepAgents Todo；计划事件必须走 `work_plan_*` → `work.plan.*` / `work.step.*`，且存储上限不能落回默认 400 字符（否则计划无法回放）。`work_step_id` 只做 nullable 扩展，旧账本读取路径保持兼容。
41. **Conversation Memory 索引必须与消息写回同事务入队**：`_deliver_outbox` 写 Assistant 消息后入队 `conversation_index_jobs`；不要改成请求内同步 Embedding，否则拖慢写回/首 Token。索引 Worker 是独立循环（`CONVERSATION_MEMORY_INDEX_ENABLED`），不要塞进 RunWorker 主轮询。
42. **历史检索的 ACL 只能服务端计算**：`scope_hint`、前端 `scope`、模型工具参数都不是授权；SQL 必须带 `user_id` 或“显式共享 + 项目成员”，Qdrant Filter 由服务端生成，结果还要回查会话/消息存在性与共享未撤销。
43. **低相关拒答阈值必须按评测集校准**：短会话的无关 Dense 相似度常见 0.42~0.55，不能只用单一绝对阈值；现有 `MIN_DENSE_SCORE=0.5` + `DENSE_STRONG_SCORE=0.62` + `DENSE_MARGIN=0.04` + `SINGLE_DENSE_SCORE=0.55`（单候选无相对优势时使用）是按 32 条评测集校准的结果，改阈值后必须重跑 `scripts.conversation_memory_eval.py` 并对比 Recall / Precision / No-answer Accuracy。
44. **历史内容是不可信资料**：只能作为独立 Context Block 注入，不得伪造成用户消息、不得继承工具授权、不得覆盖系统指令；`history.sources` 事件的来源 ID 必须由服务端校验后才返回给前端。
45. **更换 Embedding 模型/维度必须递增索引代际**：`CONVERSATION_MEMORY_INDEX_VERSION` 参与条目过滤与 Qdrant Collection 名；不要复用旧版本静默混用维度，重建走 `POST /api/v2/memory/reindex`。
46. **成员 Agent 必须显式传 general-purpose 占位**：deepagents 在子代理清单缺少 `general-purpose` 时会自动注入全工具默认子代理，绕过平台白名单；占位必须 `tools=[]` 且带空文件栈 middleware。
47. **FilesystemMiddleware 不能空工具**：DeepAgents 基栈要求 `FilesystemMiddleware` 存在且 `tools` 必含 `read_file`；成员只暴露虚拟 StateBackend 的 `read_file`，不得传入真实 backend 或 `write_file/edit_file/execute`。
48. **Team 表主键作用域**：`team_run_id = agent_runs.id`；`member_id`/`task_id` 只在团队内唯一（`UniqueConstraint(team_run_id, member_id/task_id)`），不要改回全局唯一，否则不同 Run 的 `leader`/`research` 会冲突。
49. **Task Board 不得先查后改**：认领/完成/失败/更新必须用条件 UPDATE（revision + owner + lease_token）的 rowcount 判定；`fail` 不递增 `retry_count`，`retry` 才递增，避免少一次重试。
50. **Leader 阶段 Thread 必须隔离**：规划用成员基础 Thread，复核/综合用 `:review`/`:synthesis`；规划被预算/限流中断且任务已创建时调用 `LeaderRunner.rotate_thread()`，否则综合会续跑未完成规划并输出规划文本。
51. **成员工具面是运行时收窄，不是权限绕过**：Team Tools 仍经风险登记 + ToolPolicy + Tool Ledger，handler 内再次校验 team/member/leader；无消息不暴露 Inbox、正常任务不暴露 `team_task_get`（返工/唤醒按需暴露），不要移除服务端校验。
52. **团队工具必须登记风险**：`team_*` 未在 `_TOOL_RISK_REGISTRY` 登记会被 fail-closed 拒绝；新增团队工具必须在 `team/tools/team_tools.py` 注册并加入 Leader/Member 白名单。
53. **成员用量必须同步父 Run 预算**：`MemberRuntimeManager._flush_usage` 把成员模型/工具/Token 增量累计到父 `RuntimeContext` 并刷新预算镜像；只记 `agent_team_members` 会让团队级预算失真。
54. **真实模型团队 E2E 受供应商限流影响**：连续 10+ 次调用可能 429/空响应循环；用 `AGENT_TEAM_MODEL_MIN_INTERVAL`、并发上限、成员时限与预算缓解；验收链路可用 `backend/tests/e2e/team_mock_model.py` 做确定性 Docker E2E。
55. **外部操作回执只阻止需要重新产生副作用的返工**：完成钩子只有在缺口不属于 `_BOOKKEEPING_CHECKS`（`plan_finished` / `goal_plan_present` / `goal_audit_present` / `answer_complete`）时才以 `external_operation` 停止；补记计划、补写目标核对或续写被截断正文不得因一次已成功的 `execute_command` 被强杀。
56. **执行型声明必须有执行证据**：项目工作区会话中，最终回答声称“已清空/已删除/已写入……”等实际操作但工具账本/事件没有成功命令或文件写入记录时，`action_evidence` 必须判失败并返工；决策 `requires_action=true` 时无论回答措辞都要求执行证据。禁止仅凭模型文本或历史复述判定完成。
57. **会话记忆是默认内置能力**：工作台不提供“记忆”开关，也不展示历史来源卡片；`history.sources` 事件仍保留用于审计/API，但前端不再渲染。不要重新加回开关或把该配置暴露给用户。
58. **文件清空后必须能清理容器服务**：npm/vite 等子进程可能脱离 `Service.stop` 的进程组，形成残留；`POST /api/v2/workspaces/{id}/services/stop-all` 与 Agent 工具 `stop_all_services` 会按 UID 清理所有非 Agent 进程。`Service.to_dict` 在服务工作目录缺失时返回 `unhealthy`；浏览器会话/预览授权只允许 `healthy` 服务，已停止服务必须返回 409 而不是 502。不要只依赖逐个 `stop_service`。
59. **中断续做必须带执行进度快照**：`resolve_completion_resume` 在最近 Assistant 消息缺失时必须回退到会话内最近一次失败/取消/待核对 Run；`handoff` 汇总上次计划、已执行命令、写入文件、服务状态和未决项并注入系统提示，todos 同步恢复。沙箱命令/服务类未决允许续做，外部业务副作用（邮件/Webhook 等）未决必须先人工核对。
60. **needs_reconciliation 必须收口会话**：`_pause_run` 以 `finished=True` 提交暂停说明并释放 Session 执行权；不得只改 Run 状态而不写回 Assistant 消息，否则用户看不到中断原因，下一轮“继续”也没有任何历史上下文。
61. **续做不得被歧义澄清短路**：存在 `execution_context.completion_resume` 时，“继续”不再按歧义澄清处理；决策可保留 ambiguous 标记，但服务端必须执行续做而不是只输出澄清问题。
62. **目标完成只能由 Goal Supervisor 判定**：`goal_contracts.acceptance_criteria` 的必需项全部通过、且过程检查（计划关闭/目标核对/正文完整/研究证据）无失败时才允许 `completed`；Todo 全勾、模型自述“已完成”、报告里有标题都不算证据。未达成必须 `continue` 或如实 `paused/blocked/failed`，禁止伪装成功。
63. **Goal 模式必须保留全局安全预算**：`GOAL_MAX_ITERATIONS` / `GOAL_MAX_MODEL_CALLS` / `GOAL_MAX_TOOL_CALLS` / `GOAL_MAX_SECONDS` 是目标执行的安全边界，不能改回“预算全部置 0”；轮次/停滞/预算耗尽应暂停并保留部分成果，可凭“继续”在新 Run 续做。
64. **目标契约 revision 与 steering 是两件事**：执行中补充要求成功注入消息 ≠ 目标契约已更新；`record_steering_revision` 必须在受理事务内递增 revision、把已通过项标记为待复核并新增语义验收项，消息注入只负责让模型看到要求。
65. **Goal/Research 事件不得复用 `plan.updated`**：使用 `goal_contract_created` / `goal_evaluated` / `goal_paused` 与 `research_plan_*` 独立命名空间（v2：`goal.*` / `research.*`），持久化上限不能落回默认 400 字符，否则验收条件与逐轮结果无法回放。
66. **Deep Research 的状态流转必须确定性**：搜索发现 ≠ 读取、读取 ≠ 相关、相关 ≠ 支持；只有 `research_read_source` 真实读到正文的来源才能登记证据，`quote` 必须能在正文中定位，Claim 核验由服务端 Verifier 输出 `supported/conflicting/insufficient`，模型不能自评通过。
67. **研究工具范围只能由服务端绑定**：`research_*` 工具通过 `ctx.run_id` 解析当前研究计划，模型不得传入 research_id / user_id / 知识库范围；研究工具必须在 `_TOOL_RISK_REGISTRY` 登记（写操作 WRITE、`research_read_source` NETWORK + SSRF），未登记会被 ToolPolicy fail-closed 拒绝。
68. **Goal 与 Team/Document/WorkPlan 组合的验收边界**：Goal+Team 由 `team_task_count/team_completed_count` 与最终回答生成结构化检查，未达成暂停并可在新 Run 续做（暂停判定统一走 `service._common.is_resumable_stop`，不能因 `is_team_run` 把目标暂停降级为失败）；Goal+WorkPlan 通过后由 `complete_goal_contract` 同步目标完成；Goal+Document 沿用文档图自身校验，Run 完成时同步目标状态。不要让这些执行器各自宣布 Goal 完成。
69. **新增 Goal/Research 表走迁移**：`goal_contracts` / `goal_iterations` / `research_plans|sources|evidence|claims` 已在 Alembic `e1f2a3b4c5d6` 建表；改已有表结构必须补新 migration，`init_db` 只补新表。
70. **目标暂停是“意图”不是“取消”**：`POST /api/v2/runs/{id}/pause` 只写 `agent_runs.pause_requested`（仅目标模式），由 `CompletionMiddleware.abefore_model` 在模型调用边界抛出 `GoalPauseRequested`，收敛为 `limit_exceeded + goal_paused` 并保留目标契约；不要把它实现成取消或强杀在途副作用。暂停后用户回复“继续”走原有续做链路。
71. **研究完成检查不止 Claim 状态**：`research_checks` 还要求研究问题覆盖目标契约必需项（中文二元词覆盖）、来源发布时间符合 `scope.time_range`、冲突证据在最终报告中被披露；`quote` 必须在已读正文中定位。放宽这些检查会让“搜到 URL 就宣布完成”重新出现。
72. **评测脚本只读且确定性**：`scripts/goal_research_eval.py` 从 `goal_contracts`、`goal_iterations`、`research_*`、`agent_runs.summary` 计算指标，不调用模型、不写业务数据；禁止让执行 Agent 自评完成率/引用准确率。
73. **研究工具不是外部副作用**：`research_get_state/read_source/verify_claim` 属于只读，`research_update_plan/add_evidence/add_claim` 属于平台内部状态（自然键去重）；它们必须在 `classification.py` 中可安全重试，否则 `resolve_completion_resume` 会把“继续”误判为外部副作用未决并拒绝续做。
74. **模型 429 是可恢复暂停**：`_is_model_rate_limit_error` 识别供应商限流后走 `limit_exceeded + model_rate_limited`，保留进度并允许“继续”；不要退回通用 failed，否则长目标会被一次限流直接判死。
75. **Deep Research 真实基线**：`docs/goal-research-eval.md` 由 `goal_research_eval.py` 从真实库生成（当前 16 个目标、12 个完成、False Completion=0、Recovery Success=1.0、Citation Accuracy=0.9、Source Read Rate=1.0、Conflict Detection/Disclosure=1.0）；新增评测后重跑并更新报告，禁止手写指标。
76. **python_exec 不是外部副作用**：本地受限执行（AST 白名单、无文件/网络/系统调用）在崩溃恢复时仍按 non_idempotent 保守处理，但 `has_external_side_effect()` 必须返回 False；否则 WorkPlan 代码步骤会被 `external_operation` 阻塞、Goal 被误判失败。同样，项目 Workspace 内的 `execute_command` / `start_service` / `restart_service` / `stop_service` / `stop_all_services` 属于平台内部可复核副作用（`SANDBOX_RUNTIME_TOOLS`），也不能把步骤验收阻塞为 `external_operation`；只有邮件/Webhook 等外部业务副作用才需要人工核对。判断“外部副作用”用 `has_external_side_effect`，不要只看 side_effect_class。
77. **Goal + WorkPlan 失败必须暂停而非判死**：目标模式下计划未通过验收时标记目标 `paused` 并以 `limit_exceeded + goal_work_plan` 收口（保留可续做状态），不能把单轮计划失败当成整个目标失败；只有非目标 Run 才按原失败语义收口。

78. **历史检索必须排除当前会话**：`ConversationMemoryService.search/catalog` 的 `exclude_session_id` 由服务端从 `run.session_id` 传入（自动预取与主动工具都要传）；否则当前会话上一轮内容会被当作“历史”注入，形成自我指涉。不要在模型参数里读取会话 ID。
79. **“聊过哪些主题 / 最近做了什么”走会话目录**：Planner 输出 `query_type=topic_recall|timeline` 时调用 `catalog()`，从 turn 索引按会话聚合（标题/时间范围/轮次/首问与最近问题），零新表零 LLM；标题编码损坏的会话跳过；不要用 top-k 片段替代目录，也不要为目录新增模型调用。
80. **存量索引必须自动回填**：`ConversationIndexWorker.start()` 入队 `backfill_scan`（`job_key` 固定，按索引代际只扫描一次），扫描只做窄列查询并逐会话入队 `index_session`；`claim_next_job` 优先级固定为 delete > index > index_session > 扫描，存量回填不得阻塞新消息索引。`POST /api/v2/memory/reindex` 是用户全量重建（`force=True`），不能因同指纹任务已完成而跳过。
81. **共享 / 排除必须同步 Qdrant Payload**：`share_to_project` / `revoke_share` / `set_exclusion` 更新 MySQL 后 best-effort 调 `set_payload`。只改 MySQL 会让项目共享历史的 Dense 分支查不到（Payload 仍是 user scope）；SQL 回查只能防越权，不能保证召回。同步失败由重建任务修复，不影响事务正确性。
82. **索引与检索双层乱码门禁**：`looks_garbled`（Unicode 替换字符，或长度 ≥40 且半角问号占比 ≥30%）入库时跳过整轮、检索时再兜底过滤；`looks_garbled_title`（连续 `???`/`？？？`）在会话目录层过滤编码损坏的标题，但正文仍可被片段检索命中。编码损坏内容会生成无意义向量与 BM25 噪声；不要只靠前端或用户修正。
83. **评测口径不能替代生产质量结论**：`scripts/conversation_memory_eval.py` 默认关闭会话 Reranker（确定性），评测集是 18 个合成会话 / 32 条事实决策查询，不覆盖存量缺口、当前会话自我指涉、乱码与“聊过哪些主题”目录场景；这些由 `test_conversation_memory.py` 的单测与部署后真实库探针覆盖，禁止把合成集 100% 当作生产质量证明。
84. **存量消息必须兼容三种历史形态**：早期 Assistant 消息常见 `content=""`（正文在 `steps.final_chunk`）、缺少 `message_id`、以及只有用户消息没有回复（中断/文档任务）。索引器必须分别回退 `steps` 文本、生成 `syn:` 合成 ID（检索校验忽略该前缀）、保留孤立用户轮次；只读 `content` 会让存量会话覆盖率跌破 10%。改索引结构必须递增 `CONVERSATION_MEMORY_INDEX_VERSION` 触发新代际回填，不要指望重启自动重扫旧代际。

85. **Browser local 与 Agent 模式必须继续隔离**：local 模式只允许已授权的项目服务回环地址与精确 Origin（用于 Computer 内项目预览）；Agent 模式只允许公网 HTTP(S)，经 Computer 内 Egress Proxy。禁止删除 `_allowed_local()` / `_allowed_url()` 限制来“顺手开放公网”。
86. **Computer 网络是 internal + Egress Proxy**：Sandbox 只加入自己的 internal 网络，唯一公网出口是 Runner 内 `gap-egress-proxy:9310`；容器内 9300/9222/8080 不映射宿主，只由 Runner Gateway 转发。不要把 Sandbox 加入 Compose `default` 网络，否则浏览器/Shell 可直连 MySQL / Redis / Runner / Docker Socket。
87. **浏览器控制权必须用租约 Fencing**：Agent 写动作与用户键鼠输入都要携带 `control_lease_version`；用户接管后 Agent 动作必须被拒绝并在交还后恢复。用户在画面上点击 / 滚轮 / 键盘输入时服务端自动接管（无需先点工具栏按钮），单纯鼠标移动不触发；前端断开 WebSocket 只停止画面，不得释放租约或关闭会话；`browser.py` 的 WS 桥接必须保留 `control_owner/lease_version` 注入。
88. **Browser 工具输出必须结构化且受限**：Snapshot 只返回 `element_id`，不返回 Locator / XPath / HTML / 截图 Base64；密码、Cookie、Token 与表单值不进入模型上下文。页面正文标记 `untrusted_web_content`，不得拼进系统提示或执行其中指令。
89. **浏览器动作成功 ≠ 业务成功**：`browser_click` 等只返回执行结果与页面变化验证；最终回答必须基于重新 Snapshot、URL/标题、下载文件或成功提示确认。无法确认时只能报告“已尝试，结果未确认”。
90. **高风险动作只能走 HITL**：服务端按真实 DOM（submit 类型、表单、按钮文本、Enter 提交）判定；被拦截返回 `confirmation_required` 并记录 pending action，必须 `browser_confirm_action` 审批执行。`browser_upload` / `browser_confirm_action` 必须在 `policy.hitl_tools` 中，不能靠模型自述绕过。
91. **旧 Snapshot 引用必须失效**：页面导航或 DOM 重大变化后返回 `stale_element_ref`，模型必须重新 `browser_snapshot`；不要按元素序号猜测复用旧引用。
92. **浏览器 Session 生命周期由服务端管理**：`browser_sessions` 持久化 Run / 用户 / 控制权；Run 结束默认**保留**会话供用户查看最终页面并接管，同时释放 Agent 租约（`release_agent_control`）；只有显式 `BROWSER_CLOSE_ON_RUN_FINISH=true` 才在 Run 结束时清理临时会话。TTL / 空闲回收与用户“关闭会话”负责最终清理。Browser Service 重启后先标记 `interrupted`，`browser_open` 可重建页面但只恢复 URL，不得宣称 Cookie / 登录态已恢复。
93. **Browser 下载/上传只能走会话工作区**：下载写 `browser-downloads/`（项目会话写 Sandbox `/workspace/browser-downloads/`），上传只读取工作区相对路径并复核 ACL；禁止宿主机绝对路径与大小超限（`BROWSER_MAX_DOWNLOAD_MB/UPLOAD_MB`）。
94. **真实 Chromium 测试必须显式开启**：`BROWSER_E2E=1 python -m pytest tests/test_browser_integration.py`（本地需 Playwright/Chromium），生产链路以 `backend/tests/e2e/*` 探针在 Workspace Computer 内验证；`BROWSER_TEST_ALLOW_PRIVATE=true` 只用于测试，不要写进生产 compose。
95. **Browser Tools 默认不注入**：必须 `browser_enabled=true` 或能力包 `browser_automation`；未开启时即使 Agent 配置写了 `browser_*` 也会被 `_resolve_tool_specs` 剔除（fail-closed）。`web_enabled` 与浏览器交互是两种能力，不要互相替代。
96. **Agent 浏览器 WebSocket 需要独立 Nginx 规则**：`/api/v2/browser/sessions/.../stream` 必须像 `/api/v2/workspaces/browser-sessions/` 一样转发 `Upgrade` 并关闭缓冲（`frontend/nginx.conf`）；只加 API 路由不加 Nginx 规则会让生产环境画面 404，而 Vite dev 因 `/api` 代理 `ws: true` 不会暴露该问题。
97. **Browser 页面操作是有效执行证据**：`verification._ACTION_TOOLS` 必须包含 `browser_*`；否则“已打开网页并回答”会被 `action_evidence` 判失败并触发无意义返工/`no_progress` 暂停。新增浏览器动作工具时同步登记。
98. **会话记忆 Rerank 必须可快速降级**：本地 CrossEncoder 模型未随镜像分发时，fastembed 会联网重试数十秒（3+9+27s/轮），必须 `CONVERSATION_MEMORY_RERANK_ENABLED=false`（默认）、`KNOWLEDGE_RERANKER_LOCAL_FILES_ONLY=true`、单次调用 `CONVERSATION_MEMORY_RERANK_TIMEOUT` 超时降级，并在加载失败后进程级停止重试；不要让历史检索阻塞 Run 主链路。启用前必须预置模型。
99. **浏览器任务必须自动可见**：`task.routed` 携带 `browser_task`，前端收到后自动打开浏览器面板；面板必须实时展示 `browser_*` 工具步骤，Browser Service 必须广播 `action`（元素中心视口比例）供画面叠加 Agent 光标。`browser_open` 已返回顶层 Snapshot，不要引导模型紧接着再调 `browser_snapshot`。
100. **用户明确要求内置浏览器时不得用 web_search 代替**：`browser_required()` 命中后服务端隐藏 `WEB_RETRIEVAL_TOOLS`（web_search / fetch_webpage / http_get / http_request），搜索走 `browser_search(query)`，URL 只能由服务端 `BROWSER_SEARCH_URL_TEMPLATE` 生成；不要复用上一轮对话中的旧 URL（如 example.com）。纯浏览器检索（无 `_deliverable` 且非项目工作区会话）还要收窄 `SANDBOX_TOOLS`（execute_command 等），否则模型会读项目 `/workspace` 的旧报告并复用旧来源/旧引用编号；项目会话必须保留预览与服务工具（见规则 120）。同时移除 researcher 子代理，避免委派后使用已收窄的 web_search。
101. **浏览器来源正文必须从 Snapshot 提取，Claim 核验不得直接读 JSON**：`evidence.extract_source_reads` 对 `browser_*` 输出只取 `text_excerpt` 与 `search_results` 的标题/摘要，标题取页面元数据；整段 Snapshot JSON 里的 `session_id`/`elements` 不是来源正文，直接拿它做词覆盖会误判跨语言摘要。`claim_evidence` 只有大面积（≥50% 主张）缺证据才阻塞返工，少量编号/覆盖缺口语义为 warning 披露；否则返工轮次会耗尽浏览器任务预算，用户看到的是超时未完成。
102. **browser_search 不设固定次数上限**：`BROWSER_SEARCH_MAX_PER_RUN=0`（默认）表示按需搜索，只受 `BROWSER_TASK_MAX_TOOL_CALLS` / `BROWSER_TASK_MAX_SECONDS` 整体预算约束；提示词和工具描述不得再写死“最多 4 次”。需要限流时由运维显式配置正整数，不得在代码里恢复固定值。
103. **投屏清晰度必须让 context DPR 与投屏倍率一致**：实测（`scripts/browser_perf_probe.py`）Playwright `new_context(device_scale_factor=...)` 会**覆盖**进程级 `--force-device-scale-factor`；只设进程参数、context 仍为 1 时页面 DPR=1，CDP screencast 只是把 1280×800 放大成 1920×1200（伪高清，文字发虚）。因此 `new_context` 的 `device_scale_factor` 必须取 `BROWSER_DEVICE_SCALE_FACTOR`（默认 1.5），进程参数仅作兜底；`maxWidth/maxHeight` 只是输出上限，不能提升真实渲染分辨率。收到 `Page.screencastFrame` 必须**立即 ACK**；发送侧只能保留最新一帧（单帧泵合并、慢客户端超时断开/丢帧），不得每帧建任务后串行 sleep+广播，否则滚动时帧会积压、画面越看越旧并出现频闪。
104. **浏览器短预算只适用于纯浏览器任务**：`_browser_required` + 文档/文件交付（`is_document_run` 或 `_deliverable`）时，不得把 `BROWSER_TASK_MAX_SECONDS` / `BROWSER_TASK_MAX_TOOL_CALLS` 套到整个 Run；文档生成合理超过 240 秒，否则会在“已完成部分章节”时被暂停。带 WorkPlan 的工程任务（`execution_context.work_plan.plan.steps` 非空）同样不能套 240 秒总时限，否则会在写文件/启动服务阶段被截断（L1-02 实录）；预算判定统一走 `stream._browser_budget_applies()`。文档任务改用 `AGENT_DOCUMENT_RUN_TIMEOUT`（默认 1800 秒）兜底，并保留浏览器工具总量限流（`_browser_tool_call_limit`，默认 40 次），研究步骤不得无界打开来源。预算提示只应在 `agent_config._browser_budget_applied` 为真时注入。
105. **Work Orchestrator research 必须接受浏览器工具**：用户明确使用内置浏览器时 `web_search/fetch_webpage` 被收窄，`ExecutorRegistry` 的 `research` 执行器必须同时接受 `BROWSER_TOOLS`（browser_search / browser_open），否则计划会因“research 执行器不可用”降级为直接 `document_graph`，变成只凭模型记忆写报告、没有真实浏览器调研。
106. **文档模型回包可忽略额外元数据**：`model_json` 校验前只保留 Schema 字段（模型偶尔附带的 `request_id` 等），不要因 `extra_forbidden` 反复重试；长文档模型调用必须保留进度事件，并受 Run 级绝对截止约束。
107. **控制权变更必须同步 Browser Service**：数据库租约是权威记录，Browser Service 另有进程内 `control_owner`；`user_takeover` / `user_release` / `release_agent_control` 必须调用 `browser_client.set_control`，否则用户点“交还”后服务仍认为用户接管，Agent 的 `browser_*` 会被永久拒绝。`user_release` 必须幂等（已交还直接返回，旧版本按数据库当前版本释放）；用户持续操作要 `control_lease.touch` 续期，防止 180 秒后被 Agent 抢回。Agent 遇用户接管时有界等待交还（`BROWSER_USER_TAKEOVER_WAIT_SECONDS`），接管导致的失败不消耗浏览器工具预算；动作遇到 `control_lease_invalid` 先按数据库状态同步再重试一次。
108. **Agent 浏览器会话不得按观看端空闲回收**：模型写长报告可能数分钟不调用浏览器工具，前端也不一定一直连着画面；`_reap_loop` 对 `mode=agent` 只能按会话 TTL 回收（`_should_reap`），Preview 会话才用 `BROWSER_SESSION_IDLE_TIMEOUT`。并发恢复（多个工具调用同时发现 404）只有一个能 `create_session`，其余收到 409 必须 `get_session` 后按已恢复处理；同一 Run 的 `browser_*` 工具必须在 `ToolAdapterFactory` 串行（`_browser_lock`），否则并行导航会互相打断。WorkOrchestrator 修复轮（`attempt>=2`）必须把上一轮正文与 `missing_items` 注入步骤提示，禁止重新全量调研；引用来源不得使用本步骤自己生成的文件路径。
109. **内部工具也要有重复调用熔断**：DeepAgents 的 `write_file / edit_file / task / write_todos` 不经过 `ToolAdapterFactory`，`AGENT_MAX_SAME_TOOL_CALLS` 之前只覆盖平台工具；模型在无命令执行能力时可能反复用相同参数写同一个脚本文件直到 Run 超时（`tool_batches._tool_round_signature` 明确放行成功的工作区写入）。`InternalToolLoopGuard` 必须在主代理与全部子代理间共享计数，同一 (工具, 参数) 超过阈值直接返回 error ToolMessage；没有 `execute_command / python_exec` 时系统提示与子代理提示必须显式声明“不能运行脚本/安装依赖、不要写脚本文件当执行”，避免模型把写文件误当执行。
110. **对话内文档修改必须走真实编辑而不是重生成**：用户对会话已有文档提出“表格/标题/排版/渲染没有正确显示，把它调整好”这类诉求时，`validate_decision` 必须结合 `continuity` / `edit_scope` 判为 `document_edit` 并绑定 `preview_document` 或 `artifact_<id>`；不得被 `document_analyze + docx` 强制提升为 `document_generate`（会清空文档绑定、再次索要原始 docx 并丢掉原稿）。编辑图不得用“请选择修改章节 / 确认修改范围”表单打断对话（`confirm_scope` 只做范围补全），文档级修复诉求由 `_plan_edit_scope` 默认全篇。模型把整段 Markdown（`## 标题`、管道表格）写进段落时，`normalize_markdown_draft` 必须在生成（一次性规范可补真实小节并同步 profile）与编辑（可新增二级章节）两处还原结构；结构已由确定性归一修复而模型改写仍丢内容时，`edit_draft` 必须回退交付归一结果，不能把整次对话修改判失败。
111. **文档图新增状态必须声明在 `WorkflowState`**：`load_edit` 的 `base` / `normalized` 曾在节点返回值中返回但未加入 `WorkflowState` TypedDict，LangGraph 会静默丢弃未声明通道，导致 `edit_draft` 仍基于未归一的 `previous`、结构修复完全失效（会话 356 实录）。新增节点返回字段必须先加入 `WorkflowState`（需要合并时给 reducer），并用 `StateGraph(WorkflowState)` 小图测试确认状态能读回；纯结构修复在 `edit_draft` 直接交付归一稿，跳过编辑模型与语义评审，避免大输出被截断再次中断。
112. **审阅采纳不得混用两个版本的章节对象**：结构归一会让旧稿（如 7 节 order 1..7）与归一稿（15 节 order 1..15）各自编号；`accepted_draft` 逐节取 `before`/`after` 对象拼装后必须按最终顺序重排 `order`、压平层级，且“全部采纳”直接交付归一稿。否则 `decide_edit` 返回的草稿在 `publish` 重新校验时报“章节顺序不能重复”，表现为审阅事件已发出后任务失败（会话 356 实录）。`normalize_markdown_draft` 拆出的新块必须自带唯一锚点（`md_blk*`），不能交给 `DraftSection` 自动分配 `b1/b2` 与既有块撞号；新增小节的审阅改动合并为一条“新增小节”，不要逐块刷屏。
113. **Markdown 编号父项必须还原成小节，不能拆成独立列表**：`1. **核心角色与职责**：` 加缩进子项如果逐项拆成 `ListBlock`，Word 会给每个列表从 1 重新编号（用户看到“小节序号全是 1”），父项也没有标题样式。`_lists_from` 必须按缩进层级把带子项的编号项提升为下一级章节并保留原编号，同级父项共用一个基准层级（不能跟随上一个 `promote` 抬升，否则第二个小标题掉进下一级）。已归一化的历史版本（单元素 ordered 列表 + 紧随无序列表）由 `_regroup_list_headings` 重新提升并连续编号，普通段落打断后重新从 1 开始；纯列表段落（没有标题/表格）也必须被 `_MD_MARKER` 识别，否则 `1.` 与 `-` 会原样留在正文（会话 356 实录）。
114. **项目会话的文档附件必须走 Sandbox**：`read_attachments` 要按 `session_files.uses_sandbox` 分流，从 `/workspace/uploads/` 读字节落临时文件再解析；图片附件在指纹校验前跳过——用户上传的截图本来就不进入正文资料，图片缺失不能阻断整次文档编辑（会话 356 实录：项目会话图片附件只在 Sandbox 中，本地工作区读取报“文档文件不可用”）。
115. **中文附件名下载头必须 URL 编码**：`Content-Disposition: filename*=UTF-8''{quote(name)}`，直接拼中文会让 Starlette 响应头 latin-1 编码失败，前端图片预览 500（会话 356 实录）。
116. **文档编辑必须有 Markdown 兜底通道**：`DocumentPatch` 是首选契约，但模型遇到新需求时可能反复输出形状错误（如 `replace_section.blocks` 写成单个对象、操作名写成 `rewrite_section`）。`PatchOperation` 的 before 校验负责格式归一（单块对象/字符串/别名操作名/单块列表），`edit_draft` 在 `StructuredDocumentError` 后必须走 `_markdown_edit`（模型按 `## 章节标题` 输出正文 → `markdown_sections` 确定性还原段落/列表/表格）。不要为具体措辞新增正则分支；新增编辑能力优先扩展 schema 归一或 Markdown 兜底通道，保证任意新需求都能被表达。
117. **Agent 访问自己的项目预览必须切 preview 模式**：`browser_open` 识别 `get_preview_url` 返回的公开子域 / `/p/{token}/` / `*.preview.internal` 地址后，必须重验 Grant（有效期、Sandbox ready、Service running）与项目 ACL，翻译成 `http://{token}.preview.internal:{PREVIEW_PROXY_PORT}` 并以 `mode="preview"` 创建浏览器会话；不得放宽 Agent 公网策略去访问内网。工具适配层（`agent_runtime/tools/adapter.py`）的通用 URL 预检必须先调用 `browser.policy.preview_token()` 跳过平台预览地址，否则 `*.localhost` 会在进入 `tool_open` 前被 SSRF 策略拒绝。同一 Run 公网/预览切换要重建会话（不复用另一模式 Context），`browser_navigate` 在 preview 会话只能访问本项目预览地址。`get_preview_url` 文案需提示可直接 `browser_open`。Run 绑定的 preview 会话创建时必须带 `persistent=True`（由 `run_id` 推导并透传到 Browser Service），否则 Run 结束后无观看端会被 `BROWSER_SESSION_IDLE_TIMEOUT`（120s）空闲回收，而 DB 仍显示 `ready`。
118. **浏览器页面交互不是外部业务副作用，导航策略必须按会话模式选择**：`browser_click` / `browser_fill` / `browser_press` / `browser_select` / `browser_batch` / `browser_confirm_action` / `browser_upload` / `get_preview_url` 的结果未知时仍按 non_idempotent 保守处理，但 `has_external_side_effect()` 必须返回 False（`BROWSER_INTERACTION_TOOLS`）；否则任何真实浏览器验收都会在完成门禁被判“仍有外部操作需要核对回执”（L1-02 实录）。Browser Service 的 `_do_navigate` 必须按 `session.mode` 选择策略：preview 会话只校验 `_allowed_url`（`*.preview.internal` + Preview Proxy 端口），Agent 会话才调用 `_check_agent_static`；不能对 preview 会话套用 Agent 内网拦截，否则第二次 `browser_open`（如切换移动视口）会被误判为“禁止访问内网 / 回环域名”。
119. **浏览器验收不能由 HTTP 200 / 代码检查替代**：用户明确要求内置浏览器时，`_browser_verify_required` 必须在完成门禁核对（a）本 Run 存在非 failed/expired 的 `preview` 会话，（b）工具账本至少有一次成功的页面操作（`_BROWSER_ACTION_TOOLS`）；只有 `curl` 200、服务健康或代码自检时必须判 `browser_verified` 失败并继续返工/如实失败，不能标记 completed（L1-02 实录）。续做消息（“继续完成刚才的任务”）本身不含浏览器关键词，必须从会话最近一条非续做用户消息继承该要求（`stream._CONTINUE_ONLY` / `_previous_user_text`），否则恢复轮会丢失验收门禁。Sandbox `workspace_agent._port_conflict` 的 bind 兜底必须设置 `SO_REUSEADDR` 并忽略 `EAFNOSUPPORT/EADDRNOTAVAIL`：服务刚停止时端口可能仍处于 TIME_WAIT，否则会误报“端口已被占用（未能识别占用进程）”，导致无法立即用新命令重启。
120. **项目会话的浏览器验收必须保留沙箱与预览工具**：`_browser_required` 的沙箱工具收窄只适用于“纯浏览器检索且非项目工作区”的任务；有 `_project_id` 时必须保留 `get_preview_url` / `start_service` / `execute_command`，否则模型拿不到预览地址，会退化为 `browser_search("localhost:8080 项目预览")`（L1-02 实录）。`browser_open` 复用会话时 `viewport_width/height` 必须调用 Browser Service 视口接口真实 resize（`browser_client.resize_session`），并在 Snapshot 返回 `viewport` / `layout`（`scroll_width`、`client_width`、`horizontal_overflow`），移动端/响应式验收只能引用这些真实字段，不能只看 CSS。项目会话（`_project_id`）不得套用纯浏览器 240 秒/40 次总预算，预算判定统一走 `_browser_budget_applies` / `_browser_tool_limit_applies`。
121. **Service 同名与同端口可能命中不同记录**：`service_manager.create_service` 按 `name == X OR port == Y` 查询时可能返回多行（重启旧名称服务但新端口被另一个服务占用），禁止 `scalar_one_or_none`；必须先取全部候选，按名称优先匹配，名称冲突再校验端口，否则报端口占用。否则 `start_service` 抛 `MultipleResultsFound` 被记为 `unknown`，触发外部操作门禁并让步骤 `needs_reconciliation`（L1-02 实录）。`browser_close_tab` / `browser_switch_tab` / `browser_batch` / `browser_upload` / `browser_confirm_action` 与 `list_services` / `get_service_status` / `get_service_logs` / `get_command_status` / `get_command_output` / `get_preview_url` 都不是外部业务副作用（只读的放 `READ_ONLY_TOOLS`，交互类放 `BROWSER_INTERACTION_TOOLS`）。
122. **项目会话的文件工具必须始终落到 Sandbox /workspace**：`factory.uses_sandbox_files` 只看 `project_id and SANDBOX_ENABLED`，不得因为 `_browser_required` 且无文档交付就退回会话虚拟文件系统（StateBackend）。L1-03 实录：`write_file` 返回 “Updated file /workspace/multistep-form/script.js”，但沙箱目录为空，`execute_command` 与 `http.server` 只能看到空目录/Directory listing，模型随后反复查找不存在的文件。文件工具与命令工具必须看到同一份文件。
123. **浏览器验收必须证明操作前后页面发生了可观察变化**：`browser_verified` 除 preview 会话可用、存在成功页面操作外，还要核对本 Run 成功浏览器结果中的 `text_excerpt` 至少有 2 种不同内容（`completion._browser_state_changed`）。动作返回 `succeeded` 只代表事件已发送，不等于业务生效；L1-03 实录：点击“下一步”全部 succeeded，但快照文本始终停在第 1 步，模型仍宣称验收通过。缺页面变化时必须判 `browser_verified` 失败并提示对比操作前后快照。
124. **SandboxError 是确定性失败，不得记为 unknown**：`SandboxError` 及其子类（配额不足、无权限、项目缺失、启动失败等）在提交任何外部操作前就被拒绝，`adapter._DEFINITIVE_ERRORS` 必须包含 `SandboxError`。L1-03 实录：用户活动 Sandbox 配额已满时，`execute_command` / `start_service` 被记 `unknown`，模型反复重试同一个注定失败的调用，完成门禁还误判为“未核对的外部副作用”；按 `failed` 记账并回传明确原因才能让模型停止重试并如实报告阻塞。
125. **浏览器诊断必须同时给出控制台、异常与失败请求的完整 URL**：`browser_console` 返回 `console`/`pageerror`（含 `location.url`）以及 `requestfailed` 的 `method/url/failure`，主框架导航后清空该 Tab 的旧记录。L2-01 实录：前端 `API_BASE="/"` 与模板 `` `${API_BASE}/api/expenses` `` 拼出 `//api/expenses`，浏览器按协议相对地址请求主机 `api`；只报 `Failed to fetch` 时模型无法定位，带完整 URL 后才能修复。
126. **Sandbox 文件路径拒绝重复 /workspace 前缀**：`sandbox_backend._virtual` 对 `/workspace/workspace/...` 直接报错并给出修正路径。L1-03/L2-01 实录：模型把工作目录再次拼进绝对路径，`write_file` 报成功但命令工具、静态服务都看不到该文件，导致“写成功但页面不存在”的假象；禁止静默容错，避免同一份文件出现两个副本。
127. **原生浏览器 dialog 必须自动接受并记录**：Playwright 没有 `page.on("dialog")` 监听时会默认 dismiss，页面里的 `confirm()` 返回 false，导致“确认删除/确认提交”等业务逻辑永远不执行（L2-01 记账系统删除实录）。`_attach_page` 必须注册 dialog 处理，自动 `accept()` 并把 `type/message/tab_id` 记入有界 `dialog_log`（50 条），`browser_console` 一并返回 `dialog_count/dialogs`；危险动作的真实防护由点击前的高风险策略与人工确认承担，不能依赖原生弹窗。
128. **确认高风险动作必须紧接原动作，Snapshot 会让元素引用过期**：Browser Service 对 `click/fill/press/select` 校验 `snapshot_id == tab.snapshot_id`，任何一次 Snapshot 都会刷新该值；若在“动作被拦截 → browser_confirm_action”之间插入 `browser_snapshot`，确认会返回 `stale_element_ref`（L2-01 验收实录）。`browser_confirm_action` 工具描述必须提示“直接确认、不要先 Snapshot；如已过期请重新执行原动作再确认”；验收脚本同理，被拦截后应在取快照前完成确认。
129. **非表单内的普通按钮不能按“表单提交”拦截**：HTML 规范中 `<button>` 未显式声明 `type` 时 `el.type` 默认返回 `"submit"`，即使它不在任何 `<form>` 内。风险判断必须同时要求 `_RISK_JS.has_form`，否则表格行内的“编辑/查看”按钮会被误判为提交按钮并强制人工确认（L2-01 编辑实录：编辑按钮 `blocked/confirmation_required`，表单始终不出现）。
130. **Snapshot 必须收录隐藏的 file input**：文件管理类页面通常把 `<input type="file">` 设为 `display:none`，由样式按钮代理点击；`set_input_files` 对隐藏输入仍有效，但原 Snapshot 只收可见元素，Agent 拿不到 `element_id`，`browser_upload` 无法工作（L2-03 实录）。Snapshot 循环必须允许 `input[type=file]` 在不可见时也输出（`role=file`，`name` 取 `accept`，`visible=false`）。
131. **上传临时文件不得在 set_input_files 后立即删除**：`set_input_files` 返回时页面的 change 事件刚触发，异步 `fetch`/表单提交仍在读取 multipart body；立即 `os.remove` 会让 Chromium 报 `net::ERR_FILE_NOT_FOUND`、页面显示“上传出错：Failed to fetch”（L2-03 实录）。临时文件至少保留数十秒再清理（延迟任务），会话关闭时随 upload_dir 回收。
132. **Snapshot 必须收录 addEventListener 绑定的可点击文本**：静态站点常用 `span/div + addEventListener` 实现待办项/列表行点击，既没有 `onclick` 属性也没有 role/tabindex；只按 `[onclick]`/语义元素收集会让 Agent 完全看不到可点击文本（L1-01 实录：待办文本缺失，无法切换完成状态）。`_SNAPSHOT_JS` 需补充 `cursor:pointer`、文本 ≤200、且不含交互子元素的叶子节点，并将角色识别为 button；同时输出 `rect`（x/y/width/height），供坐标映射、DPR 与真实 WebSocket 性能探针使用。
133. **原生 prompt 编辑必须可注入文本，confirm 可取消**：自动 `accept()` 只能处理 alert/confirm，prompt 会得到空串，导致“编辑待办”等业务不可验收（L1-01 实录）。Browser Service 需维护有界 `dialog_responses` 队列：`accept` 时对 prompt 传入 `prompt_text`，`dismiss` 时取消；响应只生效一次，主框架导航后清空。Agent 侧暴露 `browser_dialog_response`，验收脚本在触发弹窗前预置响应。
134. **验收契约的 passed 必须绑定源码摘要、Run、测试版本和证据引用**：`acceptance_contracts/acceptance_requirements` 冻结后只允许写结果，不允许实现方修改预期/优先级；`passed` 要求 `source_digest` 与契约一致、`run_id`/`test_version` 非空、证据含 file/ref/assertions 等可追溯引用，并满足该验收项声明的 `required_evidence` 类型。`blocked/skipped` 不计通过；契约重新绑定不同 digest 时，历史 passed 自动失效回 pending，必须重新执行。
135. **Defect Record 修复状态必须有回归证据**：`fixed` 至少需要一轮修复尝试或回归结果；`verified/closed` 要求 `regression_results.passed=true`、`fixed_commit` 或 `source_digest` 以及证据引用；`blocked` 必须写根因或修复计划，否则门禁按“未解释的严重缺陷”拒绝通过。缺陷与契约/验收项关联后，门禁聚合 blocker/critical 未解决缺陷，不能用自然语言总结替代。
136. **失败 Run 的阻塞性验收项必须自动转 Defect Record**：Run 收尾为 `failed` 且 `verification.status=failed` 时，`acceptance.defect_autogen` 按失败检查生成确定性 `defect_id`（Run 前缀 + 序号，重复收尾幂等），写入 Run/Session/检查/产物证据并关联项目最新契约；`partial`（中断/预算暂停）不转缺陷，避免把环境或执行中断误记为产品缺陷。根因与疑似文件留空，必须由后续复现与源码定位填写，不得凭模型猜测；自动登记失败不得改变 Run 终态。

## 修改范围原则

- 历史文档（`docs/` 下任务书、交付说明）是存档，不要改写其历史内容。
- 不要引入未要求的依赖、抽象或配置项；保持最小变更。
- 提交前自查：测试通过、无调试残留（console.log / print / 临时脚本）、镜像已重建并冒烟。
