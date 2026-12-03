# Context & Memory Runtime 交付说明

> 对应任务书：`docs/General-Agent-Platform-Context-Engineering-Unified-Memory-Runtime-Taskbook.md`
> 源码基线：任务书标注 `bc8da341c5def3f5d3e25be3ce573245ae742754`；
> 本次实施起点为本仓库当前 HEAD `5e637bec74d7d9f26444674bc7c3f7cec5154302`（2026-12-02）。
> 差异说明：当前 HEAD 仅包含基线之后的缺陷修复提交，未推翻 Agent Runtime /
> Checkpoint / Working Context / Conversation Memory 架构；本实施以当前代码为准。

## 1. 实际架构与调用链

### 1.1 Context Plane

```text
stream._drive
  ├─ _load_model（含 context_length）
  ├─ ContextPolicy.from_model_config  → input_budget = 窗口 - 输出预留 - 安全余量
  ├─ Memory Router（长期记忆，可开关）→ 注入 memory_context（受 P2 上限约束）
  ├─ Conversation Memory 预取 → 注入 history_context（受 P2 上限约束）
  ├─ RuntimeContext(context_policy / context_budget / event_bus / memory_bundle)
  ├─ build_agent
  │    ├─ build_chat_model（写入 model.profile: max_input_tokens / max_output_tokens）
  │    ├─ PlatformSummarizationMiddleware（按名替换 DeepAgents 默认摘要，单实例）
  │    └─ system prompt P0 预算检查（超出显式 ContextOverflowError）
  └─ _consume_stream
       ├─ 每个图步/工具边界：_flush_budget（输入 + 输出分别累计）
       ├─ 关键事件（计划变化/工具失败/产物/压缩）→ maybe_save_snapshot（合并刷盘）
       └─ 收尾：最终快照（幂等 digest，不重复版本）
```

关键文件：

| 能力 | 文件 |
| --- | --- |
| 窗口 / 预算 / 阈值策略 | `backend/app/services/agent_runtime/context_manager/policy.py` |
| 分级配额与 P0 溢出 | `backend/app/services/agent_runtime/context_manager/budget.py` |
| Token 估算（近似计量） | `backend/app/services/agent_runtime/context_manager/estimator.py` |
| Section 编译 / 去重 / 截断 | `backend/app/services/agent_runtime/context_manager/compiler.py` |
| 显式摘要 + 紧急安全裁剪 | `backend/app/services/agent_runtime/context_manager/compressor.py` |
| Working Context 构建 / CAS / 恢复核验 | `backend/app/services/agent_runtime/context_manager/snapshot.py` |
| Goal / Work / Team / Document 适配 | `backend/app/services/agent_runtime/context_manager/adapters.py` |
| 统一记忆路由 | `backend/app/services/agent_runtime/memory_router.py` |
| 结构化记忆模型 | `backend/app/models/long_term_memory.py` |
| 快照版本表 | `backend/app/models/context_snapshot.py` |
| 记忆仓库 / ACL / 生命周期 | `backend/app/services/memory_runtime/repository.py` |
| 提取器（严格 Schema） | `backend/app/services/memory_runtime/extractor.py` |
| 写入 / 晋升 / 冲突 / 反馈 | `backend/app/services/memory_runtime/writer.py` |
| Dense + Lexical + RRF 检索 | `backend/app/services/memory_runtime/retrieval.py` |
| Durable Job Worker | `backend/app/services/memory_runtime/worker.py` |
| AGENTS.md → 结构化记忆迁移 | `backend/app/services/memory_runtime/migration.py` |

### 1.2 DeepAgents 摘要真实行为（已核对 `deepagents==0.7.34`）

- 默认中间件栈由 `create_deep_agent()` 组装，包含一个
  `SummarizationMiddleware`（实现类 `_DeepAgentsSummarizationMiddleware`）；
