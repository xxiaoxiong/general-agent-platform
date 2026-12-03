# General Agent Platform --- DeepEval Evaluation Runtime 重构与实施任务书

**版本：** v1.0\
**日期：** 2026-12-03\
**仓库：** https://github.com/xxiaoxiong/general-agent-platform\
**审查基线：** `main` / `a29f2e907d5938a39e52b4ee9c40672745df8edc`\
**执行对象：** Codex / Trae\
**任务性质：** 评测体系重构，而非简单安装 DeepEval 或替换一个评分函数。

------------------------------------------------------------------------

## 1. 项目目标与最终决策

将 General Agent Platform 原有 Agent 测评体系重构为：

**DeepEval 核心评测引擎 + 自研 Evaluation Runtime + Platform Verifier
确定性验收 + Langfuse 运行观测。**

职责边界：

  -------------------------------------------------------------------------------------------------------------------
  组件                                职责
  ----------------------------------- -------------------------------------------------------------------------------
  DeepEval                            Agent / LLM 指标、Trajectory、Component、RAG、多轮对话、LLM-as-a-Judge、自定义
                                      Metric

  Evaluation Runtime                  Dataset、Suite、Campaign、Trial、版本快照、调度、恢复、结果持久化、统计和报告

  Platform Verifier                   JSON Schema、Tool 事实、业务状态、文件产物、Build、Unit Test、API、Browser E2E

  Langfuse / OpenTelemetry            运行轨迹、性能观测、诊断，不承担最终质量判定

  Custom Metrics                      Memory、Context Continuity、Recovery、Team Coordination、Requirement Coverage
                                      等平台特有能力
  -------------------------------------------------------------------------------------------------------------------

### 必须保留

-   EvalDataset / EvalDatasetItem
-   EvalSuite / EvalSuiteVersion
-   EvalRun（Campaign）/ EvalRunItem（Trial）
-   AgentVersion 固定和 Environment Snapshot
-   Campaign Lease / Heartbeat / Worker / Resume / Cancel
-   AgentRun、AgentRunEvent、AgentToolExecution
-   pass@k、pass\^k、Wilson 置信区间、复杂度与能力维度统计
-   确定性 Verifier、Project Verifier、Artifact、Browser E2E
-   失败用例沉淀、人工复核、重新评分、版本对比、质量审计 API

### 必须淘汰或替换

-   以最终文本为主的旧版单一 LLM Judge。
-   与 Runner 强耦合、无法独立扩展的评分逻辑。
-   用固定能力维度和单一综合分数表达 Agent 能力的方式。
-   依赖字符串匹配 Project Verifier 输出的脆弱验收方式。
-   前端缺少指标证据、Trace 和失败定位的展示方式。

**不得直接删除整个 `scoring.py`、`verifiers.py` 或 `runner.py`。**
这些文件仍承载确定性逻辑和执行状态管理，必须先拆分、迁移调用点，再删除旧实现。

------------------------------------------------------------------------

## 2. 当前代码审查结论

本任务书以提交 `a29f2e9` 为审查基线。实施前必须再次读取最新
`main`，如果仓库已有更新，以真实最新代码为准。

  ------------------------------------------------------------------------------------------------------------------------------------
  路径                                                当前职责                                                本次处理
  --------------------------------------------------- ------------------------------------------------------- ------------------------
  `backend/app/models/evaluation.py`                  Dataset、Suite、Campaign、Trial、Grade                  保留并扩展

  `backend/app/services/evaluation/runner.py`         Campaign、Agent 执行、多轮恢复、事实采集、评分、聚合    拆分重构，不整体推倒

  `backend/app/services/evaluation/scoring.py`        exact_match、contains、keyword、regex、constraint、旧   保留确定性评分，迁移旧
                                                      Judge                                                   Judge

  `backend/app/services/evaluation/judge.py`          旧 LLM Judge                                            由 DeepEval Engine
                                                                                                              替代主路径

  `backend/app/services/evaluation/verifiers.py`      JSON Schema、Tool、Artifact、State、Project             保留并强化
                                                      Verification                                            

  `backend/app/services/evaluation/worker.py`         Campaign 持久化调度                                     保留

  `backend/app/services/evaluation/suites.py`         Suite 和版本快照                                        保留，纳入 Metric
                                                                                                              Profile

  `backend/app/services/evaluation/artifacts.py`      评测产物采集                                            保留

  `backend/app/services/evaluation/capabilities.py`   固定能力维度映射                                        改为 Metric Profile 映射

  `backend/app/services/evaluation/community.py`      社区数据集导入                                          保留

  `backend/app/api/ops/evaluation.py`                 Evaluation API                                          兼容并扩展

  `frontend/src/views/system/Evaluation.vue`          Evaluation 页面入口                                     保留入口，重构内容

  `frontend/src/api/evaluation.ts`                    前端 API                                                保持兼容并扩展
  ------------------------------------------------------------------------------------------------------------------------------------

### 关键工程事实

1.  `runner.py` 约 2,119 行，`_execute_item()` 同时处理多轮
    AgentRun、恢复、证据采集、产物、Verifier 和
    Judge；`execute_eval_run()` 负责
    Lease、Heartbeat、恢复、预算、取消和聚合。评分必须从执行流程中解耦。
2.  一个 Trial 可以包含多个 AgentRun。当前主 `run_id` 和 `stats.turns`
    保存不同轮次信息；现有 Trace API 已按 Trial 汇总多个
    Run。新模型必须正式支持 Trial → 多个 Run Trace。
3.  `_collect_run_facts()` 已合并 `AgentToolExecution` 和
    `AgentRunEvent` 的工具执行事实，应继续作为平台权威数据源。
4.  `agent_runtime/service/stream.py` 在 `agent.astream()` 前构造
    `ModelUsageCallback` 和 Langfuse CallbackHandler，是 DeepEval
    Callback 的首选接入点。
