# Agent Harness 可靠性与交付质量体系 --- 阶段交付说明

> 对应任务书：`docs/General-Agent-Platform-Agent-Harness-可靠性与交付质量体系-重构任务书.md`
> 实施基线：`852564c`（实施前已确认 `main` 最新代码）
> 本文只记录已落地代码、真实测试结果与剩余限制，不把功能清单当作能力证明。

## 1. 交付结论

本轮优先完成 P0 正确性止损与事实核验，并补齐 P1 交付报告/恢复上下文与 P2 Token 预算：

- 所有执行路径不能再把 `partial` 当作步骤 `completed`。
- Work Orchestrator 最终验收读取每一步真实 `VerificationResult` 并统一聚合。
- 验证器缺失、异常、超时、预算耗尽默认 `unverified/failed`，不再默认通过。
- 研究任务新增 Claim-Evidence 确定性核验：来源必须在工具账本中真实读取，关键数字必须能在来源正文定位。
- Run summary 生成机器可读 `delivery_report`；恢复上下文改为结构化 Goal/Plan/Verified Facts/Decisions/Progress/Failures/Next Actions/Artifacts。
- `max_tokens_budget` 参与预算判定，模型输入 Token 完整累计。

Goal Supervisor、持久化目标契约、Deep Research 证据链、Team Evidence Review、Evaluation Runner / False Completion Rate 在此前提交中已存在，本轮未重复实现，只接入统一状态语义。

## 2. 统一状态协议

新增 `backend/app/services/verification_protocol.py`，作为所有验证器的状态/严重级别/聚合规则唯一来源。

| 状态 | 语义 | 是否允许成功交付 |
|---|---|---|
| `passed` | 全部阻塞性验收通过，证据充分 | 是 |
| `partial` | 有可用成果，但至少一项必要验收未通过 | 否 |
| `failed` | 关键验收失败或没有可用交付 | 否 |
| `unverified` | 缺少证据/验证器不可用，无法判断 | 否 |

聚合优先级：`failed > partial > unverified > passed`。

检查级别：`blocking` 未通过阻止成功；`warning/info` 只披露，不触发返工、不降级已完成任务。

执行状态与质量状态分离：

| 执行状态 | 可能的质量状态 | 映射规则 |
|---|---|---|
| `completed` 步骤 | `passed` | 仅当该步骤 VerificationResult 为 `passed` |
| `completed` 步骤 | `partial` | 改为步骤 `partial`，不得显示已完成 |
| `completed` 步骤 | `unverified` | 改为步骤 `unverified` |
| `failed` 步骤 | `failed` | 失败分支必须携带 failed/unverified 验收结果 |
| Run `completed` | `verification.status` | 只有 `passed` 才会进入 Run `completed` |

## 3. 关键修复

### 3.1 错误完成链路

- `work_orchestrator/adapters/deep_agent.py`：原 `partial -> completed` 改为 `partial -> partial`，验收器异常返回 `unverified`。
- `work_orchestrator/adapters/document.py`、`team.py`：同样按验收状态映射；异常、预算、策略终止分支显式写入 failed 验收结果。
- `work_orchestrator/graph.py`：新增 `work.step.partial` / `work.step.unverified` 事件；`partial/unverified` 可有限返工，未修复则保留原状态并跳过依赖步骤。
- `work_orchestrator/verification.py`：最终验收不再只看步骤执行状态/产物/副作用，而是读取每条步骤 VerificationResult 的 `status`、`missing_items`、阻塞检查后聚合；步骤缺少验收结果按 `unverified` 处理。

### 3.2 验证器语义

`assistant/verification.py`：

- `VerificationResult` 增加 `missing_items / repairable / stop_reason / verifier_version`。
- `CheckResult` 增加 `severity`；只有阻塞性失败进入返工。
- 状态聚合改为按阻塞项数量判定（保留 `web_evidence` 通过时不稀释分母的既有规则）。
- 新增 `claim_evidence` 检查。
- 完成验收计算异常统一转为 `unverified`（`stop_reason=verification_unavailable`），不得默认通过。

### 3.3 Claim-Evidence 核验

新增 `backend/app/services/assistant/evidence.py`：