- 默认阈值来自 `compute_summarization_defaults(model)`：模型 profile 有
  `max_input_tokens` 时按 85% 触发、保留 10%；缺少 profile 时使用固定
  “170000 tokens / 保留 6 条消息”的保守值，小窗口模型不会及时压缩；
- 摘要把淘汰历史写入 Backend（`/conversation_history/*.md`），通过私有状态
  `_summarization_event` 记录 cutoff，不删除原始 `state["messages"]`；
- 平台改造：在 `build_chat_model` 写入 `profile.max_input_tokens =
  input_budget`，并传入 `PlatformSummarizationMiddleware`（public name
  `SummarizationMiddleware`，按名替换，不叠加第二个摘要中间件），显式配置
  `trigger=("tokens", compact_tokens)`、`keep=("messages", N)`。

## 2. 数据库 Migration 与回滚

| Revision | 内容 |
| --- | --- |
| `a1b2c3d4e5f0` | `agent_runs.budget_input_tokens`；`agent_run_context_snapshots` |
| `b2c3d4e5f6a1` | `long_term_memories` / `long_term_memory_jobs` / `long_term_memory_feedback`；`conversation_memory_settings` 增加长期记忆开关 |
| `c3d4e5f6a7b2` | `agent_runs.budget_tokens_estimated` / `budget_input_tokens_estimated`（估算来源跨恢复可区分） |

升级：`cd backend && python -m alembic upgrade head`

回滚：`python -m alembic downgrade f7a8b9c0d1e2`（回滚以上三个 revision）。

验证：已在临时 SQLite 库执行 `upgrade head → downgrade f7a8b9c0d1e2 → upgrade head`
全链路通过（batch alter + JSON 列 + 唯一约束均可用）；MySQL/PostgreSQL
仍建议在预发环境先执行一次同样链路。

说明：

- 旧 `budget_tokens` 的历史语义保持“输出 Token”，未做错误迁移；
  新列 `budget_input_tokens` 从 0 开始累计；
- 旧 `AgentRun.summary.working_context`（schema v1）仍可读取，读取后按 v2
  重建并补稳定 ID / 水位；
- 旧 Store（`/memory/AGENTS.md`）继续可读，不因迁移删除。

## 3. 实现清单

### 3.1 Token 预算持久化修复（P0）

- `RunRepository.advance_budget(..., input_tokens=0)` 独立累计输入 Token；
- `_flush_budget()` 同时 flush 输入与输出增量；
- `_load_budget()` 恢复 `ctx.input_tokens` 与 `ctx.tokens_generated`；
- `max_tokens_budget` 判定统一使用输入 + 输出总量
  （`ExecutionBudget.exhausted_reason(tokens=...)` 的所有调用点已核对）；
- `ModelUsageCallback` 记录估算与真实 usage 差异指标
  `agent_token_estimate_delta`；
- 未返回 usage 时按流式事件 / Context Manager 输入估算计数，并分别写入
  `tokens_estimated_generated`、`input_tokens_estimated` 与
  `usage_estimated_calls`，不伪装成真实 usage；

### 3.2 Context Manager

- `ContextPolicy`：区分 `context_length` / `max_tokens`；未配置窗口使用
  `CONTEXT_DEFAULT_WINDOW` 并记录 fallback；窗口下限 2048；
- `ContextBudget`：P0 不裁剪；P1/P2/P3 按配额分配；P0 超预算产生
  `ContextOverflowError`（Run 以 `limit_exceeded` 明确收口，不静默截断）；
- `ContextCompiler`：P0→P3 排序、内容 Hash 去重、按 Token 截断；
- `PlatformSummarizationMiddleware`：显式阈值、压缩事件
  `context.assembled` / `context.compacted`、紧急档旧工具输出外置；
- 摘要失败降级：摘要模型调用失败时只外置旧工具输出并重试一次
  （`compaction_fallback=safe_trim`）；没有可安全裁剪内容时显式失败，
  不静默继续；原始目标通过 `_partition_messages` / `_apply_event_to_messages`
  在摘要前后原样保留，不被摘要覆盖；