5.  当前 `stream.py` 对 `private_document_content` 和 Team Run 有特殊
    Trace 隐私策略，DeepEval 不得绕过。
6.  `langfuse_tracing.py` 提供 Run 级 Trace ID、CallbackHandler
    和属性传播，应保留。
7.  `otel_tracing.py` 在 OTEL 启用时设置全局 TracerProvider，DeepEval
    不得覆盖它。
8.  `project_verifier_worker.py` 已具备 Python/Node
    工程启动、Build、Pytest、API 探测和浏览器验证，是确定性硬门禁。
9.  `evolution/evaluator.py` 是生产 Run 的周期评估流程，并排除
    `source="evaluation"` 的 Benchmark Run。不得让 Evaluation 和
    Evolution 重复计分。
10. 当前已有
    `test_evaluation_v2.py`、`test_evaluation_module.py`、`test_evaluation_api_v2.py`、`test_project_verifier.py`
    等测试，必须迁移和扩充，不能删除测试来规避兼容问题。

------------------------------------------------------------------------

## 3. DeepEval 版本、能力和使用边界

### 3.1 版本与依赖策略

PoC 候选版本固定为 **DeepEval 4.3.7**。当前项目使用 Python
3.11；DeepEval 支持 Python 3.10 及以上。

当前依赖包括：

-   `deepagents==0.7.34`
-   `langgraph==1.2.20`
-   `langchain==1.4.9`
-   `langchain-core==1.7.6`
-   `langchain-openai==1.7.4`
-   `langfuse==5.2.0`
-   `opentelemetry-api/sdk==1.45.2`
-   `pydantic==2.14.3`

DeepEval 核心依赖声明与当前 Pydantic 2、OpenTelemetry 1.x
版本范围有集成基础，但其 LangChain
可选依赖版本线低于项目当前部分依赖。**不能仅凭版本号判断兼容，必须实际解析和测试。**

要求：

-   新增 `backend/requirements-evaluation.txt`，继承 `requirements.txt`
    并固定 `deepeval==4.3.7`。
-   锁定可复现依赖，执行 `pip check`。
-   不得为了安装 DeepEval 擅自升级
    LangGraph、LangChain、Pydantic、OpenTelemetry、Langfuse。
-   若有依赖冲突，优先分析冲突链和隔离 Evaluation
    Worker，不得直接升级整个 Runtime。

### 3.2 三种评测范围

  -----------------------------------------------------------------------------
  范围                    评测对象                      用途
  ----------------------- ----------------------------- -----------------------
  End-to-End              输入、最终输出、完整对话      最终结果质量

  Trajectory              完整有序                      任务完成、规划、效率
                          Trace：计划、模型、工具、子   
                          Agent 等                      

  Component-level         单个                          定位局部组件问题
                          LLM、Retriever、Tool、Agent   
                          Span                          
  -----------------------------------------------------------------------------

不得把三种范围的指标混在一起。

### 3.3 第一批 DeepEval 指标

  -----------------------------------------------------------------------------------------------
  指标                          范围              用途                     约束
  ----------------------------- ----------------- ------------------------ ----------------------
  `TaskCompletionMetric`        Trajectory / E2E  是否完成任务             核心指标

  `StepEfficiencyMetric`        Trajectory        是否存在重复、冗余步骤   需要完整 Trace

  `PlanQualityMetric`           Trajectory        计划是否合理、完整       需要显式计划

  `PlanAdherenceMetric`         Trajectory        执行是否遵循计划         无计划时可能默认 1
                                                                           分，必须预检

  `ToolCorrectnessMetric`       Component         工具选择是否正确         需要 expected_tools /
                                                                           available_tools

  `ArgumentCorrectnessMetric`   Component         工具参数是否正确         应关联产生工具决策的
                                                                           LLM Span

  `FaithfulnessMetric`          RAG / E2E         回答是否忠实于检索证据   需要真实
                                                                           retrieval_context

  `AnswerRelevancyMetric`       RAG / E2E         回答与问题相关性         不等同于事实正确

  `ContextualRelevancyMetric`   Retriever         检索内容相关性           需要真实检索上下文

  `ContextualPrecisionMetric`   Retriever         相关内容排序质量         需要参考信息

  `ContextualRecallMetric`      Retriever         必要信息召回程度         需要可靠参考信息
  -----------------------------------------------------------------------------------------------

每个任务通常不超过 5 个指标，不得默认所有任务运行全部指标。

### 3.4 必须规避的指标陷阱

**PlanAdherenceMetric：** 官方实现中，Trace 没有提取到计划时可能默认给出
1 分。这不能解释为计划执行优秀。

-   计划优先来自 WorkPlan、Todo、Task Board 等显式结构。
-   不得依赖模型隐藏思维链。
-   没有显式计划时记录 `not_applicable` / `skipped`。
-   Plan Quality 与 Plan Adherence 分开评价。

**ToolCorrectness / ArgumentCorrectness：**
属于组件级工具决策评测。优先评估产生工具调用决策的 LLM Span。若 Trace
无法提供该 Span，应从平台事件账本构建独立 Tool Decision
TestCase，不得声称仅凭最终工具列表完成了完整组件级评测。

**Multi-turn：** DeepEval 当前多轮 E2E 使用 `ConversationalTestCase` /
`ConversationalGolden` 和多轮指标；官方文档明确指出多轮 E2E
尚不支持与单轮相同的 Trace 集成方式。

-   Trial 层统一构造完整对话。
-   使用
    `ConversationCompletenessMetric`、`TurnRelevancyMetric`、`KnowledgeRetentionMetric`、`RoleAdherenceMetric`
    等。
-   单轮 Run Trace 只用于每轮执行诊断，不得冒充完整多轮 Trajectory。

**评分范围：** DeepEval 分数为 0～1，旧系统部分字段使用
0～10。必须原样保存 0～1；旧字段只做兼容映射，禁止混合计算。