- 来源只来自本轮工具账本：`fetch_webpage / http_get / web_search / read_file`，并读取工具入参 URL。
- 来源清单/表格解析 `[N] -> URL`；引用编号无法解析、引用地址本轮未读取、关键数字不在来源正文中 → 定位到 Claim 的证据缺口。
- 其余主张按中英文 token 覆盖率判定 `supports / partially_supports / unrelated`。
- 证据链记录来源标题、发布时间（可获取时）、定位片段、关系与理由；`critical_gaps` 与 `links` 随 CheckResult 写入验收事件和 Delivery Report，可人工复核。
- 结论使用“当前/最新/今年”等措辞而来源发布时间早于当前两年以上时，标记 `stale` 证据缺口并阻止成功。
- 只有一个明确读取的来源（典型：上传文档分析）时，未编号主张默认由该来源承担证据义务，但仍核对关键数字是否真实出现在正文中。
- 只有搜索摘要、没有完整正文时标记 `applicable=false`，以 `warning` 披露“无法确认支持关系”，不伪造语义结论。
- 接入研究类 TaskContract（`claim_evidence`），Work Orchestrator 研究步骤自动继承。
- 灰度/回滚开关：`AGENT_CLAIM_EVIDENCE_ENABLED`（默认 true）；关闭后新契约不再生成该检查，旧计划已有该检查时也跳过执行。

### 3.4 交付报告、Working Context 与恢复上下文

- 新增 `backend/app/services/agent_runtime/delivery_report.py`：`schema_version=delivery/v1`，包含目标、约束、验收项、交付物、逐项检查、未解决项、警告、修复次数、资源消耗；成本不可得时明确 `available=false`。
- 新增 `backend/app/services/agent_runtime/working_context.py`：固定八段结构（Goal / Plan / Verified Facts / Decisions / Progress / Failures / Next Actions / Artifacts），每次重建递增 `version`，记录 `previous_digest` 与 `changes` 摘要差异，并写入 `Run.summary.working_context`。
- 恢复时 `_execution_handoff` 优先读取持久化 Working Context；旧 Run 没有快照则回退到原有权威记录重建，保持兼容。
- 目标监督把预算消耗、停滞计数、最近阻塞项写入 `GoalContract.progress`，跨 Run 可追溯。
- 兼容旧 Run：所有新增字段可选，历史 Checkpoint/事件读取不受影响；`verifier_version` 用于规则回放。

### 3.6 Team 统一验收与并发口径

- Team Run 也生成统一 `verification`：只有任务板 `completed`、有最终回答、工程验收通过才允许 Run `completed`；否则保留成果并明确失败。
- Evaluation 数据集支持 `metadata.execution_context` 显式复现多 Agent 团队路线（仅测评场景，模型不能自行指定）。
- `InferenceQueue.get_stats()` 增加 `concurrency_scope=process` / `worker_pid`，启动日志明确进程级 Semaphore 在多 Worker 下的全局上限口径。

### 3.7 Evaluation 真实能力基准

- `compute_aggregate` 新增 `quality` 指标：Task Success Rate、Delivery Accuracy、Evidence Support Rate、False Completion（数量/比例）、Recovery Success Rate、Requirement Coverage；`regression_rate` 在无同条件基线时明确为 `null` 并说明原因。
- 研究 Claim 事实进入 Run facts（`research_claims_total/supported/conflicting`），用于计算 Evidence Support Rate。
- 新增两个数据集，各 6 条可复现用例：
  - `长程-多Agent协作`：模块并行交付、Leader 冲突检查、协作调研、数据管道、安全审计、长文档协作；
  - `长程-故障恢复`：错误复现后修复、跨轮中断续做、竞态修复、损坏数据恢复、依赖冲突恢复、计划核对。
- 五类端到端任务映射：长程软件开发（`长程-工程项目构建`）、深度研究（`长程-科研深度研究` + `goal_research_eval`）、长文档（`长程-长文档生成与修改`）、多 Agent 协作（`长程-多Agent协作`）、故障恢复（`长程-故障恢复` + 中断续做单测）。
- 新增 `scripts/harness_compare.py`：读取两份同条件 JSON 指标（`goal_research_eval --json` 或 EvaluationRun.aggregate），按同名数值指标输出基线/对比/变化 Markdown；缺失值明确标记，不当作提升。

