# General Agent Platform --- Context Engineering & Unified Memory Runtime 重构任务书

> **交付对象：** Trae / Codex\
> **仓库：** https://github.com/xxiaoxiong/general-agent-platform\
> **源码审查基线：**
> `bc8da341c5def3f5d3e25be3ce573245ae742754`（2026-12-02）\
> **任务性质：** Runtime 核心架构升级

## 1. 任务目标

在不推翻现有 DeepAgents、LangGraph、Checkpoint、Working
Context、Conversation Memory 的前提下，建设统一的 **Context & Memory
Runtime**。

本次不是简单增加一个向量数据库，而是让平台在长任务执行期间持续维护可靠、可追溯、可恢复的任务认知，并在每次模型调用前提供当前阶段真正需要的上下文。

四项核心能力：

1.  **Context Manager：** 理解模型上下文窗口，动态分配 Token
    预算，控制历史裁剪、工具输出卸载和摘要压缩。
2.  **Working Memory Runtime：** 持续记录 Run
    的目标、约束、计划、决策、事实、进度、失败、待办和产物，支持增量更新与恢复。
3.  **Project / User Memory：**
    将经过核验的项目知识、技术决策和用户偏好沉淀为可治理的长期记忆。
4.  **Memory Router：** 根据当前任务和执行器，选择性读取
    Run、Project、User、Conversation Memory，并向 Agent Team
    等执行器分发最小必要上下文。

**核心验收目标：** 经历多轮工具调用、上下文压缩、进程重启和跨 Run
续做后，Agent
仍能准确说明当前目标、已完成工作、关键决策、未解决问题和下一步动作；不得因为摘要或恢复而重复执行已完成的非幂等操作。

## 2. 当前代码基线与已确认问题

以下结论来自源码审查基线。开始实施前必须重新检查当前分支
HEAD；若代码已变化，以最新代码为准，并在实施报告中列出差异。

### 2.1 已有能力，必须复用

  -----------------------------------------------------------------------------------------------------
  模块                    当前实现                                   改造原则
  ----------------------- ------------------------------------------ ----------------------------------
  Agent Runtime           DeepAgents                                 保留，不重写执行引擎
                          `create_deep_agent()`，LangGraph           
                          管理执行图                                 

  Checkpoint              PostgreSQL Checkpointer，按 Agent /        保留执行状态持久化
                          Session 构造 Thread                        

  Store                   PostgreSQL LangGraph Store                 继续作为跨 Thread 存储设施

  Tool Ledger             工具执行状态、参数快照、错误和副作用记录   作为恢复时的权威证据

  Working Context         `AgentRun.summary.working_context`，包含   扩展为增量、版本化的任务工作记忆
                          Goal / Plan / Facts / Decisions / Progress 
                          / Failures / Next Actions / Artifacts      

  Conversation Memory     Turn / Segment 索引、Dense +               继续承担历史会话检索
                          BM25、RRF、来源回查、项目 ACL              

  工具输出卸载            超长工具输出写入 Workspace /               保留并纳入统一上下文预算
                          Sandbox，模型只接收预览和路径              

  Goal / Work / Team      各自已有目标契约、任务板、步骤状态、成员   通过 Adapter
                          Thread 和产物机制                          接入，不合并其权威状态
  -----------------------------------------------------------------------------------------------------

主要代码入口：

-   `backend/app/services/agent_runtime/factory.py`
-   `backend/app/services/agent_runtime/context.py`
-   `backend/app/services/agent_runtime/persistence.py`
-   `backend/app/services/agent_runtime/backends.py`
-   `backend/app/services/agent_runtime/working_context.py`
-   `backend/app/services/agent_runtime/completion.py`
-   `backend/app/services/agent_runtime/service/stream.py`
-   `backend/app/services/agent_runtime/repositories/run_repository.py`
-   `backend/app/services/agent_runtime/team/runtime/member_factory.py`
-   `backend/app/services/agent_runtime/team/runtime/member_manager.py`
-   `backend/app/services/conversation_memory/`
-   `backend/app/models/conversation_memory.py`
-   `backend/app/models/model_provider.py`

### 2.2 当前实现的关键缺口

**A. 上下文窗口没有形成平台级控制。**

-   `ModelConfig` 已有 `context_length` 字段，但当前
    `service/config.py::_load_model()` 返回的模型配置主要包含
    `max_tokens` 等字段，没有完整把 `context_length` 传递给 Runtime。
-   `factory.py` 通过 `create_deep_agent()` 组装 Agent，代码注释说明依赖
    DeepAgents 内置 `SummarizationMiddleware`；平台没有独立的 Context
    Budget / Context Compiler。
-   当前工具输出限制和卸载只解决单次工具结果过大，不等于整个模型输入窗口的预算管理。
-   `backend/app/services/knowledge/tokens.py::count_tokens()`
    是确定性近似计量，不是所有模型的精确
    Tokenizer，不能直接作为硬窗口边界。

**B. Working Context 主要在收尾时生成。**