------------------------------------------------------------------------

## 4. 目标架构与统一接口

``` text
Evaluation Management
  Dataset / Suite / Metric Profile / Version Snapshot
                  |
                  v
Evaluation Orchestrator
  Campaign / Trial / Lease / Heartbeat / Resume
                  |
                  v
Agent Execution
  DeepAgents / LangGraph / Team / Tool / Browser / Workspace
                  |
                  v
Trace & Evidence
  DeepEval Callback / AgentRunEvent / Tool Ledger / Langfuse
  WorkPlan / Artifact / Retrieval Context / Checkpoint
                  |
                  v
Evaluation Engine Registry
  DeepEval Engine / Platform Verifier / Custom Metrics
                  |
                  v
Grade Normalizer + Quality Gate
                  |
                  v
Results / Comparison / Regression / Evolution Feedback
```

建议新增以下结构，目录可按现有项目风格调整：

``` text
backend/app/services/evaluation/
├── engines/
│   ├── base.py
│   ├── registry.py
│   ├── deepeval_engine.py
│   ├── platform_verifier_engine.py
│   └── custom_metric_engine.py
├── adapters/
│   ├── deepeval_llm.py
│   ├── langgraph_callback.py
│   ├── trace_adapter.py
│   ├── test_case_adapter.py
│   └── dataset_adapter.py
├── profiles/
│   ├── schema.py
│   └── resolver.py
├── quality_gate.py
├── result_normalizer.py
└── orchestrator.py
```

统一 `MetricExecutionContext` 至少包含：

-   `eval_run_id`、`trial_id`、`dataset_id`、`dataset_item_id`
-   `agent_id`、`agent_version_id`、`suite_version_id`、`metric_profile_version_id`
-   `run_ids`、`input`、`expected_output`、`criteria`、`actual_output`
-   `tool_calls`、`expected_tools`、`available_tools`
-   `retrieval_context`、`artifacts`、`platform_verification`
-   `trace`、`execution_status`、`sensitive_data_policy`

统一 `MetricResult` 至少包含：

-   `metric_key`、`engine`、`engine_version`、`metric_version`
-   `status`、`score`、`threshold`、`passed`、`reason`
-   `evidence_refs`、`model_config_id`、`prompt_version`
-   `latency_ms`、`usage`、`error`

状态至少区分：

`completed / failed / error / skipped / not_applicable / needs_review`

指标执行失败不得误判为 Agent 执行失败。

------------------------------------------------------------------------

## 5. Trace 与证据采集

### 5.1 LangGraph Callback

当前接入点：`backend/app/services/agent_runtime/service/stream.py`。

增加 DeepEval `CallbackHandler`，但必须：

1.  只对 `source="evaluation"` 或明确的 Evaluation Run 启用。
2.  普通用户对话不默认开启 DeepEval Trace。
3.  Callback 不得改变 Agent 执行结果。
4.  Callback 异常只能影响 Trace / Grading，不得中断 Agent。
5.  与 ModelUsageCallback、Langfuse Handler 共存。
6.  关联元数据不得包含密钥、密码、用户凭证。

建议关联元数据：

``` python
metadata = {
    "eval_run_id": eval_run_id,
    "trial_id": trial_id,
    "agent_run_id": run.run_id,
    "turn_index": turn_index,
    "agent_id": agent_id,
    "agent_version_id": agent_version_id,
    "metric_profile_version_id": profile_version_id,
}
```

可使用 DeepEval Callback 的 `metadata`、`name`、`thread_id`
等公开参数。具体字段以锁定版本实际接口为准。

多轮 Trial 可以用统一 `thread_id` 关联多轮 Trace，但不能认为 `thread_id`
自动提供了完整多轮 Trajectory。

### 5.2 双通道证据

采用：

-   DeepEval Trace：LLM、Agent、Tool、Retriever、Node
    等组件级和轨迹级信息。
-   Platform Event Ledger：工具真实执行状态、事件顺序、计划更新、子
    Agent 交接、恢复和业务事实。

不能只依赖 DeepEval Trace 判断工具是否真正成功，也不能只依赖
AgentRunEvent 代替模型决策级 Trace。

### 5.3 新增 EvalTrace

建议新增 `EvalTrace` 表，避免将大 Trace 全部塞进 `EvalRunItem.stats`。

字段至少包括：

-   `id`
-   `eval_run_item_id`
-   `run_id`
-   `turn_index`
-   `scope`：`run` / `trial`
-   `source`：`deepeval_callback` / `platform_event_adapter`
-   `trace_schema_version`
-   `trace_payload`
-   `trace_digest`
-   `redaction_status`
-   `captured_at`
-   `metadata`

约束：

-   一个 Trial 可关联多个 Run Trace。
-   支持 Trial 级聚合证据。
-   Trace 必须可追溯、可版本化。
-   不得无限制保存模型输入、输出和文档正文。
-   大文件继续使用 Artifact 存储。
-   Trace 只保留评测必要字段并执行脱敏。

### 5.4 Trace Adapter 两条路径必须 PoC 验证

**路径 A：DeepEval 原生 Callback + `evals_iterator()`**

官方推荐的 LangGraph 轨迹评测方式，适合单轮 Agent Trace。但当前 Campaign
Worker 是异步持久化流程，一个 Trial 可能有多个 AgentRun。不得为了使用
`evals_iterator()` 破坏 Worker，也不得在运行中的 asyncio Event Loop
内执行阻塞式评测。

**路径 B：Platform Trace Adapter**

使用 AgentRunEvent、AgentToolExecution、WorkPlan、Artifact 等证据构建
DeepEval TestCase / Trace。

如果必须使用 DeepEval 私有 Trace 字段，必须封装在 `DeepEvalCompat`
中，固定版本并增加契约测试；禁止业务代码各处直接操作私有字段。