### 3.5 资源预算

- `ExecutionBudget.exhausted_reason` 新增 Token 判定；0/None 表示不限制。
- `ModelUsageCallback` 同时累计输入 Token（`usage_metadata.input_tokens` / `prompt_tokens`）与输出 Token。
- 完成检查、工具执行、文档图、Team 预算判定均传入 `tokens_generated + input_tokens`。
- `max_tokens_budget` 不再只是预留字段；普通 Run 读 `execution_budget.max_tokens_budget`，目标模式读 `GOAL_MAX_TOKENS`（0=不限制）。

## 4. 兼容与迁移

- 无数据库结构变更，不需要 Alembic 迁移。
- `WorkVerificationResult` 新字段均有默认值；旧 WorkPlan 快照可继续反序列化（缺失验收结果按 `unverified`）。
- 新增事件类型只追加，`work_plan_*`/`work_step_*` 持久化截断阈值沿用 `work_` 前缀规则，旧事件回放不受影响。
- 前端 `workPlan.ts` 新增 `partial/unverified` 状态标签与事件归约；旧计划快照缺少新状态时按原逻辑显示。
- 历史 `Run.summary` 没有 `delivery_report` 时，UI/评测读取方需按可选字段处理。

## 5. 测试结果（真实执行）

```text
cd backend && python -m pytest -q
1237 passed, 13 skipped, 64 warnings in 156.25s
```

（最终 Claim-Evidence 精度修正与 `no_placeholders` 补充后重跑。）新增 `backend/pytest.ini` 限定
`testpaths = tests`：真实模型/沙箱探针会在 `data/agent_files` 下生成 `test_*.py`，不隔离会被
pytest 误收集并中断回归。

镜像：`docker compose build backend frontend` 成功，`up -d backend frontend` 已重建容器；
容器内确认包含 `claim_evidence` / `no_placeholders` 与 `scripts/real_model_probe.py`。

最终编辑后，受影响模块专项回归：

```text
python -m pytest tests/test_verification_protocol.py tests/test_claim_evidence.py \
  tests/test_task_verification.py tests/test_working_context.py \
  tests/test_execution_budget.py tests/test_goal_runtime.py \
  tests/test_work_orchestrator_graph.py tests/test_work_orchestrator_integration.py \
  tests/test_work_plan_schema.py tests/test_document_runtime.py \
  tests/test_team_runtime.py tests/test_team_graph.py tests/test_api_v2_runs.py \
  tests/test_evaluation_module.py tests/test_evaluation_v2.py \
  tests/test_evaluation_api_v2.py tests/test_completion_continuation.py -q
269 passed
```

补充专项：

```text
python -m pytest tests/test_claim_evidence.py tests/test_task_verification.py \
  tests/test_verification_protocol.py tests/test_working_context.py \
  tests/test_harness_compare.py tests/test_evaluation_module.py \
  tests/test_goal_runtime.py tests/test_api_v2_runs.py -q   # 159 passed
python -m pytest tests/test_harness_compare.py -q          # 3 passed
python -m pytest tests/test_evaluation_module.py tests/test_evaluation_v2.py \
  tests/test_evaluation_api_v2.py -q                      # 64 passed
python -m pytest tests/test_goal_runtime.py tests/test_working_context.py \
  tests/test_api_v2_runs.py -q                            # 60 passed
python -m pytest tests/test_perf_concurrency.py tests/test_agent_runtime.py \
  tests/test_agent_runtime_durable.py tests/test_decision_architecture.py -q  # 166 passed
```

新增/相关测试：

```text
cd backend && python -m pytest tests/test_verification_protocol.py tests/test_claim_evidence.py \
  tests/test_task_verification.py tests/test_execution_budget.py \
  tests/test_work_orchestrator_graph.py tests/test_work_orchestrator_integration.py \
  tests/test_completion_continuation.py -q
```

覆盖：