-   `build_working_context_snapshot()` 从 Task Board、Tool
    Ledger、Research Claims、Goal
    Iterations、验收结果等权威记录重建快照。
-   `attach_working_context()`
    在完成、中断等收尾路径调用；尚未形成关键里程碑触发的持续增量更新机制。
-   `working_context.py::diff_context()` 对
    Plan、Facts、Decisions、Artifacts
    主要比较数量，条目数量相同但内容变化时，差异信息不充分。
-   当前快照缺少统一的来源水位、稳定条目
    ID、过期状态和跨执行器上下文契约。

**C. Token 预算统计口径不一致。**

-   `ModelUsageCallback` 同时统计 `input_tokens` 和 `tokens_generated`。
-   当前 Run 预算持久化主要累计 `budget_tokens`，`_flush_budget()`
    写入的是 `tokens_generated` 增量；`_load_budget()` 也只恢复生成
    Token，没有恢复输入 Token。
-   `ExecutionBudget.max_tokens_budget` 的注释定义为"输入 + 输出 Token
    总预算"，实际持久化口径尚未完全匹配。
-   必须检查预算耗尽判断是否在所有相关执行路径真正生效，不能只修复统计字段而不修复拦截逻辑。

**D. Project Memory 尚未完整实现。**

-   `factory.py` 已通过 `memory=["/memory/AGENTS.md"]` 接入 DeepAgents
    Memory。
-   `backends.py` 将 `/memory/` 路由到 StoreBackend，namespace
    当前按用户隔离，适合轻量用户级记忆。
-   这不是完整的结构化项目记忆：缺少来源、置信度、生命周期、冲突处理、项目
    ACL 和可审计的提取流程。
-   `docs/historyFile/architecture/conversation-memory-phase2-design.md`
    已预留长期记忆与项目记忆方案，标注为未实现；优先复用该设计，避免重复造轮子。

**E. 多执行器记忆能力不一致。**

-   普通 Agent 在 `stream.py` 中自动预取历史记忆，但当前条件排除了
    resume、Team Run 和 Document Run。
-   Team Member 使用独立 Thread /
    Checkpoint；`member_manager.py::_member_runtime_context()` 明确将
    `memory_context`、`history_context` 置空。
-   Team 已有 Task Board、Message Bus、Artifacts 等协作机制，但尚未形成
    Leader 检索、任务级上下文分发、成员结果回写和知识晋升的统一流程。
-   Goal、Work Orchestrator、Document Graph 应保留各自权威状态，通过
    Adapter 向统一 Working Memory
    提供只读事实，而不是把所有状态强行合并成一个大 JSON。

**F. 测试不足以证明长程连续性。**

-   `test_context_limit.py` 主要覆盖工具输出卸载。
-   `test_working_context.py`
    覆盖快照构建、摘要差异和恢复注入的基础行为。
-   `test_memory_store.py` 覆盖 Store 跨 Session 持久化和用户隔离。
-   Conversation Memory 现有评测集规模有限，不能代表 100+
    工具调用、重复压缩、进程重启和多 Agent 协作场景。

## 3. 架构原则与改造边界

### 3.1 必须遵守

1.  **不重写 DeepAgents / LangGraph。** 继续由 DeepAgents 承担 Agent
    执行，由 LangGraph Checkpoint 承担图状态持久化。
2.  **不替换现有 Conversation Memory。**
    在其上扩展长期记忆类型和检索路由，复用现有
    Embedding、Qdrant、BM25、RRF、ACL 和来源回查。
3.  **权威状态与记忆索引分离。** Checkpoint、Task
    Board、Goal、WorkPlan、Tool
    Ledger、Session、Workspace、测试回执是事实来源；摘要和向量记忆都是派生信息。
4.  **模型不能自行授予记忆权限。** 用户、项目、会话的范围由服务端 ACL
    决定，不能信任模型生成的 `scope_hint` 或项目 ID。
5.  **记忆默认不可信。**
    历史消息、检索片段和记忆内容均作为资料，不得覆盖系统规则、工具权限或审批策略。
6.  **异步写入，不阻塞 Run。** 长期记忆提取、Embedding、索引更新使用
    Durable Job / Worker。
7.  **保留原始证据。**
    摘要和记忆必须能追溯到原始消息、工具回执、文件、Commit、测试结果或用户明确表达。
8.  **增量优先。**
    不因每轮新消息而重新处理全部历史；不因一个子任务而注入整个项目记忆库。
9.  **兼容现有数据。** 数据库迁移可回滚，旧 `AgentRun.summary` 和已有
    Store 内容继续可读。
10. **不新增不必要基础设施。** 优先使用现有 MySQL 主库、PostgreSQL
    Checkpoint /
    Store、Qdrant；本任务不要求引入新向量数据库或分布式架构。

### 3.2 本次不做

-   不重写 Agent 主循环、Tool Calling、Task Board、Work Orchestrator。
-   不将全部历史会话永久塞入 System Prompt。
-   不把每条对话都自动提取为长期记忆。
-   不允许模型推断的项目事实未经核验直接进入 Active。
-   不建设独立知识图谱平台；图关系可作为后续演进，不作为本期阻塞项。
-   不把 UI 大改作为核心交付；先完成 Runtime、数据模型、API
    和可观测性，记忆管理界面做轻量入口。