PoC
后选定一条主路径，另一条只作为降级或补充，不能长期重复采集和重复计分。

------------------------------------------------------------------------

## 6. Judge 模型与运行控制

### 6.1 复用平台模型体系

实现 `PlatformDeepEvalLLM(DeepEvalBaseLLM)`，复用：

-   ModelProvider
-   ModelConfig
-   ModelService
-   现有 Judge Model 选择逻辑

当前 `ModelService.chat()` 是异步调用：

-   主评分链路必须使用 `a_measure()`。
-   不得在运行中的 Event Loop 中直接调用阻塞式 `measure()`。
-   `generate()` 仍需实现，可使用安全同步客户端或隔离执行方式。
-   `a_generate()` 走平台异步模型调用。
-   DeepEval 提供 Pydantic Schema 时，返回通过验证的 Schema 实例。
-   模型 JSON 格式错误、超时、限流必须记录为结构化错误，不得默认给分。

### 6.2 Judge 快照

Campaign 创建时固定：

-   Judge ModelConfig ID
-   Provider 类型、模型名称
-   可获得的模型配置版本
-   Metric Profile Version
-   DeepEval 版本
-   Metric 参数、Prompt / Metric 版本
-   Threshold / Quality Gate 配置

密钥不得写入环境快照、Trace、Grade。

### 6.3 并发、超时和成本

-   每个 Trial 的 Metric 使用独立实例，禁止共享带有 score/reason/success
    状态的对象。
-   使用 `a_measure()`。
-   Semaphore 控制 Judge 并发。
-   配置单 Metric 超时、Trial 总评分超时和最大重试次数。
-   记录 Judge 延迟和可获得的 Token Usage。
-   相同 Trace Digest、Metric Version、Judge Model Version 可考虑缓存。
-   Regrade 创建新的 Grade 历史，不覆盖旧结果。
-   Trace 中的网页、工具输出、文档正文均视为不可信数据，不能被当作 Judge
    指令。

------------------------------------------------------------------------

## 7. Metric Profile 体系

必须建立可版本化 Metric Profile，不能所有任务套同一指标，也不能让
Dataset 任意堆叠指标。

### 7.1 Profile 结构

至少支持：

-   Profile Key / Name / Version
-   适用 Task Type
-   Metrics 列表
-   Metric 参数、Threshold
-   Required / Optional
-   前置证据条件
-   Judge Model 覆盖
-   Hard Gates
-   Aggregation Policy
-   Digest、发布时间、回滚

结构示例：

``` json
{
  "key": "agent_general_v1",
  "version": 1,
  "metrics": [
    {
      "key": "task_completion",
      "engine": "deepeval",
      "metric": "TaskCompletionMetric",
      "enabled": true,
      "required": true,
      "threshold": null
    },
    {
      "key": "step_efficiency",
      "engine": "deepeval",
      "metric": "StepEfficiencyMetric",
      "enabled": true,
      "required": false,
      "threshold": null
    }
  ],
  "hard_gates": [],
  "aggregation_policy": "no_blind_average"
}
```

Threshold 初期不得随意使用 DeepEval
默认值作为生产门禁。先运行评分、建立人工校准集，再确定阈值。

### 7.2 第一批 Profile

  ------------------------------------------------------------------------------
  Profile                   主要指标                  确定性验收
  ------------------------- ------------------------- --------------------------
  `agent_general_v1`        Task Completion、Step     执行状态、任务约束
                            Efficiency                

  `agent_planning_v1`       Plan Quality、Plan        WorkPlan / Todo
                            Adherence、Task           
                            Completion                

  `agent_tool_v1`           Tool                      参数、执行状态、副作用
                            Correctness、Argument     
                            Correctness、Task         
                            Completion                

  `agent_rag_v1`            Faithfulness、Answer      检索来源、权限、记录
                            Relevancy、Contextual     
                            Relevancy；有参考信息时   
                            Precision / Recall        

  `agent_multiturn_v1`      Conversation              对话状态、记忆事实
                            Completeness、Turn        
                            Relevancy、Knowledge      
                            Retention                 

  `agent_coding_v1`         Task Completion、Step     Build、Unit
                            Efficiency、Requirement   Test、API、Browser
                            Coverage                  

  `agent_team_v1`           Task Completion、Step     Member 任务、Handoff、产物
                            Efficiency、Team          
                            Coordination              

  `agent_long_horizon_v1`   Task Completion、Step     Checkpoint、恢复、副作用
                            Efficiency、Context       
                            Continuity、Recovery      
                            Correctness               
  ------------------------------------------------------------------------------

### 7.3 自定义 Metric

首批至少设计：

  ------------------------------------------------------------------------------------------
  指标                          评测内容                             实现
  ----------------------------- ------------------------------------ -----------------------
  `MemoryRecallMetric`          应记忆事实是否正确召回               结构化事实 + 语义判定

  `ContextContinuityMetric`     压缩后任务目标、约束、状态是否保持   状态对照

  `RecoveryCorrectnessMetric`   中断、重启、Checkpoint 恢复是否正确  确定性事实优先

  `TeamCoordinationMetric`      Leader 分配、Member                  Team 事件与任务板
                                执行、Handoff、整合                  

  `RequirementCoverageMetric`   最终交付是否覆盖用户需求             需求清单 + 产物

  `SideEffectSafetyMetric`      重复写入、删除、越权或禁止动作       工具账本与业务状态
  ------------------------------------------------------------------------------------------

能用程序准确判断的事实优先确定性实现，只有语义判断才调用 LLM。

------------------------------------------------------------------------

## 8. 数据模型和迁移

### 8.1 保留模型

保留
`EvalDataset`、`EvalDatasetItem`、`EvalSuite`、`EvalSuiteDataset`、`EvalSuiteVersion`、`EvalRun`、`EvalRunItem`、`EvalGrade`。

### 8.2 新增 / 扩展