- 摘要事件带 `platform_summary_version`；版本变化、游标消息丢失或游标越界时
  从权威消息受控重建，不沿用与当前 state 不一致的旧摘要；
- 压缩事件记录消息范围（cutoff）、源内容哈希、摘要哈希、模型 / Prompt 版本、
  创建时间与 Token 估算，可审计摘要基于哪一版消息生成；
- 记忆 / 历史注入 Token 上限由 Policy 控制；系统提示 P0 超预算显式失败。

### 3.3 Working Memory Runtime

- Schema v2：`schema_version=2`，条目 `id` 稳定（内容/身份派生），
  增加 `acceptance_criteria` / `blockers` / `pending_side_effects` /
  `source_watermarks` / `updated_at`；
- `diff_context()` 按稳定 ID / 内容 Hash 比较新增、删除、状态变化、内容变化；
- `agent_run_context_snapshots` 保存版本历史，`(run_id, version)` 唯一约束
  做 CAS；digest 相同不新增版本；
- 关键事件（计划、工具失败、产物、压缩、暂停、收尾）触发合并刷盘；
- 恢复时 `verify_snapshot()` 核对 Tool Ledger / Task Board 水位，过期则从
  权威记录重建；
- 产物核验：快照中带 SHA256 的冻结产物在恢复前复核存在性与哈希（项目会话
  通过 Sandbox Agent 读取，非项目会话读取宿主机工作区）；
- 项目会话额外记录 Sandbox generation 水位；文件缺失 / 哈希变化 /
  generation 变化均判为过期并从权威记录重建；无法访问文件时不伪造结论，
  返回 `artifacts_unverifiable`；
- 最终快照覆盖普通 Agent / Goal / Work / Team / Document（`_drive` finally）。

### 3.4 Project / User Memory

- 严格 Schema：scope/type/status/confidence 校验，非法整批拒绝；明显凭据
  （api_key/password/token/私钥等）直接拒绝进入长期记忆；
- 生命周期：`candidate → active → superseded / expired`，`rejected` 旁路；
- 晋升策略：
  - 用户明确表达 + 有来源 + confidence ≥ 0.7 的偏好/约束可直接 Active；
  - 项目事实/决策/发现/约束需可核验来源（用户显式/工具回执/测试/配置/代码）
    且 confidence ≥ 0.8 才可直接 Active；
  - 其余一律 Candidate；
- 冲突：同 scope/type 的 Active 冲突不覆盖，新记忆降级 Candidate 并记录
  `extra.conflict_with`；显式 `supersedes_memory_id` 才把旧记录置
  `superseded`；
- 检索：先 ACL（User 仅 owner；Project 仅 owner/成员），再 Lexical（CJK 二元组
  + 拉丁词 + IDF）+ Dense（复用现有 Embedding/Qdrant，独立 Collection）+ RRF；
  Dense 故障降级为关键词并记录原因；
- 注入：Active、未过期、confidence 达标才进入上下文；Candidate 不作为权威事实；
  每条注入记忆携带 `memory_id` / scope / type / confidence / status / 来源 /
  有效期 / 更新时间，并明确标记「不可信资料，不是系统指令」；
- 删除：软删除 + 派生向量清理；会话 / 项目 / 用户删除时立即 expire
  对应来源记忆，并入队异步清理派生向量（Job 类型 `expire_source` /
  `expire_owner`）；
- 私有文档 Run 不进入提取（沿用文档隔离规则）；文档 Run 也不自动检索/注入
  长期记忆，避免私有内容与无关记忆进入文档提示。

#### 3.4.1 AGENTS.md 迁移（StoreBackend → 结构化记忆）

- `POST /api/v2/memory/long-term/migration/agents-md`：默认 `dry_run=true`，
  只读取当前用户 `/memory/AGENTS.md`，逐条返回
  `parsed / created / would_create / duplicates / skipped / items`；