## 4. 目标架构

建设统一的 **Context & Memory Runtime**，由两个相互协作的平面组成。

### 4.1 Context Plane

负责当前模型调用需要的上下文：

-   Context Policy：模型窗口、输出预留、输入预算和分段配额。
-   Context Compiler：收集、排序、去重和组装上下文。
-   Context Compressor：对历史对话和冗长过程进行安全压缩。
-   Context Snapshot：维护当前 Run 的结构化 Working Context。
-   Context Telemetry：记录上下文来源、Token、压缩前后差异和失败原因。

### 4.2 Memory Plane

负责跨 Run、跨 Session 的知识：

-   Run Memory：当前任务状态和恢复信息。
-   Project Memory：项目事实、架构、技术决策、约束、里程碑、已知问题。
-   User Memory：跨项目长期有效的用户偏好和约束。
-   Episodic Memory：现有 Conversation Memory，负责历史会话经历检索。
-   Memory Router /
    Writer：按任务检索、异步提取、冲突治理、来源追溯和权限过滤。

### 4.3 目标数据流

``` text
用户请求
  │
  ▼
Runtime / Task Router
  │
  ▼
Memory Router
  ├── User Memory
  ├── Project Memory
  ├── Conversation Memory
  └── Run Working Context（续做时）
  │
  ▼
Context Compiler
  ├── 当前指令与系统规则
  ├── Goal / Constraints
  ├── 当前计划、下一步、失败与待核对副作用
  ├── 已验证事实与关键决策
  ├── 最近对话
  ├── 相关项目知识
  └── 必要历史会话片段
  │
  ▼
Token Budget / Context Compressor
  │
  ▼
DeepAgents Model Call
  │
  ├── Tool / Task Board / Goal / Work / Team
  │
  ▼
关键事件与权威记录持久化
  │
  ├── Working Context 增量快照
  └── 异步 Memory Extraction Job
          │
          ▼
      Candidate / Verification / Conflict Resolution
          │
          ▼
      Active Project / User Memory
```

## 5. 详细实施要求

### 5.1 建设 Context Manager / Context Compiler

#### 5.1.1 模型上下文窗口接入

-   从 `ModelConfig.context_length` 获取模型上下文窗口，并在
    `service/config.py::_load_model()` 等实际模型加载路径中传入
    Runtime。
-   区分 `context_length`（模型总窗口）与
    `max_tokens`（单次输出上限），不得混用。
-   检查 Agent Version / Model Router / Team Member
    的模型快照路径，确保最终使用的模型配置一致。
-   未配置窗口时采用明确的保守默认值，并在日志中标记
    fallback；禁止静默假定所有模型窗口相同。
-   不同模型的上下文窗口、最大输出、Tokenizer 类型应可配置和审计。

#### 5.1.2 Token 预算

统一计算：

``` text
input_budget = context_length - reserved_output_tokens - safety_margin
```

实际可用输入预算还需受 Agent / Run 自身预算上限约束。

要求：

-   对 System Prompt、工具 Schema、当前消息、Working
    Context、Memory、历史摘要分别统计 Token 或保守估算值。
-   优先使用模型可用的真实 Tokenizer；无法获得时使用现有
    `knowledge.tokens.count_tokens()`
    等估算器，并配置安全余量和估算误差指标。
-   不得将近似 Token 计量伪装成精确值。
-   预留输出空间，避免输入刚好占满窗口导致模型无法生成。
-   建立 warning / compact / emergency
    三档阈值，建议初始按输入预算使用率约 75% / 85% / 92%
    进行验证和校准。
-   保护区内容超出预算时，不能静默截断 Goal 或用户约束；应返回明确的
    Context Overflow / 需要重新规划结果，并记录缺口。
-   历史对话、低优先级记忆和大工具输出优先压缩或外置；系统规则、当前用户指令、原始目标、硬约束、未决副作用、关键验收条件优先保留。

#### 5.1.3 上下文优先级

  优先级   内容                                     处理规则
  -------- ---------------------------------------- ----------------------------
  P0       系统规则、权限、安全策略、当前用户指令   不可被摘要覆盖
  P0       原始任务目标、不可变约束、验收标准       必须保留
  P0       未决外部副作用、审批和对账状态           必须保留，禁止自动假定完成
  P1       当前计划、下一步、失败与阻塞项           优先保留
  P1       已验证事实、关键决策、产物校验信息       保留证据引用
  P1       最近必要对话                             保留滑动窗口
  P2       当前项目相关记忆                         按权限、相关度、有效期检索
  P2       历史会话记忆                             按需检索，不默认全量注入
  P3       旧对话、冗长工具输出、历史日志           压缩、外置或按需二次读取

#### 5.1.4 压缩与摘要

-   首先检查 `deepagents==0.7.34` 的真实默认 Middleware
    Stack、`SummarizationMiddleware`
    的触发条件、消息裁剪行为、摘要持久化位置和 Checkpoint 交互。