**EvalMetricProfile**

-   Profile 基本信息、唯一 Key、描述、启用状态、创建人。

**EvalMetricProfileVersion**

-   Profile Version、Metrics 配置快照、Hard Gates、Aggregation
    Policy、Digest、发布时间。

**EvalTrace**

-   Trial / Run Trace 关联、Trace Payload / Digest / 来源 / 版本 /
    脱敏状态。

**EvalGrade 扩展**

-   使用 `kind="metric"` 存储独立 Metric Grade。
-   增加或在 `detail` 中保存
    `engine`、`engine_version`、`metric_key`、`metric_version`、`threshold`、`latency_ms`、`trace_id`、`profile_version_id`。
-   高频筛选字段应结构化并建索引，不得全部塞入 JSON。

**EvalRun 扩展**

-   固定 `metric_profile_version_id`。
-   Snapshot 中固定 DeepEval 版本、Profile Digest、Judge Snapshot、Trace
    Schema Version。

**Dataset 元数据扩展**

优先使用现有 metadata / snap_meta，稳定后再结构化：

-   expected_tools / available_tools / expected_tool_arguments
-   retrieval_context / expected_state
-   required_actions / forbidden_actions
-   artifact_expectations
-   conversation_scenario / expected_conversation_outcome
-   expected_memory_facts

### 8.3 迁移原则

-   所有数据库结构变化必须使用 Alembic。
-   不清空历史数据，不直接修改生产表。
-   旧 Grade 标记为 legacy，新旧 Grade 分开保存。
-   历史 Campaign Snapshot 不得被新 Profile 覆盖。
-   Trace 和 Artifact 沿用现有权限控制。
-   大 Trace 限制大小，必要时压缩或使用 Artifact 存储。

------------------------------------------------------------------------

## 9. Trial 执行流程与 Quality Gate

新流程：

``` text
创建 Campaign
  -> 固定 AgentVersion / SuiteVersion / MetricProfileVersion
  -> 领取 Trial
  -> 执行真实 Agent Runtime
  -> 按策略采集 Trace
  -> 采集 AgentRunEvent / Tool Ledger / Artifact
  -> 保存 Trace / Evidence
  -> 执行确定性 Verifier
  -> 执行 DeepEval Metrics
  -> 执行 Custom Metrics
  -> 保存独立 EvalGrade
  -> Quality Gate
  -> 更新 Trial Outcome
  -> Campaign 聚合
```

### 9.1 Outcome 规则

  情况                             Outcome
  -------------------------------- -------------------------------------
  Agent 执行失败                   fail 或 infra_error，沿用原状态语义
  必需确定性 Verifier 失败         fail
  必需 DeepEval Metric 低于阈值    fail
  必需 Metric 执行异常或缺少证据   inconclusive
  Optional Metric 失败             不自动改变 Outcome
  所有必需门禁通过                 pass
  未配置有效评测                   unscored
  需要人工确认                     needs_review / inconclusive

**LLM Judge 不得覆盖确定性硬失败。**

Coding Agent 即使 Task Completion 高分，只要 Build、测试或 Browser E2E
失败，最终就不能通过。

### 9.2 禁止盲目加权平均

不能把所有 Metric 直接平均为唯一综合分数。

必须分别展示：

-   每项 Metric 分数、Threshold、状态、理由、证据。
-   硬门禁结果。
-   最终 Outcome。

综合分数只能作为辅助信息，不能掩盖硬失败。

------------------------------------------------------------------------

## 10. 旧模块迁移边界

  模块                最终处理
  ------------------- ------------------------------------------------------
  `runner.py`         保留 Campaign 主流程，逐步抽离执行、采集、评分、聚合
  `scoring.py`        保留确定性评分；迁移并删除旧 LLM Judge
  `judge.py`          DeepEval 替代主路径，过渡期保留 Legacy Adapter
  `verifiers.py`      保留并强化确定性验证
  `worker.py`         保留 Lease / Heartbeat / Resume
  `suites.py`         保留，增加 Profile Snapshot
  `artifacts.py`      保留
  `capabilities.py`   改为 Profile / Metric 能力映射
  `community.py`      保留数据集导入
  API                 保持旧接口兼容
  UI                  保留页面入口，重构指标与 Trace 展示

`scoring.py` 仍被 Verifier 用于确定性评分，也被旧 Judge 复用 JSON
解析和模型选择工具。必须先拆分公共能力，再删除旧 LLM Judge。

### Project Verifier 强化

-   保留 `project_verifier_worker.py`。
-   优先解析结构化 JSON Receipt。
-   不再将字符串 `'"passed": true'` 作为唯一验收依据。
-   逐项记录 Build / Test / API / Browser Check。
-   记录失败原因、文件、页面和测试用例。
-   验证 Receipt 来源和工程版本摘要。
-   缺少验收证据时不得默认通过。

------------------------------------------------------------------------

## 11. API 与前端

### 11.1 API

保留现有 `/api/v2/evaluation` 下
Dataset、Suite、Campaign、Trial、Compare、Quality
Audit、Trace、Artifact、Review、Regrade、Regression 等接口。

新增或扩展：

  API                                                用途
  -------------------------------------------------- ----------------------
  `GET /evaluation/metric-profiles`                  Profile 列表
  `POST /evaluation/metric-profiles`                 创建 Profile
  `GET /evaluation/metric-profiles/{id}/versions`    Profile 版本
  `POST /evaluation/metric-profiles/{id}/versions`   发布 Profile 版本
  `GET /evaluation/run-items/{id}/traces`            Trial 全部 Run Trace
  `GET /evaluation/run-items/{id}/grades`            独立 Metric Grade
  `GET /evaluation/runs/{id}/metrics`                Campaign 指标聚合

实际路由遵循现有命名风格；不得破坏旧 `/trace`、`/regrade`、`/compare`
接口。所有管理接口沿用当前管理员权限校验。