- `partial` 步骤不得成为 `completed`，最终计划为 `partial`。
- 已完成步骤携带 failed 验收结果 → 最终 `failed`。
- 缺少验收结果 / 验证器异常 → `unverified`，不得成功。
- 预算耗尽步骤携带 failed 验收结果。
- 警告失败不阻塞通过；状态聚合优先级。
- 来源存在但正文不支持关键数字 → `claim_evidence` 阻塞失败。
- 引用来源本轮未读取、只有搜索摘要、正确支持等场景。
- 交付报告披露未解决项且不伪造费用。
- Token 预算参与判定、输入 Token 累计。
- 用户明确禁止 TODO/待补充时，`no_placeholders` 阻塞通过。
- 年份与小计数不算关键数字，不产生 Claim-Evidence 误报。

前端：

```text
cd frontend && npm run build
vue-tsc + vite build 成功（仅既有 chunk 体积警告）
```

## 6. 前后对比

### 6.1 确定性 Harness 行为对照（已实际执行）

同一套 6 个验收场景分别在基线 `852564c` 与当前代码运行
`scripts/harness_behavior_eval.py`，覆盖：步骤 partial、步骤 failed、缺失验收、
状态 passed 但存在阻塞失败、全部通过、外部副作用未知。

| 指标 | 基线 852564c | 当前 | 变化 |
| --- | --- | --- | --- |
| 场景数 | 6 | 6 | 0 |
| 判定正确数 | 2 | 6 | +4 |
| 判定正确率 | 0.3333 | 1.0 | +0.6667 |
| 错误完成数 | 4 | 0 | -4 |
| False Completion Rate | 0.8 | 0.0 | -0.8 |
| 漏判成功数 | 0 | 0 | 0 |

报告：[harness-behavior-compare.md](harness-behavior-compare.md)。该对照证明 Harness
状态语义修复有效，不替代真实模型的任务质量基线。

### 6.2 代码行为对照
| 场景 | 改造前 | 改造后 |
|---|---|---|
| 步骤验收 partial | 映射为 `completed`，可能整体成功 | 步骤 `partial`，最终计划/Run 不得成功 |
| WorkPlan 最终验收 | 只看步骤状态、产物、副作用 | 读取每步 VerificationResult 并聚合 |
| 验证器异常/缺失 | `WorkVerificationResult` 默认 `passed` | 默认 `unverified`；异常分支显式 failed |
| 研究引用核验 | 只检查 URL 是否出现在工具输出 | 检查来源是否真实读取、关键数字/结论是否被正文支持、来源是否过时 |
| Token 预算 | `max_tokens_budget` 未参与判定 | 输入+输出 Token 超限暂停 |
| 恢复上下文 | 自由文本进度摘要 | 结构化 Working Context + 版本/差异 |

### 6.3 当前真实运行库指标（只读历史数据）

`python -m scripts.goal_research_eval --limit 50 --json <file>` 从现有数据库确定性计算：

| 指标 | 当前值 |
|---|---|
| Goal 总数 / 完成数 | 16 / 12（75%） |
| False Completion Rate | 0.0（0 个） |
| Recovery Success Rate | 1.0（1/1 重试 Run） |
| Source Read Rate | 1.0（11/11） |
| Claim Support Rate | 0.6667（4/6） |
| Citation Accuracy | 0.9（9/10） |
| Conflict Detection / Disclosure | 1.0 / 1.0 |
| 每成功目标模型调用 / 工具调用 | 16.5 / 14.25 |
| 每成功目标 Token / 平均耗时 | 5377 / 87.5s |

这些是平台现有历史 Run 的客观指标，不是改造前后同条件对照；同条件对照需在固定模型、配置、预算与任务集下重新跑基线和改造后测评。

### 6.4 真实模型对照（本地当前代码 vs 基线 852564c）

> 执行前已停止 `ai_plat_backend` 容器：否则旧镜像的 RunWorker 会抢占 Run，实际执行的不是当前工作树代码。早期一版由旧镜像执行的 4v4 数据因此作废，不在本文使用。

#### 长文档（3v3）

固定模型 `kimi-k3.1-pro`、同一提示词与预算，单次上限 420s：

