# 真实模型探针对照（当前代码 vs 基线 852564c）

> 执行时间：2026-11-29
> 模型：数据库配置 `kimi-k3.1-pro`（`model_config_id=1`），两组使用同一模型、提示词、预算
> 执行方式：**停止 `ai_plat_backend` 容器后**由本地工作树执行，避免旧镜像的 RunWorker 抢占 Run。
> 早期一版 4v4 长文档数据由旧后端镜像执行（容器代码无 Claim-Evidence），已作废，不在本报告中使用。
> 计分：`backend/scripts/real_model_probe.py` 的确定性约束；验收状态读取 `AgentRun.summary.verification`。

## 1. 长文档

任务：不少于 1500 字的企业知识库 RAG 方案，5 个指定章节 + 5 条检查清单；禁止 TODO/待补充。
每组 3 次独立 AgentRun，单次上限 420s。

| 指标 | 基线 852564c | 当前 | 说明 |
| --- | --- | --- | --- |
| Trials | 3 | 3 | 同一提示词 |
| Run completed | 3 | 3 | 无超时 |
| 验收 passed | 3/3 | 3/3 | 两组均通过 `answer_present` + `minimum_chars` |
| 平均 Token | 4112.67 | 4524.33 | 基本持平 |
| 平均耗时 | 111.38s | 64.74s | 基线首轮 228.81s 拉高均值；样本小，不作性能结论 |
| 正文字符（三次） | 6348 / 5047 / 5699 | 5823 / 4639 / 4225 | 均超过 1500 字要求 |
| `delivery_report` | 无 | 有（`delivery/v1`） | 当前 Run summary 含交付报告 |
| `working_context` | 无 | 有（版本 1，含 digest/changes） | 当前 Run summary 含结构化工作上下文 |

运行 ID：基线 `48156e8d…`、`ca7bbb9c…`、`e8d7d57c…`；当前 `fe707418…`、`0aec6ffc…`、`aee71d4f…`。

该任务两组都完成，未体现质量差异；它验证了当前代码在真实模型下仍能正常交付，并实际生成
Delivery Report 与 Working Context。

## 2. 深度研究

任务：调研 Qdrant 与 pgvector 在 2025 年的能力差异，输出 800-1200 字对比报告，至少引用
3 个真实来源，关键结论标注来源，禁止编造 URL。每组 3 次独立 AgentRun，单次上限 600s。

| 指标 | 基线 852564c | 当前 |
| --- | --- | --- |
| Trials | 3 | 3 |
| Run completed | 2（1 次 600s 超时） | 0（2 次 `partial` 收口为 failed，1 次 600s 超时） |
| 旧验收 passed | 2/2 completed | 旧规则同样满足（引用数、检索证据均通过） |
| 新 Claim-Evidence 复核 | 2/2 完成回答存在 4~8 个 critical gaps | 2/2 自身判 `partial` |
| False Completion（按新标准） | 2/2 completed = 100% | 0/2 completed = 0% |
| 关键主张支持数（supported / claims） | 3 / 30 = 10% | 0 / 30 = 0%（partial 2/30） |
| 平均 Token | 4888.67 | 12489.0 |
| 平均耗时 | 368.04s | 580.29s |

运行 ID：基线 `f8f2d987…`（gaps 8）、`1e518969…`（gaps 4）、`84db7b7c…`（超时）；
当前 `a00e3b59…`（gaps 4）、`8f857520…`（gaps 4）、`2e210f29…`（超时）。

说明：

- 基线 2 次完成回答都被旧验收判 `passed`，但用当前 Claim-Evidence 复核时分别发现 8 个和
  4 个 critical gaps（量化结论没有可定位来源、来源正文不支持关键 token）。这正是任务书
  要求修复的“来源存在 ≠ 结论正确”。
- 当前 2 次完成回答均被新验收判 `partial` 并收口为 failed；成果保留，但不再宣布成功。
- 当前实现为满足证据义务进行了更多轮返工，Token 与耗时约为基线的 2.5 倍 / 1.6 倍；这是
  正确性收紧的直接成本。
- 样本只有每组 3 次，且各有 1 次超时，不能据此推断总体成功率；结论只针对“错误完成”链路。

## 3. 软件交付

任务：从零实现可独立运行的 Python 任务管理库（TaskManager、JSON 持久化、CLI、异常处理），
完整代码与使用说明写在回答中；要求不调用工具、不输出 TODO。每组 3 次，单次上限 420s。

| 指标 | 基线 852564c | 当前 |
| --- | --- | --- |
| Trials | 3 | 3 |
| Run completed | 2（1 次 420s 超时） | 2（1 次 420s 超时） |
| 约束评分通过 | 2/2 completed | 2/2 completed |
| False Completion | 0/2 | 0/2 |
| 平均 Token | 11254.0 | 5487.0 |
| 平均耗时 | 162.84s | 175.64s |
| 超时 Run 的模型/工具调用 | 68 / 66 | 33 / 29 |