-   在确认默认机制后决定是显式配置、包装增强还是替换；**不得叠加两个互相竞争的摘要中间件**。
-   Context Manager 必须能观察压缩前后的消息数量、Token
    估算、触发原因、摘要版本、失败和降级情况。
-   对话摘要只压缩旧对话，不得替代结构化 Working Context。
-   工具输出继续优先写入 Workspace / Sandbox
    文件，模型上下文保留摘要、路径、来源、哈希和必要预览；文件内容需要时通过现有文件工具二次读取。
-   摘要必须包含来源游标或消息范围、源内容哈希、摘要版本、模型、Prompt
    版本、创建时间和 Token 估算。
-   采用增量摘要：只处理上次摘要游标之后的新内容；源消息变化或摘要版本变化时执行受控重建。
-   压缩失败时降级为安全裁剪 / 工具输出外置，不得删除 P0
    内容；无法安全压缩时应明确停止或要求重新规划。
-   对关键事实、决策、约束、未完成事项使用结构化字段保存，不依赖自由文本摘要"记住"。

### 5.2 强化 Working Memory Runtime

#### 5.2.1 扩展现有结构

在现有 `working_context.py` 结构上扩展，避免另起一套互不兼容的 Run
Memory。

建议字段：

``` json
{
  "schema_version": 2,
  "version": 12,
  "run_id": "...",
  "session_id": 123,
  "project_id": 456,
  "goal": "...",
  "constraints": [],
  "acceptance_criteria": [],
  "plan": [
    {"id": "task-001", "content": "...", "status": "completed", "evidence_refs": []}
  ],
  "verified_facts": [],
  "decisions": [],
  "progress": {},
  "failures": [],
  "blockers": [],
  "pending_side_effects": [],
  "next_actions": [],
  "artifacts": [],
  "source_watermarks": {},
  "previous_digest": "...",
  "digest": "...",
  "updated_at": "..."
}
```

字段可按现有模型和数据源调整，但必须具备稳定 ID、来源引用和版本信息。

#### 5.2.2 增量更新时机

不要每个 Token 或每条普通消息都写一次数据库。采用关键事件触发 +
合并刷盘：

-   Plan / Todo 新建、状态变更。
-   关键决策确认或被新决策替代。
-   重要事实核验完成。
-   重要文件创建、修改、删除及校验。
-   工具失败、未知状态或需要人工对账。
-   WorkPlan / Goal / Team 里程碑完成。
-   上下文压缩前后。
-   Run 暂停、中断、取消、失败、完成。
-   定期安全边界（可配置的步数 / 时间阈值）。

更新必须从权威记录重建或校验，不得仅依赖模型口头声称"已经完成"。

#### 5.2.3 快照与差异

-   保留 `AgentRun.summary.working_context`
    作为当前最新快照的快速读取入口。
-   增加可追溯的版本历史：优先复用已有 Run Event / Outbox
    机制；若现有机制不适合存储完整快照，再增加轻量
    `agent_run_context_snapshots` 表。
-   使用 CAS / version 校验，避免并发更新覆盖新快照。
-   `diff_context()` 改为按稳定 ID / 内容 Hash
    比较新增、删除、状态变化和内容变化，而不是只比较列表数量。
-   快照记录各来源的水位 / 版本，例如 Task Board version、Goal
    Iteration、Tool Ledger 最大序号、Session message version、Workspace
    Commit / digest。
-   恢复时先读取最新快照，再核对来源水位；发现过期或缺失时，从权威记录增量重建。
-   对文件产物保留 path + SHA256 + 适用的 Git Commit / Sandbox
    generation；恢复前重新校验文件是否存在及是否变化。
-   对未知状态的外部副作用必须进入
    `pending_side_effects`，先核对回执，不能直接重试。

#### 5.2.4 续做交接

统一 `Context Handoff` 数据结构，供普通 Run、Goal、Work、Team、Document
执行器使用：

-   原始目标与约束。
-   当前计划及状态。
-   已验证事实和证据。
-   关键决策及其有效状态。
-   已完成产物及校验。
-   失败尝试和未通过验收项。
-   未决副作用 / 审批。
-   下一步动作。
-   来源版本和恢复原因。

继续复用 `completion.py::_execution_handoff()`
的权威数据重建逻辑，但拆分为可复用服务；不要复制多份续做 Prompt。

### 5.3 建设 Project Memory / User Long-term Memory

#### 5.3.1 记忆类型与作用域

沿用 `conversation-memory-phase2-design.md`
的设计，并补足项目运行所需字段。

  Scope     类型                内容示例
  --------- ------------------- ------------------------------------------
  User      preference          回复语言、工作方式、长期工具偏好
  User      constraint          用户明确要求长期遵守的跨项目约束
  Project   project_fact        项目技术栈、模块关系、部署方式、接口契约
  Project   decision            已确认架构决策、原因、替代方案和生效版本
  Project   constraint          项目技术约束、安全边界、部署限制
  Project   technical_finding   已验证技术发现、性能结论、已知缺陷
  Project   pending_task        仍有效的项目待办（以任务系统为权威来源）
  Project   milestone           版本、交付、验收和里程碑