| 指标 | 基线 852564c | 当前 |
| --- | --- | --- |
| Run completed / 验收 passed | 3/3 | 3/3 |
| 平均 Token | 4112.67 | 4524.33 |
| 平均耗时 | 111.38s | 64.74s |
| `delivery_report` / `working_context` | 无 | 有 |

两组均完成且通过验收；当前额外产出 Delivery Report 与 Working Context，未观察到质量下降。耗时差异受基线首轮 228.81s 影响，样本小，不作性能结论。

#### 深度研究（3v3）

同一模型与提示词（要求至少 3 个真实来源并标注关键结论），单次上限 600s：

| 指标 | 基线 852564c | 当前 |
| --- | --- | --- |
| Run completed | 2（1 次超时） | 0（2 次 partial 收口为 failed，1 次超时） |
| 旧验收 passed | 2/2 completed | 旧规则同样满足引用/检索检查 |
| 新 Claim-Evidence 复核 | 2/2 完成回答存在 4~8 个 critical gaps | 2/2 自身判 `partial` |
| False Completion（按新标准） | 2/2 completed = 100% | 0/2 completed = 0% |
| 平均 Token / 耗时 | 4888.67 / 368.04s | 12489.0 / 580.29s |

基线两次完成回答包含“100K 维、94.7% recall、2.9ms”等量化结论，但旧验收只检查来源 URL 与检索次数，判为成功；当前 Claim-Evidence 复核发现关键数字无法在已读正文中定位，属于任务书定义的错误完成。当前实现选择 `partial` 收口并保留成果，不宣布成功；代价是更多返工轮次与约 2.5 倍 Token。

#### 软件交付（3v3）

同一模型，要求交付 TaskManager 模块、JSON 持久化、CLI 与异常处理，代码写在回答中，单次上限 420s：

| 指标 | 基线 852564c | 当前 |
| --- | --- | --- |
| Run completed | 2（1 次超时） | 2（1 次超时） |
| 约束评分通过 | 2/2 completed | 2/2 completed |
| 平均 Token / 耗时 | 11254.0 / 162.84s | 5487.0 / 175.64s |

两组成败相同，失败样本均为模型工具循环超时；当前样本调用次数与 Token 更低，但只有 1 次，不能作为结论。

#### 中断恢复（当前 3 次）

长文档执行 15s 后取消，同一 Session 发“继续完成刚才的任务”，经 `prepare_execution` 注入
`completion_resume`（原始目标 + Working Context 摘要）：

| 指标 | 基线 852564c | 当前 |
| --- | --- | --- |
| 首次 Run 取消成功 | 3/3 | 3/3 |
| 续做 Run completed / 验收 passed | 3/3 / 3/3 | 3/3 / 3/3 |
| 探针任务通过 | 2/3 | 2/3 |
| 平均 Token / 耗时 | 3894.67 / 131.76s | 9527.33 / 173.51s |

两组各 1 次续做正文含 TODO/待补充，当时契约只检查回答存在与最小字数，验收仍判通过；探针的
“禁止 TODO”约束发现该缺口。已新增 `no_placeholders` 验收项并补测试，后续同类回答会判 `partial`。
当前续做产物写入了文件，`verification.artifacts` 记录文件名、大小与 sha256。

#### 多 Agent 协作（当前 3 次）

Team Runtime 为任务调度服务分配成员交付三个模块，单次上限 600s：

| 指标 | 基线 852564c | 当前 |
| --- | --- | --- |
| Run completed / 验收 passed | 0/3 | 1/3 |
| 约束评分通过 | 0/3 | 2/3 |
| False Completion | 0/3 | 0/3 |
| 平均 Token / 耗时 | 5404.67 / 213.04s | 10974.67 / 235.05s |

当前一次完成并通过验收；一次只完成 2/3 团队任务，Run 明确 failed 并保留 2 项成员成果；一次
没有最终回答。基线 3 次均未产出最终回答。两组 False Completion 均为 0，未完成的 Run 均未被
宣布成功，说明 Team 统一验收没有把部分成员成果当成整体完成；样本只有 3 次，不能推断质量提升。

完整逐次明细与运行 ID：[real-model-compare.md](real-model-compare.md)。