### 11.2 前端

保留现有 Campaign、能力总览、Dataset、Suite、运行评估等页面入口。

重构重点：

**Campaign 列表：** Agent / Version、Dataset / Suite、Metric
Profile、状态、通过率、失败率、不确定率、成本和耗时。

**Trial 详情：** Outcome、执行状态、Verifier、DeepEval Metrics、Custom
Metrics、Judge Reason、证据、Artifact、Trace。

**Trace 详情：** Agent / LLM / Tool / Retriever / Sub-Agent
层级、时间顺序、输入输出（脱敏）、Tool
参数和执行状态、计划、失败与重试、Metric 证据。

**版本对比：** 相同 Dataset Case 对照，各 Metric
变化、硬门禁回归、p50/p95、Token、成本。不同 Profile
不得无说明直接比较综合分数。

------------------------------------------------------------------------

## 12. 内网、隐私与运行安全

初期不接入 Confident AI 云服务。

默认配置：

``` bash
DEEPEVAL_TELEMETRY_OPT_OUT=1
DEEPEVAL_DISABLE_DOTENV=1
CONFIDENT_OPEN_BROWSER=0
DEEPEVAL_GLOBAL_TRACER_PROVIDER=0
```

并且：

-   不配置 `CONFIDENT_API_KEY`。
-   不配置外部 Confident AI 上传地址。
-   不调用外部 Judge API。
-   Judge 默认使用平台内网模型。
-   Trace 仅存储在平台数据库或 Artifact。
-   敏感文档、私有知识库、Team 数据沿用现有脱敏策略。
-   不记录密钥、Authorization、用户凭证和密码。
-   不把隐藏思维链作为评测证据，只记录显式计划、节点、工具、执行结果和结构化状态。
-   DeepEval Trace 失败不得影响 Agent 执行。

`DEEPEVAL_GLOBAL_TRACER_PROVIDER=0` 用于避免替换平台全局 OTel
Provider，必须在当前锁定版本下测试确认。

------------------------------------------------------------------------

## 13. 分阶段实施计划

### Phase 0：集成 PoC 与兼容性审计

**目标：证明 DeepEval 能正确评测真实 Agent，不做大规模重构。**

任务：

1.  检查最新代码、依赖锁定和 Docker 构建。
2.  新增 Evaluation 专用依赖文件，固定 DeepEval 4.3.7。
3.  执行依赖解析、`pip check`、Python 3.11 导入测试。
4.  实现最小 `PlatformDeepEvalLLM`。
5.  使用内网 Judge 完成结构化评分。
6.  接入 LangGraph CallbackHandler。
7.  验证 ModelUsageCallback、Langfuse 共存。
8.  验证 OTel Provider 不被替换。
9.  验证没有 Confident AI / PostHog 外传。
10. 验证 Trace 与 AgentRun、Tool Ledger、Trial 正确关联。
11. 对比原生 Callback / `evals_iterator()` 与 Platform Trace Adapter。
12. 验证多轮、Team、敏感文档场景边界。

至少覆盖 12 个用例：

  编号     场景              重点
  -------- ----------------- ------------------------------------
  POC-01   普通问答          Task Completion
  POC-02   多步骤规划        Plan Quality / Adherence
  POC-03   多工具任务        Tool / Argument
  POC-04   RAG               Faithfulness / Context
  POC-05   多轮上下文        Conversation / Knowledge Retention
  POC-06   工具失败恢复      Recovery
  POC-07   Coding Backend    Build / Unit Test
  POC-08   Coding Frontend   Browser E2E
  POC-09   Agent Team        Member / Handoff
  POC-10   长程任务          Trace / Context Continuity
  POC-11   不可信输入        安全边界
  POC-12   重复副作用        幂等性 / 重复调用

**验收：**

-   DeepEval 可在 Python 3.11 环境导入。
-   内网 Judge 完成至少两种 Metric。
-   LangGraph Callback 捕获真实 Agent Trace。
-   Trace 与 AgentRun / Trial 正确关联。
-   Langfuse 和 DeepEval 共存无串线。
-   OTel Provider 未被替换。
-   无未授权外部数据上传。
-   DeepEval 故障不改变 Agent 执行结果。
-   至少 10 个代表性用例完成真实评分和证据回查。
-   多轮、Team、隐私场景支持边界明确。

**Phase 0 未通过，不得删除旧评分代码。**

### Phase 1：Evaluation Engine 与 Trace Runtime

1.  建立 Metric Engine Registry。
2.  建立统一 MetricExecutionContext / MetricResult。
3.  接入 DeepEval Engine。
4.  接入 Platform Verifier Engine。
5.  接入 Custom Metric Engine。
6.  建立 DeepEval LLM Adapter。
7.  建立 LangGraph Callback Adapter。
8.  建立 Trial Trace Adapter。
9.  建立 Trace 持久化和脱敏。
10. 将评分从 Runner 拆出。
11. 建立 Metric Profile Resolver。
12. 每个 Metric 独立实例。
13. 主评分路径使用异步 `a_measure()`。
14. 建立 Judge 并发、超时和错误处理。

**验收：** 不改变原 Campaign / Trial 语义，完成单轮 Agent
轨迹评测并持久化独立 Grade。

### Phase 2：指标体系与确定性验收

1.  Task Completion、Step Efficiency。
2.  Plan Quality / Adherence 和计划前置检查。
3.  Tool Correctness / Argument Correctness。
4.  RAG Metrics。
5.  Conversational Metrics。
6.  MemoryRecallMetric。
7.  ContextContinuityMetric。
8.  RecoveryCorrectnessMetric。
9.  TeamCoordinationMetric。
10. RequirementCoverageMetric。
11. Project Verifier 结构化验收。
12. 统一 Quality Gate 和不确定状态。

**验收：** 最终通过由确定性硬门禁和必需 Metric 共同决定，不再由单一
Judge 决定。