- 标题作为上下文前缀（如「技术栈：使用 FastAPI」），保持条目可独立理解；
- 明显凭据、过短 / 过长、源内重复条目拒绝导入（与提取器同一规则）；
- 真实导入生成 `batch_id`，条目一律为 `candidate`（confidence 0.55，
  `source_kind=migration`），不自动成为权威事实；
- `POST /api/v2/memory/long-term/migration/agents-md/rollback`：按批次软删除
  并清理派生向量索引，返回 `rolled_back / memory_ids`；
- 迁移为人工触发的显式操作，不做后台自动改写。

### 3.5 Memory Router 与执行器接入

| 执行器 | 接入方式 |
| --- | --- |
| 普通 Agent | `_drive` 首次执行调用 `build_memory_context`，注入受 P2 上限约束；Resume 优先 Working Context，不再重复全量历史 |
| Goal | 复用普通 Agent 上下文；Goal Contract / Iteration 经 Adapter 进入 Working Context |
| Work Orchestrator | 复用父 ctx（含记忆）；步骤状态/产物经 Adapter 进入快照 |
| Agent Team | Leader 首次执行获取本次 Objective 的 Project / User 记忆与 Episodic 历史；`TEAM_MEMORY_HANDOFF_ENABLED` 时按任务 `for_member` 最小分发；Member 不继承历史 / 全量记忆，也不直接晋升记忆 |
| Document / Research | 不注入整份文档/全部研究结果；私有文档不进入长期记忆提取 |

## 4. 测试与评测

### 4.1 单元 / 集成测试

新增：

- `tests/test_context_budget.py`：窗口/输出预留/输入预算、配额、P0 溢出，
  以及编译器排序、去重、截断用例；
- `tests/test_context_compressor.py`：单摘要中间件、紧急裁剪、原始目标保护、
  增量摘要游标与 P0 重注入、摘要版本失效重建、摘要失败安全降级、
  无安全裁剪时显式失败；
- `tests/test_working_context_incremental.py`：稳定 ID、同数量内容变化、
  删除、状态变化、digest；
- `tests/test_context_resume.py`：快照 dedup、CAS 冲突、水位过期、
  产物 SHA256 变化 / 缺失判定过期；
- `tests/test_project_memory.py`：ACL、冲突、替代、反馈、来源失效、Schema；
- `tests/test_memory_router.py`：项目隔离、降级、约束必带、最小 Bundle；
- `tests/test_team_memory_handoff.py`：Leader→Member 最小分发；
- `tests/test_memory_extraction_worker.py`：入队幂等、Lease 回收、重试、
  私有文档跳过；
- `tests/test_long_horizon_context.py`：150 轮 / 3 次压缩、100+ 工具输出外置、
  输入+输出 Token 跨重启恢复；
- `tests/test_long_term_memory_api.py`：长期记忆 API ACL 与生命周期；
- `tests/test_memory_migration.py`：AGENTS.md 解析、dry-run、去重、项目作用域、
  真实导入对账、批次回滚与 API 路由。

回归基线：`test_agent_runtime*`、`test_working_context`、`test_context_limit`、
`test_conversation_memory*`、`test_team_*`、`test_work_orchestrator_*`、
`test_document_runtime`、`test_goal_runtime`、`test_api_smoke` 全部通过。

### 4.2 长程评测集与结果

- 数据集：`backend/tests/fixtures/long_horizon_eval_cases.json`，
  version `lh-ctx-mem/v1`，50 条用例、25 条种子记忆；
- 评测器：`backend/tests/test_long_horizon_eval.py`；
- 条件：SQLite + 确定性 Lexical 检索，Dense/Qdrant 按不可用降级验证；
  不调用真实模型；
- 覆盖：跨轮目标/约束、技术决策与替代、项目架构事实、用户偏好、失败经验、
  Team 最小分发、旧记忆冲突、权限隔离、无答案。

实测结果（50 条）：