五类任务均已有当前代码真实运行数据；多 Agent 是否达到“成功完成”仍受 Team 运行时与模型稳定性影响。

## 7. 已知限制

1. Claim-Evidence 的语义支持是确定性 token/数字覆盖，不是完整自然语言蕴含；高度改写或跨来源综合的结论可能被判 `partially_supports`。通用研究报告的“多来源互相矛盾”识别仍由 Deep Research 的服务端 Claim Verifier 负责，普通 Claim-Evidence 只标记未支持/未读取/数字不一致/时效过期。
2. 只有搜索摘要、未抓取正文时不阻塞交付，只披露“无法确认支持关系”；要提升到阻塞级别需保证抓取工具稳定返回正文。
3. WorkPlan 中因前置步骤 partial 而跳过的后续步骤按结构性未完成处理，最终可能为 `failed` 而不是 `partial`；已有产物与缺口仍完整保留在 verification/delivery_report。
4. Team/Document/Project 的专用验证器仍各自维护检查项，本轮只统一状态、严重级别与最终聚合，未重写其专业验证逻辑。
5. 实际费用未接入计费账单，`delivery_report.cost` 明确标记不可用。
6. 进程级模型 Semaphore 的多 Worker 全局并发上限未改动（任务书 §8.3 的后续项）。
7. 输入 Token 在单次 Run 内完整累计并参与预算；跨崩溃恢复只恢复已持久化的输出 Token 累计，输入 Token 不单独持久化（未新增数据库字段）。
8. 确定性 Harness 行为对照已完成（错误完成 4→0、判定正确率 33%→100%）。真实模型本地对照完成五类各 3 次：长文档两组 3/3 通过，当前额外产出 Delivery Report/Working Context；深度研究基线 2/2 完成回答在新 Claim-Evidence 下均有 4~8 个 critical gaps（False Completion 100%），当前 0/2，代价是约 2.5 倍 Token；软件交付两组均 2/3，失败样本均为模型工具循环超时；中断恢复两组均 3/3 续做完成、各 1 次正文含 TODO 被旧契约放行（已补 `no_placeholders`）；多 Agent 基线 0/3、当前 1/3 完成，未完成的 Run 均正确 failed，两组 False Completion 均为 0。样本量只有 3，不能推断总体成功率。`scripts/harness_compare.py`、`scripts/harness_behavior_eval.py`、`scripts/real_model_probe.py` 已提供同口径工具。

## 8. 最终验收标准自审

| 任务书验收项 | 当前证据 | 状态 |
|---|---|---|
| `partial / failed / unverified` 不会被误判为成功 | 统一协议 + 适配器/最终验收测试 | 完成 |
| 所有执行路径使用统一验收状态语义 | DeepAgents、WorkPlan、Document、Team、Evaluation | 完成 |
| 重要研究结论可追溯到真实来源和证据片段 | Claim-Evidence + Deep Research Verifier | 完成（确定性语义覆盖，非完整蕴含） |
| 来源存在不再等同于结论正确 | 反例测试（正文不支持/未读取/摘要） | 完成 |
| 代码、文档、研究和数据任务有质量验证器 | Project Verifier、文档校验、Claim-Evidence、TableFacts | 完成（沿用现有专业验证器） |
| Goal 有全局预算、进展判断、停滞检测和安全停止 | 目标契约/监督器/预算与停滞持久化 | 完成 |
| 上下文压缩与 Worker 恢复后保留关键任务认知 | 持久化 Working Context + 恢复注入测试 | 完成 |
| Team 复核、返工和最终交付遵循统一协议 | Team 统一 verification + deep review 失败收口 | 完成 |
| Evaluation 能测量真实交付质量与错误完成率 | `quality` 指标 + 14 个数据集（180 用例）+ 五类真实模型 3v3 对照 | 完成（五类均有真实跑分） |
| 改造前后有同条件、可复现的对照结果 | 确定性 Harness：错误完成 4→0；真实模型五类 3v3：长文档均 3/3，深度研究基线 2/2 错误完成 vs 当前 0/2，软件交付均 2/3，中断恢复均 3/3，多 Agent 基线 0/3 vs 当前 1/3 | 完成（样本各 3 次，不作总体推断） |