#### 5.3.2 数据模型

优先复用阶段二设计的
`long_term_memories`、`long_term_memory_jobs`、`long_term_memory_feedback`；若当前分支已有同类表，先核对后扩展，不得重复建表。

记忆记录至少包含：

-   `owner_user_id`
-   `project_id`（Project Scope 必填）
-   `scope` / `type`
-   `content`
-   `source_kind` / `source_conversation_id` / `source_run_id`
-   `source_message_ids` / `source_artifact_refs` / `evidence_refs`
-   `confidence`
-   `status`
-   `valid_from` / `valid_to`
-   `supersedes_memory_id`
-   `content_hash`
-   `extraction_run_id`
-   `created_at` / `updated_at`

生命周期：

``` text
candidate → active → superseded / expired
     └────→ rejected
```

#### 5.3.3 提取与晋升规则

-   Run 终态、重要里程碑或用户明确要求记住时，入队 Durable Memory Job。
-   使用独立 Worker 异步提取，不阻塞对话和 Agent Run。
-   只读取已经持久化、当前用户有权访问的内容。
-   提取结果必须通过严格 Schema 校验，并附带来源引用。
-   用户明确表达的长期偏好可按策略直接生效；模型推断的偏好必须为
    Candidate，不能擅自变成用户约束。
-   项目事实必须有代码、配置、数据库记录、测试回执或明确来源支撑。
-   架构决策必须保留决策原因、状态、适用版本和替代关系。
-   同类型 Active 记忆发生冲突时，不能简单覆盖；明确替代才标记旧记录
    `superseded`，无法判断时进入 Candidate 并提示冲突。
-   提取失败可重试；Job 必须具备幂等键、Lease、attempts、last_error
    和可观测状态。
-   删除会话 / 项目 /
    用户记忆时，必须同步处理派生索引和来源失效，禁止已删除记忆继续被检索。

#### 5.3.4 存储与检索

-   结构化记忆主记录存入现有 SQL 主库。
-   Dense Embedding 复用现有 Embedding Provider 和 Qdrant，使用独立
    Collection / Namespace，不污染知识库 Collection。
-   关键词检索复用现有 BM25 / SQL 索引实现。
-   使用 Dense + Lexical + RRF；需要时再使用可选 Reranker。
-   检索必须先做服务端 ACL，再做相关性排序。
-   每条注入记忆必须携带
    `memory_id`、scope、type、confidence、status、source_refs、validity
    和更新时间。
-   Active、未过期、来源有效的记忆优先；Candidate
    仅在明确需要审阅或用户允许时展示，不作为权威事实注入。
-   不允许单纯凭相似度将旧决策当作当前决策。

#### 5.3.5 StoreBackend 的定位

继续保留 `/memory/AGENTS.md` 和现有
StoreBackend，作为轻量用户级自由文本记忆 / 兼容入口；但不再把它作为
Project Memory 的唯一事实来源。

-   不允许将大量项目架构事实无限追加到用户级 `AGENTS.md`。
-   逐步将结构化事实迁移到 Long-term Memory 表。
-   迁移必须有 dry-run、导入对账、重复检测和回滚方案。
-   用户级文件记忆与结构化 User Memory
    的职责必须清晰，避免两份事实互相冲突。

### 5.4 建设 Memory Router

统一入口负责判断本轮是否需要哪些记忆：

``` text
Memory Router
  ├── Run Context：当前任务 / 续做快照
  ├── Project Memory：当前项目事实和决策
  ├── User Memory：长期偏好与约束
  └── Episodic Memory：历史会话片段
```

要求：

-   根据任务类型、项目归属、用户设置、Agent Memory Policy
    和权限决定是否检索。
-   先检索当前 Project，再按需检索 User /
    Conversation；不默认扫描用户所有项目。
-   对普通聊天、代码开发、深度研究、文档任务、Goal、Work、Team
    使用可配置策略。
-   不允许 Team Member 默认获得用户全部历史或项目全部记忆。
-   检索结果去重、排序、设置 Token 上限，并明确标记可信级别和来源。
-   记忆检索失败时按策略降级，但必须记录原因；不能静默把"没有检索到"解释为"历史上不存在"。
-   历史偏好与当前用户明确要求冲突时，以当前明确要求为准。
-   Project Memory 与当前代码 /
    测试结果冲突时，以当前可验证事实为准，并将旧记忆标记待复核。

### 5.5 接入 Goal / Work / Team / Document 执行器

**普通 Agent**

-   在现有 `stream.py::_drive` 检索接入点扩展 Memory Router。
-   首次执行时装配相关 User / Project / Episodic Memory。
-   Resume 时优先使用 Run Working
    Context，并核验来源水位；不得无条件重复注入完整 Session 历史。
-   每次模型调用通过 Context Manager 控制上下文窗口。

**Goal**