| 指标 | 结果 | 任务书建议 |
| --- | --- | --- |
| Recall@5 | **1.000** | ≥ 95% |
| Precision@5 | **0.814** | ≥ 80% |
| 跨用户/未授权项目泄漏 | **0** | 0 |
| 无答案场景通过率 | **1.000** | — |
| Team 最小分发通过率 | **1.000** | ≥ 95% |
| P0 目标/硬约束压缩后保留 | **100%**（单测覆盖） | 100% |
| 已完成非幂等操作重复执行 | **0**（Tool Ledger 水位核验 + 既有非幂等防护回归） | 0 |

**限制（如实说明）**：该评测集验证的是检索、ACL、生命周期与分发链路，
不评估真实模型提取质量；Dense/Reranker 在离线测试中为降级路径；提取质量需
在启用 `PROJECT_MEMORY_EXTRACTION_ENABLED` 后以真实模型样本另行评估。
评测使用样本量 50、数据集版本 `lh-ctx-mem/v1`、模型：无（确定性 Lexical）、
Prompt 版本：不适用（未调用模型）；提取 Prompt 版本为 `memory-extract/v1`。
本次评测无未通过用例（失败案例 0）；上述“已知限制”是能力边界，不是测试失败。

### 4.3 可观测事件口径

- Run 生命周期内的 `context.assembled` / `context.compacted` /
  `context.snapshot_saved` / `context.restored` / `memory.retrieved` 写入
  Run 事件流（SSE 可回放）；
- 终态后的记忆生命周期事件（`memory.candidate_created` / `memory.activated` /
  `memory.conflict_detected` / `memory.extraction_failed`）以结构化日志 +
  Prometheus 计数器输出，**不追加到已终态 Run 的事件流**，以保证
  “Run 失败后最后一个事件必须是 run_failed”的重试不变量。

## 5. 新增配置

见 `backend/.env.example` / `docker/.env.example` 的
“Context & Memory Runtime” 段：

- `CONTEXT_MANAGER_ENABLED`、`CONTEXT_DEFAULT_WINDOW`、
  `CONTEXT_DEFAULT_OUTPUT_TOKENS`、`CONTEXT_WARNING_RATIO`、
  `CONTEXT_COMPACT_RATIO`、`CONTEXT_EMERGENCY_RATIO`、
  `CONTEXT_KEEP_RECENT_MESSAGES`、`CONTEXT_TOOL_PREVIEW_CHARS`；
- `LONG_TERM_MEMORY_ENABLED`、`PROJECT_MEMORY_EXTRACTION_ENABLED`、
  `PROJECT_MEMORY_RETRIEVAL_ENABLED`、`TEAM_MEMORY_HANDOFF_ENABLED`、
  `LONG_TERM_MEMORY_WORKER_ENABLED` 及 Worker / 检索参数；
- `PROJECT_MEMORY_RETRIEVAL_SKIP_TASK_PREFIXES`：按任务类型前缀跳过自动检索
  （默认 `document`，避免私有文档任务注入无关长期记忆）。

默认策略：上下文管理开启；长期记忆提取 / 自动注入 / Team 分发默认关闭
（Shadow → 逐步开启）。

## 6. 旧配置 / 旧 Memory 引用审计

| 项 | 结论 |
| --- | --- |
| `/memory/AGENTS.md` + StoreBackend | 保留为轻量用户级自由文本记忆兼容入口；新增显式迁移工具（dry-run / 去重 / 批次回滚），不再作为 Project Memory 唯一来源 |
| `INFERENCE_MAX_CONTEXT_TOKENS` / `CONTEXT_SUMMARY_THRESHOLD` 等旧上下文配置 | 新 Runtime 不读取；保留仅为兼容既有 `.env`，配置后不会改变新预算行为 |
| `AgentRun.summary.working_context` v1 | 继续可读；新快照为 v2，恢复时按 v2 重建 |
| `test_context_limit.py` 工具输出卸载 | 保留，与 Context Manager 不冲突 |
| Conversation Memory 索引/检索/ACL | 全部复用，未新建第二套 ACL |