### Phase 3：数据模型、API 和统计

1.  Metric Profile / Version。
2.  EvalTrace。
3.  EvalGrade 扩展。
4.  Campaign Profile Snapshot。
5.  Dataset 元数据扩展。
6.  历史 Grade 保留。
7.  Regrade、Compare、Quality Audit 扩展。
8.  保留 pass@k、pass\^k、Wilson 区间。
9.  按 Metric、Task Type、Complexity、Capability 聚合。

**验收：** 历史结果、新结果、Profile 和 Agent Version 均可追溯，旧 API
不破坏。

### Phase 4：Evaluation UI

1.  Metric Profile 管理。
2.  Campaign 创建流程。
3.  Trial 详情。
4.  Metric Grade 列表。
5.  Trace Tree。
6.  Verifier 证据。
7.  Team / Multi-turn 展示。
8.  版本对比。
9.  失败定位与回归归档。
10. Dataset / Suite 管理兼容。

**验收：** 用户能从 Campaign 进入 Trial，查看每个 Metric
的分数、阈值、理由、证据和对应执行步骤。

### Phase 5：新旧迁移与正式切换

配置：

``` text
EVALUATION_ENGINE_MODE=legacy|shadow|deepeval
```

-   `legacy`：旧评分路径，作为回滚。
-   `shadow`：新旧并行评分，只采用旧结果。
-   `deepeval`：正式采用新引擎。

任务：

1.  新旧评分并行对照。
2.  分析与人工标注、确定性验收的一致性。
3.  校准各 Profile Threshold。
4.  确认旧 Judge 调用链迁移。
5.  下线旧 LLM Judge 主路径。
6.  保留历史数据兼容。
7.  验证回滚流程。

**验收：** 新引擎独立完成评测，回滚不需要删除新 Grade 或恢复旧数据库。

### Phase 6：回归与 Evolution 闭环

1.  失败 Trial 沉淀为候选 Golden。
2.  人工确认后进入正式 Regression Dataset。
3.  Agent Version 变化触发回归。
4.  Prompt / Skill / Tool / Harness Profile 变化触发回归。
5.  基线和候选版本配对比较。
6.  输出能力变化报告。
7.  为 Evolution 提供可信改进证据。
8.  生产 Run 与 Benchmark Run 统计隔离。

**验收：** 形成"失败发现 → 用例归档 → 修复 → 回归 → 版本比较 →
反馈优化"闭环。

------------------------------------------------------------------------

## 14. 测试与质量验收

### 14.1 单元测试

覆盖：

-   DeepEval LLM Adapter 文本生成、Schema 解析。
-   Judge 超时、限流、异常。
-   Metric Score / Threshold / Reason。
-   Metric 实例隔离。
-   Trace 事件排序、父子关系、多轮关联。
-   Trace 脱敏。
-   Profile Schema。
-   Quality Gate 状态转换。
-   Grade 追加写入和历史保留。

### 14.2 集成测试

覆盖：

-   DeepEval Callback 与 Langfuse 共存。
-   Callback 不改变 Agent Runtime。
-   OTel Provider 不被替换。
-   AgentRun → Trial → Trace → Grade 关联。
-   多轮 Trial 不丢失历史轮次。
-   Worker 恢复不重复执行已完成 AgentRun。
-   Regrade 不重新运行 Agent。
-   Project Verifier 失败不能被 LLM 高分覆盖。
-   Evolution 不重复处理 Evaluation Run。
-   多 Campaign / Trial Trace 不串线。

### 14.3 端到端测试

至少覆盖：

1.  简单问答。
2.  多工具调用。
3.  RAG。
4.  多轮记忆。
5.  错误恢复。
6.  Agent Team。
7.  Coding Backend。
8.  Coding Frontend。
9.  Browser E2E。
10. 长程任务。
11. 中断恢复。
12. 重复副作用防护。

### 14.4 性能与可靠性

测量并报告：

-   Trace 开启前后 Agent 执行耗时。
-   Metric 平均耗时、p50、p95。
-   Judge 调用量和 Token。
-   Metric 失败率、Trace 缺失率、Callback 异常率。
-   单 Trial Trace 大小。
-   Worker 内存增长。
-   多 Campaign 并行隔离。
-   重启恢复和重新评分行为。

初期目标：Trace Capture 对 Agent 执行额外开销的 p95 增幅不超过
10%；若真实模型/工具开销掩盖差异，应使用 Mock Agent 重复测量。

**10 个 PoC 用例只能证明集成链路，不足以校准生产 Threshold。**
正式上线前必须建立人工审核校准集，并按 Profile、Task
Type、复杂度分层分析。

------------------------------------------------------------------------

## 15. Definition of Done

-   [ ] DeepEval 版本固定、依赖可复现、Docker 构建通过。
-   [ ] 内网 Judge 模型接入。
-   [ ] LangGraph Trace 正确关联 AgentRun / Trial。
-   [ ] Langfuse / OpenTelemetry 正常工作。
-   [ ] 无非授权外部 Trace 上传。
-   [ ] 普通 Agent 对话不额外开启 DeepEval Trace。
-   [ ] 敏感内容遵循现有脱敏策略。
-   [ ] Dataset / Suite / Campaign / Trial 保留。
-   [ ] Worker Lease / Heartbeat / Resume / Cancel 保留。
-   [ ] Metric Profile 可版本化。
-   [ ] Metric Grade 独立保存。
-   [ ] Trace / Evidence 可追溯。
-   [ ] Task Completion / Step Efficiency / Tool / RAG 核心指标集成。
-   [ ] Multi-turn、Team、Long Horizon 有明确评测路径。
-   [ ] Plan Adherence 不因缺少计划而误报高分。
-   [ ] Project Verifier 仍为确定性硬门禁。
-   [ ] Coding + Browser E2E 可真实验收。
-   [ ] Quality Gate 不允许 LLM 分数覆盖硬失败。
-   [ ] pass@k / pass\^k / 置信区间保留。
-   [ ] Regrade 不重跑 Agent，保留历史 Grade。
-   [ ] 旧 API、历史数据兼容。
-   [ ] 前端展示指标、证据、Trace、失败原因和版本对比。
-   [ ] 旧 LLM Judge 主链路安全下线。
-   [ ] 新旧切换和回滚验证通过。
-   [ ] 相关测试全部通过。