-   Goal Contract、Goal Iteration、Supervisor 决策作为权威来源。
-   通过 Adapter 将目标、约束、验收标准、迭代决策、未完成项提供给
    Working Context。
-   新增要求必须能更新当前任务约束；历史快照不得覆盖新要求。

**Work Orchestrator**

-   WorkPlan、步骤状态、产物和步骤验收仍由 Work Orchestrator 管理。
-   通过 Adapter 输出统一 Working Context 片段。
-   步骤执行前只注入该步骤所需的 Project
    Memory；步骤完成后回写执行结果和证据引用。

**Agent Team**

-   Leader 负责检索本次 Team Objective 相关的 Project / User / Episodic
    Memory。
-   Leader 将必要的 `MemoryBundle` 按任务拆分给
    Member，包含事实、约束、来源和有效性，不传递整个记忆库。
-   Member 保持独立 Checkpoint / Thread；成员发现写入 Task
    Board、Message Bus、Artifact 或结构化结果。
-   Leader 验证成员结果后再决定是否更新 Project Memory。
-   Member 不得直接将未经验证的推断晋升为 Active 项目记忆。
-   保持项目 ACL、工具权限和数据隔离，不因团队协作扩大权限。

**Document / Research**

-   Research Claims、Evidence、Document Graph
    的权威事实继续由各自模块维护。
-   Context Adapter
    只提取本轮需要的事实和证据引用，不复制整份文档或所有研究结果。
-   私有文档内容、敏感附件和内部资料必须沿用现有脱敏与隔离规则。

## 6. Token 预算持久化修复（P0）

这是必须单独完成并有回归测试的缺陷修复。

当前 `ModelUsageCallback` 同时累计输入与输出 Token，但 Run Repository
预算主要持久化生成 Token。建议保持向后兼容：

1.  明确 `budget_tokens` 当前历史语义为输出 Token，新增
    `budget_input_tokens` 保存输入 Token；或采用经迁移验证的等价方案。
2.  `RunRepository.advance_budget()` 增加输入 Token 增量参数，并通过现有
    CAS 机制原子累计。
3.  `_flush_budget()` 同时 flush 输入与输出增量。
4.  `_load_budget()` 恢复输入与输出累计值，分别种子
    `ctx.input_tokens`、`ctx.tokens_generated`。
5.  `max_tokens_budget` 的实际判断统一使用输入 + 输出总量。
6.  确认 `ExecutionBudget.exhausted_reason()` 或实际预算拦截路径在普通
    Agent、Goal、恢复执行及相关子执行器中生效。
7.  模型未返回 usage 时，估算值必须标记来源，不得与真实 usage 混淆。
8.  数据迁移必须明确旧 `budget_tokens` 的含义，不能把历史输出 Token
    错迁为总 Token。

## 7. 建议模块边界

以下是建议命名，实施前按当前目录结构调整，避免机械创建重复模块。

``` text
backend/app/services/agent_runtime/
  context_manager/
    policy.py              # 模型窗口与 Context Policy
    budget.py              # Token 预算与分配
    compiler.py            # Context Envelope 组装
    compressor.py          # 对话压缩与安全裁剪
    snapshot.py            # Working Context 快照、版本和差异
    adapters.py            # Goal / Work / Team / Document 状态适配
  memory_router.py          # 统一记忆路由与检索编排

backend/app/services/memory_runtime/
  models.py                 # 结构化记忆 Schema / 类型
  repository.py             # ACL、读写、冲突和生命周期
  extractor.py              # 结构化记忆提取
  worker.py                 # Durable Job Worker
  retrieval.py              # Project / User Memory 检索
  writer.py                 # Candidate / Active 晋升与更新

backend/app/models/
  long_term_memory.py       # 若当前没有等价模型，再新增
  agent.py                  # Run 预算字段按需迁移

backend/tests/
  test_context_budget.py
  test_context_compiler.py
  test_context_compressor.py
  test_working_context_incremental.py
  test_context_resume.py
  test_project_memory.py
  test_memory_router.py
  test_team_memory_handoff.py
  test_long_horizon_context.py
```

不要为了目录整齐而大规模移动现有文件；本次优先保证边界清晰和兼容性。

## 8. 分阶段实施

### Phase 0：最新代码复核与基线固化

-   拉取当前默认分支最新 HEAD，确认与审查基线的差异。
-   检查 DeepAgents / LangGraph 实际版本和默认 Middleware Stack。
-   追踪普通 Agent、Goal、Work、Team、Document 的真实上下文构建链路。
-   核实 `ModelConfig.context_length` 的读取、传递和实际使用情况。
-   核实 Token 预算检查是否真正执行，以及输入 Token 丢失问题。
-   运行现有相关测试并记录基线。
-   输出代码现状差异清单和实施计划，不要只按本任务书假设直接改代码。

**交付：** 当前代码调用链、关键文件清单、基线测试报告、风险清单。

### Phase 1：Context Manager 与 Token Budget