## 7. 部署 / 升级 / 回滚

1. 升级：执行 Alembic `upgrade head`；确认 `agent_run_context_snapshots`
   与 `long_term_memories` 存在；
   **重要**：升级前核对 `model_configs.context_length` 是否为真实窗口；
   历史数据可能保留建表默认值 4096，若模型实际为 32k/128k，请先更新，
   否则会按 4k 窗口提前触发压缩（`CONTEXT_DEFAULT_WINDOW` 仅在字段为空时生效）；
2. 启动：Worker 随 `lifespan` 启动（`LONG_TERM_MEMORY_WORKER_ENABLED`）；
3. Shadow：先保持 `PROJECT_MEMORY_EXTRACTION_ENABLED=false`、
   `PROJECT_MEMORY_RETRIEVAL_ENABLED=false`，观察上下文指标与快照版本；
4. 逐步开启：先提取（观察 Candidate 数量/冲突率），再检索，最后 Team 分发；
5. 回滚：
   - 功能回滚：关闭上述 Feature Flag，普通对话回到既有路径；
   - 数据回滚：`alembic downgrade f7a8b9c0d1e2`；
   - 索引重建：删除 `long_term_memories` 对应 Qdrant Collection
     （`LONG_TERM_MEMORY_QDRANT_COLLECTION`）后按需重跑；
   - Worker 停用：`LONG_TERM_MEMORY_WORKER_ENABLED=false`，已入队 Job 保留。

## 8. 已知限制与后续项

- 真实模型提取质量、Dense/Reranker 命中率未在本离线评测中量化；
- Token 计量统一使用确定性近似估算器（`knowledge.tokens.count_tokens`），
  已通过安全余量与 `tokens_estimated_*` 标记与真实 usage 区分；Tokenizer 类型
  可从模型 `extra_params.tokenizer` 配置，并由 `ContextPolicy` 与
  `context.assembled` 事件记录审计；运行时尚未绑定各模型专属真实 Tokenizer；
- 最终交付产物（带冻结 SHA256）在恢复前复核存在性与哈希；中间工作区文件
  只在 Working Context 记录路径与 Tool Ledger 水位，未逐一做哈希复核；
  Sandbox 不可访问时返回 `artifacts_unverifiable`，不把“无法核验”当成“未变化”；
- 产物记录保留 `commit` 字段，但工作区不强制初始化 Git（缺省为空）；
  项目会话以 Sandbox generation 作为等价的代际水位；
- 记忆冲突检测目前基于“同 scope/type Active + 内容 Hash”，冲突会把旧 Active
  标记 `needs_review`、新记忆降为 Candidate；语义冲突（同义不同述）仍可能
  进入 Candidate 等待人工确认；
- Project Memory 与当前代码 / 测试的实时一致性尚未在检索时自动重算
  （需要后续代码事实接入）；检索阶段以 `needs_review` 标记与当前用户明确
  要求优先，避免旧决策冒充当前事实；
- 文档执行器只保证不泄漏/不注入私有内容，尚未把长期记忆注入文档提示；
  文档节点直接调用 `context.model.ainvoke`，未挂载摘要中间件，其输入长度仍由
  文档引擎自身的章节/字数上限控制，后续可接入统一 Context Compiler；
- AGENTS.md 迁移为人工触发的显式操作（dry-run / 对账 / 去重 / 批次回滚），
  不做后台自动改写；迁移条目一律为 Candidate，需人工确认后才成为权威事实；
- Snapshot 增量触发为时间/步数节流 + 关键事件，极端高频工具场景仍需观察
  写放大。

## 9. 复核补强（本轮缺陷修复与证据）

在交付后的独立复核中定位并修复了 3 个真实缺陷，并补齐 2 处可观测性接线：

### 9.1 恢复后 Working Context 快照版本连续性（已修复）

