# DeepEval Evaluation Runtime 架构与使用手册

版本：v1.0（2026-12-03）  
实现基线：`backend/app/services/evaluation/`、`backend/app/models/evaluation.py`、`backend/app/api/ops/evaluation.py`

## 1. 目标与职责边界

| 组件 | 职责 |
| --- | --- |
| DeepEval Engine | Agent / Trajectory / Component / RAG / 多轮 / LLM-as-a-Judge 指标 |
| Evaluation Runtime | Dataset、Suite、Campaign、Trial、Metric Profile、Lease / Heartbeat / Resume、结果持久化、统计与报告 |
| Platform Verifier Engine | 执行状态、确定性 Verifier、工程验收结构化 Receipt（Build / Test / API / Browser） |
| Custom Metric Engine | Memory / Context Continuity / Recovery / Team Coordination / Requirement Coverage / Side Effect Safety |
| Langfuse / OpenTelemetry | 运行轨迹、性能与诊断，不承担最终质量判定 |
| Quality Gate | 确定性硬门禁 + 必需指标共同决定 Trial Outcome，禁止盲目平均 |

## 2. 模块结构

```text
backend/app/services/evaluation/
├── engines/
│   ├── base.py                    # MetricExecutionContext / MetricResult / 引擎协议
│   ├── registry.py                # 引擎注册与解析
│   ├── deepeval_engine.py         # DeepEval 指标执行（a_measure、超时、重试、实例隔离）
│   ├── platform_verifier_engine.py# 执行状态 / Verifier / 工程验收 Receipt
│   └── custom_metric_engine.py    # 平台确定性自定义指标
├── adapters/
│   ├── deepeval_compat.py         # 环境隔离、可选导入、私有 Trace 字段唯一入口
│   ├── deepeval_llm.py            # PlatformDeepEvalLLM（复用 ModelService）
│   ├── langgraph_callback.py      # 路径 A：可选 DeepEval Callback（默认关闭）
│   ├── trace_adapter.py           # 路径 B：平台事件账本 → 标准 Trace / 脱敏 / 持久化
│   ├── test_case_adapter.py       # LLMTestCase / ConversationalTestCase
│   └── dataset_adapter.py         # Dataset 元数据归一化
├── profiles/
│   ├── schema.py                  # MetricProfileSnapshot / MetricSpec / HardGate
│   ├── builtin.py                 # 8 个内置 Profile
│   └── resolver.py                # 内置播种、版本解析、发布
├── quality_gate.py                # Outcome 规则
├── result_normalizer.py           # 0~1 Metric Grade + 旧字段兼容映射
├── orchestrator.py                # Trial 证据 → 引擎 → Gate → Grade
├── runner.py                      # Campaign / Trial 主流程（保留 Lease/Heartbeat/Resume）
├── verifiers.py                   # 确定性 Verifier（原有能力保留）
├── scoring.py / judge.py          # 旧评分路径（legacy / shadow 回滚适配器）
└── worker.py                      # Campaign 持久化调度（未改变语义）
```

## 3. 执行流程

```text
创建 Campaign
  -> 固定 AgentVersion / SuiteVersion / MetricProfileVersion / engine_mode
  -> 领取 Trial
  -> 执行真实 Agent Runtime（每轮 AgentRun）
  -> 采集 AgentRunEvent / Tool Ledger / WorkPlan / Artifact
  -> 持久化 EvalTrace（脱敏、digest、幂等）
  -> Platform Verifier（执行状态 / 确定性验证 / 工程 Receipt）
  -> DeepEval Metrics（按 Profile 逐个执行）
  -> Custom Metrics（确定性证据优先）
  -> 独立 EvalGrade(kind=metric, score 0~1)
  -> Quality Gate
  -> 回写 Trial Outcome / 聚合 Campaign
```

三种引擎模式（`EVALUATION_ENGINE_MODE` 或 Campaign `engine_mode`）：

- `legacy`：旧评分路径，作为回滚。
- `shadow`：新旧并行评分，只采用旧结果；新 Grade 仍保存，用于对照与校准。
- `deepeval`：正式采用新引擎；旧 LLM Judge 不参与主路径。

## 4. Trace：路径 B 为主，路径 A 可选

实现选择 **Platform Trace Adapter（路径 B）** 作为主路径：

- Campaign Worker 是异步持久化流程，一个 Trial 可包含多个 AgentRun；
- DeepEval `evals_iterator()` 要求同步/顺序执行，嵌入 Worker 会破坏恢复语义；
- AgentRunEvent + Tool Ledger + WorkPlan 是工具真实状态和业务事实的权威来源，可离线重评分。

原生 DeepEval LangGraph Callback（路径 A）通过 `EVALUATION_DEEPEVAL_CALLBACK_ENABLED` 显式开启，默认关闭：

- 仅对 `source="evaluation"` 的 Run 挂载；
- 私有文档 / Team Run 不挂载，遵循既有隐私策略；
- 与 ModelUsageCallback、Langfuse Handler 共存；
- Callback 构造/执行异常只影响 Trace，不改变 Agent 执行结果。

`EvalTrace` 字段：`eval_run_item_id / run_id / turn_index / scope(run|trial) / source / trace_schema_version / trace_payload / trace_digest / redaction_status / captured_at / metadata`。一个 Trial 可关联多个 Run Trace；大 Trace 截断并脱敏，密钥字段打码。

## 5. Metric Profile

内置 Profile：