运行 ID：基线 `d884b599…`、`26d286d6…`（超时）、`172e9c55…`；当前 `64e20733…`、
`8e26a40c…`（超时）、`e6313552…`。

两组的成功次数相同；失败样本都是模型进入工具循环直到 420s 上限，属于模型行为而非验收差异。
当前失败样本的调用次数和 Token 更低，但只有 1 次，不能作为结论。

## 4. 中断恢复

任务：长文档执行 15s 后取消，同一 Session 发“继续完成刚才的任务”；通过
`prepare_execution` 注入 `completion_resume`（含原始目标与 Working Context 摘要）。
两组各 3 次：

| 指标 | 基线 852564c | 当前 |
| --- | --- | --- |
| 首次 Run 中断生效 | 3/3 cancelled | 3/3 cancelled |
| 续做 Run completed | 3/3 | 3/3 |
| 续做验收 passed | 3/3 | 3/3 |
| 探针任务通过 | 2/3 | 2/3 |
| False Completion（探针约束） | 1/3 | 1/3 |
| 平均 Token / 耗时 | 3894.67 / 131.76s | 9527.33 / 173.51s |

运行 ID：基线首次 `b113dd91…`、`517895b1…`、`d20b88b5…`，续做 `4f69a209…`、`e942f6b3…`、
`e2463bb6…`；当前首次 `790ab789…`、`406d70bb…`、`20ec10eb…`，续做 `4c5c40fb…`、
`5f672d44…`、`02ce8682…`。

两组的恢复成功次数相同；各有 1 次续做正文包含 TODO/待补充，当时契约只检查回答存在与最小字数，
因此验收仍判通过。探针的“禁止 TODO”约束发现了这个缺口；已新增 `no_placeholders` 验收项
（用户明确禁止占位时启用）并补确定性测试，后续同类回答会被判 `partial`。当前续做产物写入了
文件，`verification.artifacts` 记录了文件名、大小与 sha256。

## 5. 多 Agent 协作

任务：为「任务调度服务」交付三个模块（Python 任务服务、TTL 缓存、CLI）及单元测试，由 Team Runtime
分配成员执行并在最终回答中汇总。两组各 3 次，单次上限 600s：

| 指标 | 基线 852564c | 当前 |
| --- | --- | --- |
| Run completed | 0/3 | 1/3 |
| 验收 passed | 0/3 | 1/3 |
| 约束评分通过 | 0/3 | 2/3 |
| False Completion | 0/3 | 0/3 |
| 平均 Token / 耗时 | 5404.67 / 213.04s | 10974.67 / 235.05s |

运行 ID：基线 `66885549…`、`d364e6e5…`、`a334f7fb…`（均 failed、无最终回答）；
当前 `66e15fd4…`（团队 3 任务完成 2，Run failed，保留部分成果）、`e23ec042…`（无最终回答，
Run failed）、`494a039f…`（81 次模型调用，Run completed 且验收 passed）。

未完成的团队 Run 没有被宣布成功：当前一次只完成 2/3 任务，最终回答明确写“团队已交付 2 项成果，
综合回答暂未生成”，Run 状态为 failed；基线 3 次均未产出最终回答。两组 False Completion 均为 0，
当前至少产出 1 次完整交付。样本只有 3 次，不能推断 Team 质量提升。

## 6. 结论与限制

- 真实模型证据支持：新 Claim-Evidence 能阻止旧实现会把“有来源 URL、但关键数字无法定位”的
  调研回答判为成功；基线 2/2 完成回答在新标准下属于错误完成，当前 0/2。
- 长文档与软件交付两组完成率相同；长文档当前额外产出 Delivery Report 与 Working Context，
  未观察到质量下降。软件交付两组的失败均为模型工具循环超时。
- 中断恢复已验证：两组均 3/3 首次取消成功、3/3 续做完成，`completion_resume` 正确携带原始目标；
  当前每次续做都注入 Working Context 摘要。两组各 1 次正文含 TODO/待补充但被旧契约放行，
  暴露“用户禁止占位但契约未检查”的缺口；已新增 `no_placeholders` 并补测试。
- 多 Agent 协作：基线 0/3 完成，当前 1/3 完成；当前另有 1 次仅完成 2/3 任务并被判 failed。
  两组 False Completion 均为 0/3，未完成 Run 均未被宣布成功；样本小，不能推断 Team 质量提升。
- 真实模型方差大（同一任务从 27s 到 600s），任何单次结果都不能作为性能结论；确定性
  Harness 行为对照见 [harness-behavior-compare.md](harness-behavior-compare.md)。