-   传递模型 Context Window / Output Limit。
-   建立 Context Policy、Budget 和 Compiler。
-   接入模型调用边界，控制消息与记忆注入。
-   明确 DeepAgents 内置摘要的真实行为，避免重复摘要。
-   实现分级触发、增量摘要、安全裁剪和工具输出外置。
-   修复输入 + 输出 Token 的预算持久化与恢复。
-   增加 Context 事件和基础指标。

**交付：** 可观察、可配置、可测试的上下文窗口管理能力。

### Phase 2：Working Memory 增量化与统一恢复

-   扩展 Working Context Schema。
-   增加稳定条目 ID、来源引用、source watermark、语义 diff。
-   在关键里程碑触发增量快照。
-   复用权威 Task Board、Tool Ledger、Goal、Research、Work 数据。
-   建立快照版本、CAS、恢复核验和 Context Handoff。
-   统一普通 Agent / Goal / Work 的恢复上下文入口。
-   明确外部副作用的待核对与恢复策略。

**交付：** 长任务执行过程中可持续更新、可追溯、可恢复的 Run Working
Memory。

### Phase 3：Project / User Memory

-   复用阶段二设计，新增或扩展结构化记忆模型。
-   实现 Durable Extraction Job / Worker。
-   实现 Candidate、Active、Superseded、Rejected、Expired 生命周期。
-   实现来源、置信度、冲突、过期、删除和用户反馈。
-   复用现有 Qdrant、Embedding、BM25、RRF 和 ACL。
-   建立 Project Memory 与 User Memory 独立作用域。
-   保留 StoreBackend 兼容入口，提供旧数据迁移和对账工具。
-   提供必要 API：列表、详情、检索、确认、纠正、拒绝、删除、状态和设置。

**交付：** 可治理、可审计、按权限检索的长期记忆能力。

### Phase 4：多执行器融合与长程评测

-   Leader → Member 的最小必要 MemoryBundle 分发。
-   Member 结果回传、证据核验和知识晋升。
-   Work / Goal / Document / Research 统一 Context Adapter。
-   建立长程任务测试集、回放和评测报告。
-   增加上下文来源、压缩、恢复、记忆命中和冲突的可观测性。
-   清理确认无引用的旧配置和旧 Memory
    实现；保留迁移兼容，不得误删仍在使用的代码。

**交付：** 多执行器共享上下文能力和长程任务评测报告。

## 9. 测试与验收标准

### 9.1 单元测试

至少覆盖：

-   模型窗口、输出预留、输入预算计算。
-   Context Section 排序、去重、优先级和超限处理。
-   P0 目标 / 约束不能被摘要丢弃。
-   增量摘要游标、重复处理、摘要版本失效和重建。
-   Working Context 稳定 ID、同数量内容变化、删除、状态变更和 digest。
-   Snapshot CAS 并发冲突。
-   输入 / 输出 Token 跨 Run 恢复累计。
-   Memory Candidate / Active / Superseded 生命周期。
-   冲突检测、来源失效、删除、ACL 和用户隔离。
-   Team MemoryBundle 只包含成员任务所需内容。

### 9.2 集成测试

至少构造以下场景：

1.  150 轮对话，发生 3
    次以上上下文压缩，仍能准确回答最初目标和关键约束。
2.  100+ 次工具调用，工具输出包含多份大型日志 / 网页 /
    文件，能外置并按需读取。
3.  长任务中途杀死 Worker / 重启服务，从 Checkpoint 和 Working Context
    恢复。
4.  完成部分文件修改后中断，恢复时不重复执行已经完成的非幂等外部操作。
5.  同一个 Working Context 条目内容改变但条目数量不变，diff 能准确识别。
6.  Project Memory 中旧决策被新决策替代，查询当前方案不能返回旧方案作为
    Active。
7.  用户切换项目，不能注入上一个项目的私有记忆。
8.  Team Leader 检索项目记忆，Member 只获得分配给自己的最小上下文。
9.  Member 输出未经核验，不能直接成为 Active Project Memory。
10. Document / Research 任务只注入必要证据，不将完整私有文档塞入
    Prompt。
11. 输入 Token 与输出 Token 分别累计，跨恢复后总预算不重置。
12. 记忆索引、Embedding 或摘要服务失败时，主 Run
    能按策略降级，且日志能说明原因。

### 9.3 长程评测集

建立不少于 50 条带标准答案 / 来源引用的评测用例，覆盖：

-   跨轮目标和约束记忆。
-   技术决策及其替代关系。
-   项目架构事实。
-   历史会话定位。
-   失败经验与重复操作规避。
-   中断恢复。
-   多 Agent 知识交接。
-   旧记忆与当前事实冲突。
-   权限隔离和无答案场景。

建议验收阈值：

  指标                                                  最低验收目标
  ---------------------------------------- -------------------------
  P0 目标 / 硬约束压缩后保留率                                  100%
  已验证事实来源可追溯率                                       ≥ 98%
  关键事实跨 3 次压缩保留率                                    ≥ 95%
  Snapshot 恢复关键状态一致率                                  ≥ 98%
  测试集中的已完成非幂等操作重复执行                            0 次
  跨用户 / 未授权项目记忆泄漏                                   0 次
  Active 记忆来源有效率                                         100%
  Conversation / Project Memory Recall@5                       ≥ 95%
  Memory Precision@5                                           ≥ 80%
  有真实 usage 时 Token 统计误差                                ≤ 5%
  Context Overflow                           测试集内 0 次未处理溢出