| key | 主要指标 | 确定性验收 |
| --- | --- | --- |
| `agent_general_v1` | Task Completion、Step Efficiency | 执行状态、Verifier |
| `agent_planning_v1` | Plan Quality、Plan Adherence、Task Completion | 显式计划前置检查 |
| `agent_tool_v1` | Tool Correctness、Argument Correctness、Task Completion | 工具参数与执行状态 |
| `agent_rag_v1` | Faithfulness、Answer Relevancy、Contextual Relevancy | 检索上下文 |
| `agent_multiturn_v1` | Conversation Completeness、Turn Relevancy、Knowledge Retention | 对话状态 |
| `agent_coding_v1` | Task Completion、Step Efficiency、Requirement Coverage | Build / Unit Test / API / Browser E2E 硬门禁 |
| `agent_team_v1` | Team Coordination、Task Completion、Step Efficiency | Member / Handoff / 任务板 |
| `agent_long_horizon_v1` | Task Completion、Step Efficiency、Context Continuity、Recovery Correctness | Checkpoint / 恢复 / 副作用 |

约束：

- 每个 Profile 通常不超过 5 个指标；RAG 的 Precision / Recall 默认关闭，有可靠参考信息时再启用；
- LLM 指标初期 `threshold=null`：先采集分数、建立人工校准集，再确定生产门禁；
- `PlanAdherence / PlanQuality` 无显式计划时记为 `not_applicable`，不采用 DeepEval 默认 1 分；
- 指标失败/超时/限流记录 `error`，不改变 Agent 执行状态。

## 6. Quality Gate

Outcome 规则：

| 情况 | Outcome |
| --- | --- |
| Agent 执行失败 | `fail` / `infra_error` / `cancelled`（沿用执行语义） |
| 必需确定性 Verifier / 工程验收失败 | `fail` |
| 必需 Metric 低于阈值 | `fail` |
| 必需 Metric 异常或缺少证据 | `inconclusive` |
| Optional Metric 失败 | 不自动改变 Outcome |
| 所有必需门禁通过 | `pass` |
| 未配置有效评测 | `unscored` |

综合分数只作为辅助信息（`auxiliary_score`），不参与 Outcome；LLM 分数不能覆盖确定性硬失败。

## 7. API

在保留现有 `/api/v2/evaluation` 接口的基础上新增/扩展：

| API | 用途 |
| --- | --- |
| `GET /evaluation/metric-profiles` | Profile 列表（内置自动播种） |
| `POST /evaluation/metric-profiles` | 创建自定义 Profile（可带 v1） |
| `GET /evaluation/metric-profiles/{id}` | Profile 详情 + 版本 + 最新快照 |
| `GET /evaluation/metric-profiles/{id}/versions` | Profile 版本列表 |
| `POST /evaluation/metric-profiles/{id}/versions` | 发布新版本（历史不可变） |
| `GET /evaluation/run-items/{id}/traces` | Trial 全部 Run / Trial Trace |
| `GET /evaluation/run-items/{id}/grades` | 独立 Metric Grade（0~1） |
| `GET /evaluation/runs/{id}/metrics` | Campaign 指标聚合 |
| `POST /evaluation/runs` | 新增 `metric_profile_id / metric_profile_version_id / engine_mode` |
| `POST /evaluation/run-items/{id}/regrade` | 支持 `engine_mode`，deepeval 模式不调用旧 Judge |

## 8. 配置

```bash
# 引擎模式：legacy | shadow | deepeval
EVALUATION_ENGINE_MODE=legacy
EVALUATION_DEFAULT_METRIC_PROFILE_KEY=agent_general_v1
EVALUATION_TRACE_CAPTURE_ENABLED=true
EVALUATION_TRACE_MAX_BYTES=524288
EVALUATION_DEEPEVAL_CALLBACK_ENABLED=false
EVALUATION_JUDGE_CONCURRENCY=2
EVALUATION_METRIC_TIMEOUT_S=180
EVALUATION_METRIC_RETRY_MAX=1

# DeepEval 内网安全默认（不接 Confident AI 云服务）
DEEPEVAL_TELEMETRY_OPT_OUT=1
DEEPEVAL_DISABLE_DOTENV=1
CONFIDENT_OPEN_BROWSER=0
DEEPEVAL_GLOBAL_TRACER_PROVIDER=0
```

依赖安装：

```bash
pip install -r backend/requirements-evaluation.txt
pip check
```

`requirements-evaluation.txt` 固定 `deepeval==4.3.7`，并把 `huggingface-hub` 锁到 `0.36.2`、`click` 锁到 `8.3.3`，避免升级 LangGraph / LangChain / Pydantic / OpenTelemetry / Langfuse。

## 9. 测试

```bash
cd backend
python -m pytest tests/test_evaluation_runtime.py -q
python -m pytest tests/test_evaluation_module.py tests/test_evaluation_v2.py \
  tests/test_evaluation_api_v2.py tests/test_project_verifier.py -q
```

新增覆盖：DeepEval 版本/环境隔离、LLM Schema 适配、真实 `a_measure`、Profile Schema、Quality Gate、0~1/0~10 口径、自定义指标、结构化工程 Receipt、Trace 脱敏与幂等、Orchestrator、deepeval 模式 Campaign、API。

## 10. 已知边界

- 生产 Threshold 尚未校准：内置 LLM 指标默认不设门禁，必须先用人工审核集按 Profile / Task Type / 复杂度分层校准。
- 原生 Callback 路径默认关闭：内网若需启用，先确认 OTLP 导出端点可控且不产生未授权外传。
- Tool Correctness / Argument Correctness 使用平台工具账本构建组件级 TestCase；若需要模型决策 Span，应接入 Callback 或在事件账本补充 LLM Span。
- 多轮 E2E 使用 ConversationalTestCase；单轮 Run Trace 只用于每轮诊断，不冒充完整多轮 Trajectory。
- Trace 采集在 Agent 执行完成后进行，不进入 Agent 墙钟耗时；Worker 总耗时包含证据采集与指标评分。