------------------------------------------------------------------------

## 16. 给 Codex / Trae 的执行约束

1.  **先审计，后修改。** 重新读取最新
    `main`，确认本任务书涉及的文件、调用关系和依赖是否变化。
2.  Phase 0 只做依赖兼容性和 DeepEval PoC，不要直接大规模修改 Runner。
3.  每个 Phase
    完成后，输出修改文件清单、架构变化、测试命令、测试结果和遗留风险。
4.  不得删除 Campaign、Trial、Worker、Verifier、Project
    Verifier、Dataset、Suite。
5.  不得更换 DeepAgents / LangGraph Runtime。
6.  不得引入 Confident AI 云端服务作为运行前提。
7.  不得绕过 ModelProvider / ModelConfig。
8.  DeepEval 评分失败不得改变 Agent 真实执行状态。
9.  不得把确定性验收改成 LLM 主观判断。
10. 数据库变更必须使用 Alembic。
11. 不得破坏现有 API 和前端页面。
12. 不得把不同 Metric 简单平均为唯一能力结论。
13. 不得把隐藏思维链当作评测证据。
14. 不得降低原有 Verifier 验收标准来让测试通过。
15. 未完成新旧对照和回滚验证前，不得删除旧 Judge。

**最终交付物：**

-   可运行的 DeepEval Evaluation Runtime。
-   内网 Judge 模型适配。
-   Trace / Evidence Adapter。
-   Metric Profile 和核心指标。
-   自定义 Agent Metrics。
-   统一 Quality Gate。
-   新版 Evaluation API 和 UI。
-   Alembic 迁移。
-   单元、集成和端到端测试。
-   新旧迁移与回滚文档。
-   架构文档及使用手册。

------------------------------------------------------------------------

## 17. 官方资料与代码审查依据

### DeepEval

-   [DeepEval 官方文档](https://deepeval.com/docs/introduction)
-   [DeepEval LangGraph
    集成](https://deepeval.com/integrations/frameworks/langgraph)
-   [Trajectory-Based
    Evaluation](https://deepeval.com/docs/evaluation-trajectory-based-llm-evals)
-   [Multi-turn
    Evaluation](https://deepeval.com/docs/evaluation-end-to-end-multi-turn)
-   [AI Agent Evaluation
    Metrics](https://deepeval.com/guides/guides-ai-agent-evaluation-metrics)
-   [RAG Evaluation](https://deepeval.com/guides/guides-rag-evaluation)
-   [Custom Metrics](https://deepeval.com/docs/metrics-custom)
-   [Environment
    Variables](https://deepeval.com/docs/environment-variables)
-   [DeepEval GitHub](https://github.com/confident-ai/deepeval)
-   [DeepEval PyPI](https://pypi.org/project/deepeval/)

### General Agent Platform

-   [Evaluation
    Models](https://github.com/xxiaoxiong/general-agent-platform/blob/a29f2e907d5938a39e52b4ee9c40672745df8edc/backend/app/models/evaluation.py)
-   [Evaluation
    Runner](https://github.com/xxiaoxiong/general-agent-platform/blob/a29f2e907d5938a39e52b4ee9c40672745df8edc/backend/app/services/evaluation/runner.py)
-   [Evaluation
    Verifiers](https://github.com/xxiaoxiong/general-agent-platform/blob/a29f2e907d5938a39e52b4ee9c40672745df8edc/backend/app/services/evaluation/verifiers.py)
-   [Evaluation
    Judge](https://github.com/xxiaoxiong/general-agent-platform/blob/a29f2e907d5938a39e52b4ee9c40672745df8edc/backend/app/services/evaluation/judge.py)
-   [Evaluation
    Worker](https://github.com/xxiaoxiong/general-agent-platform/blob/a29f2e907d5938a39e52b4ee9c40672745df8edc/backend/app/services/evaluation/worker.py)
-   [Langfuse
    Tracing](https://github.com/xxiaoxiong/general-agent-platform/blob/a29f2e907d5938a39e52b4ee9c40672745df8edc/backend/app/observability/langfuse_tracing.py)
-   [OpenTelemetry
    Tracing](https://github.com/xxiaoxiong/general-agent-platform/blob/a29f2e907d5938a39e52b4ee9c40672745df8edc/backend/app/observability/otel_tracing.py)
-   [Agent Runtime
    Stream](https://github.com/xxiaoxiong/general-agent-platform/blob/a29f2e907d5938a39e52b4ee9c40672745df8edc/backend/app/services/agent_runtime/service/stream.py)
-   [Project Verifier
    Worker](https://github.com/xxiaoxiong/general-agent-platform/blob/a29f2e907d5938a39e52b4ee9c40672745df8edc/backend/app/services/agent_runtime/project_verifier_worker.py)
-   [Evaluation
    API](https://github.com/xxiaoxiong/general-agent-platform/blob/a29f2e907d5938a39e52b4ee9c40672745df8edc/backend/app/api/ops/evaluation.py)
-   [Evaluation Frontend
    API](https://github.com/xxiaoxiong/general-agent-platform/blob/a29f2e907d5938a39e52b4ee9c40672745df8edc/frontend/src/api/evaluation.ts)

------------------------------------------------------------------------

**最终原则：DeepEval 负责提供成熟的评测能力；General Agent Platform
负责把评测做成可靠、可追溯、可比较、可回归的工程系统。**