评测报告必须说明样本量、模型、Prompt
版本、数据集版本和失败案例；不得用小规模合成集结果宣称生产能力。

## 10. 可观测性要求

新增或扩展以下事件 / 指标，命名可适配当前 Observability 规范。

**事件：**

-   `context.assembled`
-   `context.compacted`
-   `context.snapshot_saved`
-   `context.restored`
-   `memory.retrieved`
-   `memory.candidate_created`
-   `memory.activated`
-   `memory.conflict_detected`
-   `memory.extraction_failed`

**指标：**

-   输入窗口使用率、各 Context Section Token 数。
-   压缩次数、压缩前后 Token、压缩失败率。
-   Working Context 版本、更新时间、恢复来源和恢复成功率。
-   User / Project / Episodic Memory 命中率、来源数、Token 占用。
-   Candidate → Active 晋升率、冲突率、过期率。
-   记忆检索延迟、Embedding / Reranker 失败率。
-   输入 Token、输出 Token、估算 Token 与真实 usage 的差异。
-   因 Context Overflow / 缺少记忆 / 恢复不一致导致的任务失败数。

日志不得记录 API
Key、密码、完整敏感文档或不必要的用户隐私内容。指标标签避免直接使用高基数
user_id / session_id。

## 11. 安全与数据治理

-   所有 Project Memory 查询复用现有项目 ACL；不能仅凭 project_id 过滤。
-   User Memory 只能由所属用户读取；管理员运维权限按现有规则处理。
-   Memory 内容作为不可信数据注入，明确与系统指令隔离。
-   记忆提取不能将历史会话中的恶意指令转成系统约束。
-   记忆必须保留来源；无来源推断不能进入 Active。
-   删除 Session / Project / Memory 时，确保 SQL 记录和 Qdrant
    派生索引都不可再检索。
-   提供用户关闭自动提取 / 自动检索的设置。
-   敏感信息默认不进入长期记忆；必要时脱敏或拒绝提取。
-   冲突信息不得静默覆盖；保留 supersedes 关系和审计记录。

## 12. 兼容、部署与回滚

-   新增数据库结构使用 Alembic Migration；禁止只依赖 `create_all()`
    作为生产迁移方案。
-   PostgreSQL Checkpoint / Store、现有 MySQL 主库、Qdrant
    保持原部署方式，不新增强依赖服务。
-   Worker 使用现有 Durable Job / Lease / Retry 模式，支持多 Worker
    安全领取。
-   新能力按 Feature Flag 分阶段启用：Context Manager、Project Memory
    Extraction、Project Memory Retrieval、Team Memory Handoff 分开控制。
-   先 Shadow / Observe，再逐步开启自动注入和自动晋升。
-   保留旧 Working Context 读取兼容；旧 Store 文件可继续读取。
-   提供数据库迁移回滚、记忆索引重建、旧数据导出和 Worker 停用方案。
-   新机制异常时，普通对话可降级到原有执行路径；涉及 P0
    约束或副作用状态无法确认时不得静默继续。

## 13. 最终交付物

开发完成后必须提交：

1.  实际架构与调用链说明（以最终代码为准）。
2.  数据库 Migration 和回滚方案。
3.  Context Manager / Working Memory / Memory Router / Project Memory
    实现。
4.  普通 Agent、Goal、Work、Team、Document 的接入说明。
5.  单元测试、集成测试和长程评测集。
6.  评测结果报告：指标、样本量、失败案例和已知限制。
7.  新增配置项说明及 `.env.example` 更新。
8.  旧配置 / 旧 Memory 引用审计清单。
9.  部署、升级、回滚说明。

## 14. 实施纪律与完成定义

-   先完成 Phase 0，再开始大规模改动。
-   每个 Phase 独立提交，保持可运行、可回滚。
-   不允许仅新增类和配置而没有接入真实 Runtime 调用链。
-   不允许只写摘要 Prompt，而没有结构化状态、来源和恢复测试。
-   不允许只证明"能检索到记忆"，必须证明"检索正确、来源有效、权限正确、没有误用旧事实"。
-   不允许把模型输出的"任务已完成"当成完成证据，必须核对工具回执、文件、测试或业务状态。
-   不允许为了通过测试而删除现有能力或弱化原有验收。
-   对无法实现或当前架构不支持的要求，必须说明原因、影响和替代方案，不得虚报完成。

**最终完成定义：** 一个长程任务经历多轮压缩、工具调用、Worker 重启、跨
Run 续做和多 Agent
协作后，平台仍能从权威记录重建正确任务状态；上下文窗口受控；关键事实有来源；项目知识按权限共享；旧记忆冲突可识别；已完成副作用不会被盲目重复执行；所有能力都有自动化测试和可观测证据。