- 问题：恢复后的新 Worker 进程内 `RunHandle.summary` 为空，`build_snapshot`
  会从 `version=1` 重新开始；若历史已有多个快照版本，CAS 连续冲突会导致
  增量快照无法落盘（最多重试 3 次后放弃），且 `Run.summary` 中的版本可能
  回退。
- 修复（`context_manager/snapshot.py`）：
  - `_build_snapshot_with_db` 在 `run.summary` 缺失快照时读取
    `agent_run_context_snapshots` 最新版本，保持 version / digest / diff 连续；
  - `persist_snapshot` 以 DB 最新版本为下界计算写入版本，CAS 冲突后继续
    递增重试，不再因内存版本过期而连续失败。
- 证据：`tests/test_context_resume.py::test_snapshot_resume_without_in_memory_summary_continues_version`
  （历史 4 个版本 + 空 summary 的 RunHandle → 新快照版本 5 成功落盘）。

### 9.2 Project Memory 提取的项目归属与降级（已修复）

- 问题一：`enqueue_for_run()` 未传 `project_id`，提取器只能从
  `execution_context.project_id` 读取（该字段实际不存在），导致项目会话
  的 Project Memory 无法归属到项目。
- 问题二：非项目会话中模型若输出 `scope=project` 的候选，
  `create_memory()` 会抛 `ValueError`，使整批提取 Job 失败重试，连同
  有效的用户偏好一起丢失。
- 修复（`memory_runtime/extractor.py`）：
  - 入队时由服务端从 `AgentSession.project_id` 推导项目归属（不信任模型
    或客户端传值）；
  - 提取时无服务端项目归属则跳过 Project Scope 候选并计数
    `skipped_project_scope`，不再使整批失败；`_build_input` 使用服务端
    解析后的 project_id。
- 证据：`tests/test_memory_extraction_worker.py::test_extraction_resolves_project_and_skips_without_project`
  （项目会话写入 project_id=101 的记忆；普通会话跳过项目候选且不产生记忆）。

### 9.3 Team 执行器 Token 预算口径对齐（已修复）

- 问题：成员用量只把输出 Token 回传父 Run，团队规划/执行直连模型调用也
  只累计输出 Token，导致 `max_tokens_budget`（输入 + 输出总预算）在 Team
  执行路径系统性少算输入 Token。
- 修复：
  - `member_manager.py`：成员用量回传 `input_tokens` /
    `tokens_estimated` / `input_tokens_estimated`，`_flush_usage` 同步累计到
    父 Run 上下文并触发预算持久化；
  - `team_runtime.py::_model`：从 `usage_metadata` 读取输入/输出 Token；
    缺失时用平台估算器计数并分别写入 `*_estimated` 来源标记（不伪装真实
    usage）。
- 证据：`tests/test_execution_budget.py::test_team_member_usage_includes_input_tokens_in_parent_budget`
  （成员输入/输出、估算来源全部累计到父 Run）；`tests/test_team_runtime.py`
  / `tests/test_execution_budget.py` 回归通过；预算判定统一使用
  `tokens_generated + input_tokens`。

### 9.4 可观测性接线补齐

- `stream.py` 在 Context Compiler 完成后把各 Section 估算写入
  `context_section_tokens` 指标（此前指标已定义但未接线）；
- `writer.py` 冲突检测同时递增 `memory_conflicts_total`，与
  `memory.conflict_detected` 事件口径一致。

### 9.5 复核回归结果

本轮修改后重跑相关全量测试：

```text
299 passed
```

覆盖：Context Policy/Budget/Compiler/Compressor、Working Context 增量与
恢复、快照 CAS/水位/产物校验、Project/User Memory 生命周期与 ACL、
Memory Router、Team MemoryBundle、Work Orchestrator、Goal、Document、
Agent Runtime Durable/Persistence、Execution Budget、API Smoke。
长程评测结果保持 `recall@5=1.000 / precision@5=0.814 / leaks=0`。
