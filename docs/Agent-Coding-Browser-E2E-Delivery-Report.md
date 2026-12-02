# Agent Coding Harness 与内置浏览器 E2E —— 阶段交付报告

**任务书：** `docs/General-Agent-Platform-Coding-Browser-E2E-Taskbook-v2.md`
**代码基线：** `main` @ `5b0b9a6c8553c802da3c36abd682d8b8759a5c2a`（2026-12-01 18:06 +0800），本轮改动尚未提交
**报告性质：** 阶段 0–4 交付：审计、Coding Harness、内置浏览器链路与 P0 性能、Requirement/Test Contract、Defect Record、L1/L2/L3/L5 真实 E2E、Evaluation 证据导入
**重要声明：** 本报告区分「已实现且真实运行」「已实现但真实 Run 未正常收尾」「部分实现」「未实现」。所有通过结论均来自真实 Run + 独立浏览器/API 验收 + 冻结契约；L1-01 首轮“编辑已完成”的错误成功判定已被独立验收否定并修复；L1-02/ L2-02 / L5-02 存在 Run failed 但应用修复与独立验收 passed 的情况，均已分别记录执行状态与验收状态。L4、L5-01 未执行，仍按差距清单如实记录。未经真实网络测量的公网 RTT/前端解码性能不冒充达标。

---

## 1. 现状审计（真实调用链）

审计以实际代码与运行中的容器为准，重点链路如下。

| 能力 | 真实实现位置 | 结论 |
|---|---|---|
| 内置浏览器服务 | `backend/app/browser_service/manager.py`、`main.py` | 已有：CDP `Page.startScreencast`、收到帧立即 ACK、单帧泵只保留最新帧、JPEG 质量/帧间隔/DPR 配置、控制租约、preview/agent 双模式、Egress Proxy |
| 预览授权 | `backend/app/services/sandbox/preview.py`、`preview_proxy` | 已有：Token 只存 SHA256、绑定 Workspace + Sandbox Generation + Port、TTL/撤销、成员移除撤销 |
| 项目 Workspace | `backend/app/services/sandbox/*`、`sandbox-runner` | 已有：Sandbox 生命周期、`/workspace` 持久化、服务启动/健康检查/日志/停止、写租约 |
| 工程协作图 | `team_project_graph.py`、`team_project_runtime.py`、`team_project_files.py` | 已有：计划 → 文件生成 → 静态验收 → 隔离运行验收 → 修复 → 发布；限制文件/角色数量与源码大小 |
| 确定性浏览器验收 | `project_verifier_worker.py`、`project_browser_contract.py`、`project_browser_probe.py` | 已有：`tests/browser-checks.json` 场景契约、Playwright 真实执行、截图/Console/Network/源码 digest、失败场景修复 |
| 需求覆盖复核 | `team_project_coverage.py` | 已有：把原始需求转成复核项，引用实际文件与验收证据；模型不能自评通过 |
| Work Orchestrator | `services/work_orchestrator/*` | 已有：复合任务计划（coding / general_agent / browser_automation 执行器）、步骤验收 v2、修复轮、暂停/续做 |
| 单 Agent 编码路径 | `factory.py`、`sandbox_backend.py`、`tools/sandbox_tools.py` | 已有：项目会话文件/命令/服务工具与 `/workspace` 一致，`get_preview_url` 可签发预览 |
| Browser Agent 工具 | `services/tools/browser_tools.py`、`services/browser/session_service.py` | 已有：open/snapshot/click/fill/select/press/scroll/tabs/upload/download/screenshot/confirm，HITL 与租约 fencing |
| Evaluation | `services/evaluation/runner.py`、`verifiers.py`、`scoring.py`、前端测评页 | 已有：真实 AgentRun 执行、独立验收、证据落盘、复杂度/任务类型聚合、pass@k；本轮补 L5 等级 |

审计中确认的**能力缺口**（本轮均已修复；关键路径带回归测试或真实冒烟）：

1. 投屏配置宣称 1.5x，但 Playwright context 的 `device_scale_factor=1` 覆盖了进程级 `--force-device-scale-factor`，页面真实 DPR=1，CDP 只是把 1280×800 放大成 1920×1200（伪高清）。
2. Agent 浏览器（agent 模式）按安全策略禁止访问 `*.preview.internal`，因此 Agent 无法打开自己项目 Workspace 的预览服务；项目预览面板与 Agent 浏览器是两套互不相通的链路。
3. 任务路由器 `_ANALYZE` 的英文 `read` 没有词边界，编码任务里出现 `README.md` 就会被判为“分析文档”，整轮进入文档图后失败。
4. Evaluation 复杂度只定义 L1–L4，没有任务书要求的 L5（自主软件工程/长程任务）。
5. 真实 L1 执行中暴露的运行时缺陷：`get_service_status` 跨 Session 访问 `WorkspaceService` 报 detached 实例错误；`start_service` 业务错误被记为 `unknown`、且沙箱命令/服务被误判为“外部业务副作用”，导致 `external_operation` 门禁把已成功启动的服务当成未核对副作用，Run 以 `needs_reconciliation` 收口；Agent 绑定的 preview 会话在 Run 结束后无观看端，被 Browser Service 按 120s 空闲回收但 DB 仍为 `ready`。

### 1.1 最终调用链（交付态）

```
用户在 Workspace 提交需求
  → POST /api/v2/runs → RunWorker → AgentRuntimeService._drive
  → RuntimeContext（user / session / project / model / browser / goal）
  → TaskRouter → DeepAgents 主图或 WorkPlan 分解
  → SandboxFilesBackend(/workspace) + execute_command / start_service
  → get_preview_url（Preview Grant）→ browser_open 识别预览地址 → preview 模式会话
  → Browser Service Chromium（CDP screencast，DPR/JPEG/帧间隔由配置控制）
  → Backend WebSocket Proxy → SandboxBrowserView Canvas；键鼠反向输入 + 控制租约
  → CompletionMiddleware / WorkPlan 步骤验收
      ├─ 单 Agent：verify_task + 工具账本 + 浏览器快照变化 + workspace digest
      └─ 工程图：Project Verifier（独立 Playwright/Chromium + tests/browser-checks.json）
  → verification（checks / artifacts / source_digest / stop_reason）
      ├─ passed → Run completed + 交付验收卡片
      └─ failed → Run failed → DefectRecord（验收失败自动登记）→ 修复轮/回归 → 复验
  → 验收契约：/api/v2/acceptance/contracts（冻结、逐项证据、gate）
  → Evaluation：/api/v2/evaluation/runs/import-evidence（真实 Run/Trial 追溯）
  → UI：VerificationCard 展示门禁/计数/源码 digest/未关闭缺陷
```

职责边界：Browser Service 只负责远程浏览器与投屏/输入；Workspace Sandbox 只负责文件、命令与服务生命周期；Project Verifier 是确定性回归引擎，不替代 Agent 探索式操作；CompletionMiddleware 与验收契约只做门禁，不由被测 Agent 自评；Evaluation 只导入真实证据，不重新执行模型。

---

## 2. 本轮代码改造

| 文件 | 改动 | 目的 |
|---|---|---|
| `backend/app/browser_service/manager.py` | `new_context(device_scale_factor=BROWSER_DEVICE_SCALE_FACTOR)`；`BrowserSession.persistent` 与 `_should_reap` 分支 | 让页面以真实 1.5x 渲染，CDP 输出 1920×1200 原生像素；Run 绑定的 preview 会话不按无观看端 120s 回收 |
| `backend/app/services/browser/session_service.py` | 新增 `_preview_target`；`tool_open` 按 URL 自动切 preview 会话；preview 会话内导航只允许本项目预览地址；`create_session`/`recover_session` 传 `persistent=bool(run_id)` | Agent 可安全访问自己的项目预览：重验 Grant 有效期、Sandbox/Service 状态、Workspace 归属当前项目、用户项目 ACL；不放开公网策略 |
| `backend/app/browser_service/main.py`、`backend/app/services/browser/browser_client.py` | 创建会话请求透传 `persistent` | 让 Backend 把“Run 绑定会话”语义传给 Browser Service |
| `backend/app/services/agent_runtime/tools/adapter.py` | `browser_open` 对平台预览地址（`preview_token`）跳过通用 URL 预检 | 预览域名是内部地址，不应被公网 URL 策略误拒；实际访问仍由 preview 会话策略约束 |
| `backend/app/services/tools/sandbox_tools.py` | `_service_by_name(..., db)` 同 Session 查询；`start_service` 把 `SandboxError` 转为 `retryable failed`；状态/停止/重启/预览统一走该函数 | 修复 detached 实例错误；业务错误不再记 `unknown` 触发 `external_operation` 门禁 |
| `backend/app/services/agent_runtime/tools/classification.py` | 新增 `SANDBOX_RUNTIME_TOOLS`（命令/服务工具）与 `BROWSER_INTERACTION_TOOLS`（页面操作/预览签名）；只读沙箱查询加入 `READ_ONLY_TOOLS` | 沙箱命令/服务、浏览器页面交互、只读查询都不是外部业务副作用，不应在步骤/完成门禁被判 `needs_reconciliation` |
| `backend/app/services/agent_runtime/service/stream.py` | `_browser_budget_applies` / `_browser_tool_limit_applies`：项目会话与 WorkPlan 任务不套 240s/40 次纯浏览器预算；续做消息继承 `_browser_verify_required` | 修复编码+浏览器验收任务被 240s/40 次预算在写文件或第一步验收时截断 |
| `backend/app/services/agent_runtime/completion.py` | `browser_verified` 完成检查：preview 会话可用、真实页面操作、且操作前后 Snapshot 文本出现可观察变化（`_browser_state_changed`）；`_preview_session_usable` 拒绝目录列表/空白标题 | 阻止“curl 200 / 代码检查 / 点击 succeeded 但页面没变”冒充浏览器验收（L1-02、L1-03 实录） |
| `backend/app/services/agent_runtime/service/config.py` | `_browser_required` 的沙箱工具收窄排除项目会话 | 项目会话必须保留 `get_preview_url` / `start_service` / `execute_command` |
| `backend/app/services/sandbox/service_manager.py` | `create_service` 名称/端口候选按行判断，禁止 `scalar_one_or_none` 多行崩溃 | 修复 `start_service` 抛 `MultipleResultsFound` 被记为 unknown |
| `backend/app/browser_service/manager.py`、`main.py`、`browser_client.py`、`session_service.py`、`contracts.py` | `_do_navigate` 按会话模式选策略；新增视口 resize 接口与 `browser_open` 复用会话真实 resize；Snapshot 返回 `viewport`/`layout`（含 `horizontal_overflow`） | 支持移动/桌面视口真实验收与响应式缺陷检测 |
| `sandbox/workspace_agent.py` | `_port_conflict` bind 兜底设置 `SO_REUSEADDR`，忽略 `EAFNOSUPPORT/EADDRNOTAVAIL` | 服务停止后可立即用新命令重启（TIME_WAIT 误报修复） |
| `backend/app/services/tools/sandbox_tools.py` | `get_preview_url` 文案说明可直接 `browser_open` | 让模型知道服务端会自动转换，不需要手工拼内部地址 |
| `backend/app/services/agent_runtime/task_router.py` | `_ANALYZE` 英文动词加词边界 | `README.md` 不再触发 `document_analyze` |
| `backend/app/services/evaluation/runner.py` | 复杂度新增 L5 | Evaluation 支持任务书 L5 长程工程任务 |
| `frontend/src/views/system/evaluation/shared.ts`、`frontend/src/api/evaluation.ts` | L5 标签与说明 | 前端显示 L5 |
| `backend/scripts/browser_perf_probe.py`（新增） | 真实 Chromium 性能基线探针 | 可重复测量 DPR/帧尺寸/点击延迟/滚动 FPS/帧龄/丢帧 |
| `backend/scripts/browser_preview_smoke.py`（新增） | Agent 项目预览 + Run 绑定会话持久性冒烟 | 复现 P0 预览链路与会话不被空闲回收的证据 |
| `backend/scripts/coding_e2e_task.py`（新增） | 通过平台真实对话入口提交编码任务并收集证据 | 任务集执行与证据留存，不替 Agent 写代码 |
| `backend/scripts/l1_03_acceptance.py`（新增） | 不依赖被测模型的独立浏览器验收：空提交校验 → 步骤切换 → 返回保留 → 提交 | 用真实 Preview Grant + Browser Service 断言业务结果，避免把模型自述当成绩 |
| `backend/app/services/agent_runtime/factory.py` | 新增 `uses_sandbox_files`：项目会话的文件工具始终走 SandboxFilesBackend，不再因 `_browser_required` 退回 StateBackend | L1-03 实录：`write_file` 报成功但沙箱目录为空，命令工具与文件工具看到两份文件，服务只能返回 Directory listing |
| `backend/app/services/agent_runtime/tools/adapter.py` | `SandboxError` 加入 `_DEFINITIVE_ERRORS` | Sandbox 配额/权限/启动失败属确定性失败；按 `unknown` 记账会让模型反复重试并阻塞完成门禁（L1-03 实录） |
| `backend/app/services/sandbox/service_manager.py` | 同名同命令重复 `start_service` 幂等返回当前服务；配额校验仅在真正新建服务记录时执行 | 避免“启动→验收→再启动”被判失败；停止的同名服务达到历史配额后仍可重启（L1-03 实录） |
| `backend/app/browser_service/manager.py`、`main.py`、`browser_client.py`、`session_service.py`、`tools/browser_tools.py`、`tools/policy.py`、`classification.py` | 新增 `browser_console` 工具：Browser Service 捕获 `console` / `pageerror`（含 `location.url`）与 `requestfailed`（method/url/failure，有界 300 条），主框架导航后清空旧记录；只读风险 | 动作 succeeded 但页面无变化、一直加载中或请求失败时，Agent 可读到 `Uncaught SyntaxError` / `nextStep is not defined` / `//api/expenses` 失败请求并据此修复前端（L1-03、L2-01 实录） |
| `backend/app/browser_service/manager.py` | 新增 `page.on("dialog")` 自动接受并记录 `dialog_log`（有界 50 条）；`console()` 返回 `dialog_count/dialogs` | Playwright 默认 dismiss 会让 `confirm()` 返回 false，页面“确认删除/确认提交”永不执行（L2-01 审计） |
| `backend/app/browser_service/manager.py` | 抽取 `_click_risk_reasons`：只有元素真实位于表单内（`has_form`）才按“表单提交按钮”拦截 | 非表单 `<button>` 的 `el.type` 默认是 `submit`，表格行内“编辑”被误拦截、必须人工确认（L2-01 编辑实录） |
| `backend/app/services/tools/browser_tools.py` | `browser_confirm_action` 描述新增“紧接原动作确认、不要先 Snapshot；`stale_element_ref` 时重新执行原动作再确认” | Snapshot 会刷新 `tab.snapshot_id`，待确认动作过期（L2-01 验收实录） |
| `backend/app/services/work_orchestrator/planner.py` | 规划系统提示新增规则 12：从零开发可运行应用属于代码任务，第一步必须 coding，不得规划 research / 要求外部来源，也不得让 coding 依赖 research | L2-02 首轮实录：从零开发工单系统被拆成 research→coding→start_service→browser_test→final_report，research 因“缺少引用来源”partial，后续步骤全部 skipped，Run failed（907s） |
| `backend/app/browser_service/manager.py` | Snapshot 收录隐藏的 `input[type=file]`（role=file、name 取 accept），元素带 `visible=false` 也返回引用 | 文件管理页面普遍把原生 file input 隐藏、用样式按钮代理；原 Snapshot 只收可见元素，Agent 无法定位上传框（L2-03 实录） |
| `backend/app/browser_service/manager.py` | 上传临时文件改为延迟 30s 清理（`_remove_file_later`），不在 `set_input_files` 返回后立即删除 | 页面 change 事件触发异步 fetch 读取 multipart body，立即删除会让 Chromium 报 `net::ERR_FILE_NOT_FOUND`，页面显示“上传出错：Failed to fetch”（L2-03 实录） |
| `backend/app/services/agent_runtime/sandbox_backend.py` | `_virtual` 拒绝 `/workspace/workspace/...` 重复前缀并给出修正路径 | 防止 `write_file` 报成功但命令工具/静态服务看不到文件（L1-03、L2-01 实录） |
| `backend/app/services/agent_runtime/factory.py` | 项目系统提示新增前端请求路径约束：使用 `api/...` 或 `/api/...`，禁止 `API_BASE="/"` + `"/api/..."` 拼出 `//api/...` | 避免预览页把 `//api` 当作协议相对地址导致整页加载失败（L2-01 实录） |
| `backend/tests/test_browser_tools.py` | 新增 preview 会话、跨项目拒绝、预览动作翻译、控制台诊断、页面变化门禁、项目会话文件后端用例 | 固化 P0 访问边界与 L1-03 修复 |
| `backend/tests/test_browser_session.py` | 新增 `persistent` 会话不被空闲回收用例 | 固化会话持久化修复 |
| `backend/tests/test_decision_architecture.py` | 新增 README 路由回归用例 | 固化修复 |
| `backend/tests/test_goal_runtime.py`、`test_sandbox_runtime.py`、`test_browser_policy.py` | 新增沙箱服务非外部副作用、同 Session 服务查询、预览 Token 识别用例 | 固化运行时修复 |
| `AGENTS.md` | 修正规则 103（context DPR 实测事实）、扩展规则 76（沙箱命令/服务非外部副作用）、新增规则 117（Agent 项目预览必须 preview 模式）、132–136（可点击文本/rect、dialog 响应、契约与缺陷门禁、失败 Run 自动缺陷登记） | 防止回归 |
| `backend/app/models/acceptance.py`、`backend/app/api/acceptance.py`、迁移 `f7a8b9c0d1e2` | 新增 `acceptance_contracts/acceptance_requirements/defect_records/defect_repair_attempts` 表与 API；冻结契约、逐项证据、digest 失效、缺陷修复/回归状态门槛 | Requirement/Test Contract 与 Defect Record 平台化（§3.2/§3.4） |
| `frontend/src/api/acceptance.ts`、`features/run/VerificationCard.vue`、`views/workspace/WorkspaceHome.vue` | 交付验收卡片新增契约摘要（门禁/计数/强制项/源码 digest）与未关闭缺陷列表，按项目 ID 拉取 `/api/v2/acceptance/*`；`npm run build` 通过，Playwright 真实浏览器截图验证 | 任务书 §3.6 对话内展示测试统计、缺陷与门禁 |
| `backend/app/api/ops/evaluation.py` | 新增 `POST /api/v2/evaluation/runs/import-evidence`：只导入真实 Run/独立验收证据，保留 outcome/score/run_id/evidence/stats，不执行模型 | 任务集与证据接入 Evaluation，首轮/最终对比可追溯（§3.7） |
| `backend/app/browser_service/manager.py`、`contracts.py`、`session_service.py` | Snapshot 收录 `cursor:pointer` 叶子文本并输出 `rect`；`BrowserElement.rect` 契约 | Agent 可操作待办文本；真实坐标点击/DPR/WS 性能测试（L1-01 实录） |
| `backend/app/services/browser/session_service.py`、`browser_client.py`、`browser_service/main.py`、`tools/browser_tools.py` | 新增 `browser_dialog_response`：预置 accept/dismiss 与 prompt 文本，响应一次有效、导航后清空；策略/分类登记为浏览器交互（非外部副作用） | 原生 prompt 编辑/取消可验收（L1-01 实录） |
| `backend/scripts/l1_01_acceptance.py`、`l1_02_acceptance.py`、`l2_01_acceptance.py`、`e2e_acceptance_seed.py`、`seed_defects.py`、`seed_coding_eval*.py`、`browser_perf_ws_client.py`、`tcp_proxy_perf.py` | 独立验收、契约/缺陷/Evaluation 种子、WebSocket 网络性能与慢客户端隔离 | 本轮证据生成与可复现命令 |
| `backend/app/services/acceptance/defect_autogen.py`、`service/stream.py` | Run 失败收尾时把阻塞性验收失败自动转为 DefectRecord（确定性 ID、幂等、证据引用 Run/Session/检查/产物；partial 不登记） | 任务书 §3.4 “零散失败信息统一转为缺陷记录” |

**安全边界（新增链路）：**
- 只接受 Grant Token 形状的地址（公开子域 / `/p/{token}/` / `*.preview.internal`），Token 必须能解析到未撤销、未过期、Sandbox ready、Service running 的 Grant；
- Grant 所属 Workspace 必须属于当前 Run 的项目，并再次复核用户项目 ACL；
- Agent 浏览器以 `preview` 模式创建，Browser Service 只允许 `*.preview.internal`，不能借此访问任意内网；
- 同一 Run 公网/预览模式切换会重建会话，不复用另一模式的 Context。

---

## 3. 内置浏览器性能与画质基线（P0 §3.8）

**方法：** 在 browser-service 镜像内启动独立 `BrowserManager`（同一份代码/Chromium），本地受控测试页（1280×800 CSS），真实 CDP screencast 与 WebSocket 客户端替身；同一进程单调时钟记录输入发送与帧到达，帧龄用 CDP `screencastFrame.metadata.timestamp`（epoch）与客户端到达时间计算。DPR 1/1.5/2 各跑 3 轮 × 100 点击 + 60s 连续滚动。**客户端网络 RTT/带宽与 Vue 前端解码耗时另见 3.2。**

| 指标 | DPR 1.0 | DPR 1.5 | DPR 2.0 | 参考目标 |
|---|---|---|---|---|
| 页面真实 DPR | 1 | 1.5 | 2 | 1/1.5/2 可验证 |
| 实际 JPEG 帧像素 | **1280×800** | **1920×1200** | **2560×1600** | 真实输出像素，不得伪造 |
| 点击 p50（3 轮各 100 样本） | 23.6 / 23.7 / 23.4 ms | 40.4 / 40.1 / 40.2 ms | 41.7 / 41.2 / 41.6 ms | ≤ 80 ms |
| 点击 p95 | 25.3 / 25.3 / 24.9 ms | 42.4 / 41.8 / 41.9 ms | 56.5 / 56.8 / 57.5 ms | ≤ 150 ms |
| 点击 p99 | 26.4 / 25.5 / 25.3 ms | 43.1 / 43.1 / 42.7 ms | 58.4 / 57.1 / 59.6 ms | 记录 |
| 失败样本 | 0 / 300 | 0 / 300 | 0 / 300 | 无丢失 |
| 连续滚动 60s 帧率 | **30.3 FPS** | **31.5 FPS** | **30.6 FPS** | ≥ 25 FPS |
| 可见帧龄 p95 | 26.4 ms | 30.2 ms | 52.6 ms | ≤ 150 ms |
| 服务端丢帧 | 0 | 0 | 0 | 慢客户端不阻塞 |
| JPEG 帧大小 / 截图 | 33.4KB / 77.8KB | 59.7KB / 140.9KB | 83.0KB / 205.0KB | — |

原始数据：[browser-perf-dpr1.json](evidence/browser-perf-dpr1.json)、[browser-perf-dpr1.5.json](evidence/browser-perf-dpr1.5.json)、[browser-perf-dpr2.json](evidence/browser-perf-dpr2.json)、[browser-perf-baseline.json](evidence/browser-perf-baseline.json)。

**画质原始截图（`--screenshot-out` 落盘，非帧缓存）：** [DPR 1.5 截图](evidence/browser-perf-dpr1.5.png)（1920×1200，136,054 字节）、[DPR 2 截图](evidence/browser-perf-dpr2.png)（2560×1600，188,636 字节）；对应运行数据 [browser-perf-dpr1.5-screenshot-run.json](evidence/browser-perf-dpr1.5-screenshot-run.json)、[browser-perf-dpr2-screenshot-run.json](evidence/browser-perf-dpr2-screenshot-run.json)。截图文件可直接用系统看图工具打开核对像素与文字清晰度。

### 3.2 30 分钟稳定性 / RTT / 带宽 / 多客户端

**30 分钟连续滚动（DPR 1.5，1280×800，单会话）：**

| 指标 | 实测 | 目标/说明 |
|---|---|---|
| 连续滚动时长 / 帧数 / FPS | 1800s / 57,246 帧 / **31.8 FPS** | ≥25 FPS；无黑屏 |
| 帧间隔 p95 / max | 34.0 / 51.3 ms | 无逐步变慢 |
| 可见帧龄 p50 / p95 | 10.6 / **37.1 ms** | p95 ≤150ms；长期滚动未变旧 |
| 服务端发送 / 丢弃 | 57,267 / **0** | 单客户端无丢帧 |
| 容器内存（含 Chromium） | 首採 263 MiB → 稳定 ~315–367 MiB | 无无界队列；30 分钟缓慢约 +1.7 MiB/min 后趋稳 |
| 探针进程 RSS | 37 → 51 MiB | 探针自身保存 5.7 万帧摘要的固定开销 |
| 合并黑屏/崩溃 | 0 | — |

原始数据：[browser-perf-30min.json](evidence/browser-perf-30min.json)（含 31 个每分钟内存样本）。

**真实 WebSocket 客户端 + 独立 TCP 代理注入（非公网链路，方法透明）：**

| 场景 | 点击 p50 | 点击 p95 | 失败 | 说明 |
|---|---|---|---|---|
| 直连（基线） | 26.3 / 26.1 / 26.2 ms | 27.6 / 27.6 / 27.3 ms | 0/300 | [browser-perf-ws-baseline.json](evidence/browser-perf-ws-baseline.json) |
| 代理单向 25ms（RTT≈50ms） | 77.3 / 77.3 / 77.3 ms | 79.0 / 78.9 / 78.5 ms | 0/300 | p95 ≤150；[browser-perf-ws-rtt50.json](evidence/browser-perf-ws-rtt50.json) |
| 代理单向 50ms（RTT≈100ms） | 127.6 / 127.7 / 128.0 ms | 129.8 / 129.7 / 129.4 ms | 0/300 | p95 ≤150；p50 超 80 属网络时延下限；[browser-perf-ws-rtt100.json](evidence/browser-perf-ws-rtt100.json) |
| 代理限速 2Mbps | 133.8 ms | 134.9 ms | 0/100 | p95 ≤150；p50 超 80 为带宽降级；[browser-perf-ws-2mbps.json](evidence/browser-perf-ws-2mbps.json) |
| 慢客户端 200ms/帧 | 27.2 ms | 29.6 ms | 0/30 | 快客户端不受影响；慢客户端收到 28 帧；[browser-perf-ws-slow-client.json](evidence/browser-perf-ws-slow-client.json) |
| 极慢客户端 1000ms/帧 | 26.8 ms | 30.3 ms | 0/20 | 慢客户端被服务端隔离关闭，快客户端正常；[browser-perf-ws-slow-1s.json](evidence/browser-perf-ws-slow-1s.json) |

**测量范围：** 直连基线、RTT 50/100ms 为 3 轮 × 100 点击；2Mbps 限速为 1 轮 × 100 点击，慢客户端为 1 轮 × 30/20 点击。限速与慢客户端未做 3 轮重复，按单轮结果记录，不据此声称统计稳定性。

**客户端解码/绘制（Chromium `createImageBitmap` + `drawImage`，2560×1600 JPEG，100 次）：** p50 16.5ms、p95 **17.7ms**、p99 19.5ms、max 23.8ms（DPR 1.5）。该数据是客户端渲染引擎的解码代理，不包含 `SandboxBrowserView.vue` 的 Vue 响应式/Canvas 调度开销；组件级埋点仍未接入。证据：[browser-decode.json](evidence/browser-decode.json)。

**输入可靠性 / resize / 重连（DPR 1.5，真实 `handle_input` + CDP）：**

| 场景 | 实测 | 结果 |
|---|---|---|
| 文本插入（`insert_text`，含中文） | 输入框值严格等于 `中文输入测试abc123` | 通过 |
| 按键 | `keydown` 1 次，`lastKey=Enter` | 通过 |
| 拖拽 | mousedown 1 / mousemove 6 / mouseup 1；元素内坐标 `(160,35)` 与预期 `(160,35)` 一致 | 通过 |
| 点击坐标 | `offsetX/offsetY=(640,150)`，与 1280×800 画布中心一致 | 通过 |
| 视口 resize | 1280×800 → 1024×700 新尺寸帧 **41.8ms**；恢复 **39.9ms** | 通过 |
| 断流重连 | 缓存首帧 0.8ms；重新采集的首个新帧 **53.7ms**；无丢帧 | 通过 |

说明：`insert_text` 验证的是文本提交链路（等价 IME 提交后的插入），未模拟真实输入法候选窗口与组合事件；拖拽为页面内鼠标按键序列，不是 HTML5 drag-and-drop 的 `dragstart/drop` 事件。证据：[browser-perf-input.json](evidence/browser-perf-input.json)、[browser-perf-input.png](evidence/browser-perf-input.png)。

**安全回归：** 跨项目 Grant 拒绝、过期 Grant、未授权 URL/私网 SSRF、控制租约竞争由 `backend/tests/test_browser_security.py`、`test_browser_policy.py`、`test_browser_control_lease.py`、`test_browser_egress_proxy.py`、`test_sandbox_security.py` 覆盖（全量 pytest 结果见交付说明）；本性能测试未放宽 URL Policy，预览 Grant 仍按项目 ACL 签发。

**局限：** RTT/带宽由独立客户端容器内的 TCP 代理注入，不是公网真实链路；前端已完成 Chromium `createImageBitmap`/`drawImage` 代理测量，但 `SandboxBrowserView.vue` 组件级解码/调度耗时与复杂 Canvas/WebGL 页面、多用户观看/多会话并发压力仍未实测。**改造前点击/帧率基线未采集**：首轮 `browser-perf-baseline.json` 已在 DPR 修复后运行（DPR=1.5、1920×1200），因此本表只能证明改造后达标与伪高清缺陷已修复（配置 1.5x vs 修复前实际 DPR=1 的记录见 `docs/Defect-Records.json` DEF-BROWSER-001），不能给出点击/FPS 的同环境前后差值。不得把本表当作公网或高负载结论。

---

## 4. Agent 访问自己项目预览（P0 §3.1）——已真实通过

不依赖模型的集成验证（真实 Sandbox + 真实 Preview Grant + 生产代码 `browser_open`/`browser_snapshot`/`browser_click`）：

1. 在项目 Workspace `/workspace` 写入测试页并启动 `python3 -m http.server 3011`，健康检查 `healthy`；
2. 通过 `get_preview_url` 同一签发逻辑创建 Grant，得到公开地址 `http://<token>.localhost:8081/`；
3. `browser_open(公开地址)` → 会话 `mode=preview`，内部地址 `http://<token>.preview.internal:8081/preview-probe.html`，Snapshot 命中页面标记，标题 `Agent 预览验收`；
4. `browser_click` 点击按钮后再次 Snapshot，页面文本变为 `clicked-agent-preview-e2e-ok`；
5. 清理会话与服务。

证据：[agent-preview-e2e.json](evidence/agent-preview-e2e.json)
安全负例：跨项目 Grant 被拒绝（`test_preview_url_from_other_project_is_rejected`）。

**Run 结束后会话保留（persistent）冒烟：** 复用 L1-01 已交付的 Workspace（project 32 / workspace 32 / service `web`）签发新 Grant，`browser_open` 以 preview 模式打开交付页面（标题「待办事项应用」），等待 **150s**（> Browser Service 120s 空闲阈值）后查询远端仍存活（1 个 Tab）、DB 状态仍为 `ready`。证据：[agent-preview-persistent.json](evidence/agent-preview-persistent.json)。

---

## 5. 真实模型任务执行（L1-01 / L1-02）——已真实完成

### 5.1 L1-01 待办事项应用

任务原文（L1-01 待办事项应用，纯前端 + localStorage + 内置浏览器验收）通过平台真实入口提交（`POST /api/v2/runs`，项目会话、`approval_mode=auto`、`browser_enabled=true`）。

历史失败运行（保留证据，用于说明修复来源）：

| Run ID | 结果 | 原因 |
|---|---|---|
| `d92d3b94f7b144159f557caa439e1ba9` | failed | `README.md` 被误判为文档分析（已修复） |
| `5e40aef32e5b479eb5c326495239f793` | failed（278s） | 供应商 **503 当前服务繁忙**；WorkPlan 已规划 3 步（coding/service/browser_validation），写入 1 个文件后步骤失败 |
| `816db213ceee484e80e7899325a501f5` | failed（100s） | 供应商 **400 无法读取模型目录** |
| `598e52954572456cbf0c05b51b0188f5` | failed（296s） | 供应商 **503**（再次） |
| `v6` 运行 | needs_reconciliation | 预览浏览器链路已真实跑通（preview 会话、Snapshot、点击、确认），但 `start_service` 业务错误被记为 `unknown`，且沙箱服务启动被误判为外部业务副作用，触发 `external_operation` 门禁 |

v6 证据：[l1-01-v6-preview-browser-worked-gate-blocked.json](evidence/l1-01-v6-preview-browser-worked-gate-blocked.json)；供应商故障证据：[l1-01-run-provider-503.json](evidence/l1-01-run-provider-503.json)、[l1-01-run-provider-503-v4.json](evidence/l1-01-run-provider-503-v4.json)。

**首轮运行（后经独立验收否定“编辑/切换”结论）：**

| 项 | 结果 |
|---|---|
| Run ID | `36d854ce453d4830a36014113b73059c`（project 32 / conversation 364） |
| Run 状态 | completed，耗时 370.8s |
| 工作区交付物 | `index.html`、`styles.css`、`app.js`、`README.md`（4 个文件） |
| 浏览器会话 | `bra11b2977017f4e4aa5d367fa45255d`，`mode=preview`，标题「待办事项应用」 |
| 工具链 | `start_service` → `get_preview_url` → `browser_open` → `browser_batch` → `browser_snapshot` → `browser_confirm_action` 等 |
| 交付内容 | 最终回答声称新增/编辑/筛选/删除/刷新全部通过；**但源码实际没有编辑入口** |
| 独立验收 | 原 `verification.status=passed` 只核对 `answer_present` / `artifact_produced`，未按需求逐项断言，属于错误成功判定 |

证据：[l1-01-v8-completed.json](evidence/l1-01-v8-completed.json)。

**独立验收发现的真实缺陷与修复：**

| 缺陷 | 证据 | 修复 |
|---|---|---|
| 点击待办文本无法切换完成状态（inline onclick + addEventListener 重复绑定，切换两次） | [l1-01-independent-acceptance.json](evidence/l1-01-independent-acceptance.json) 首次运行 filter 断言失败 | 被测 Agent 修复事件绑定 |
| 页面没有编辑入口，最终报告却声称编辑成功 | 源码核对 + 独立验收“缺少编辑入口” | 被测 Agent 增加编辑按钮 + prompt |
| Snapshot 未收录 addEventListener 可点击文本 | 待办文本不在 elements | 平台补 `cursor:pointer` 叶子节点；新增 `browser_dialog_response` 支持 prompt 文本 |

**修复后运行（真实模型）：** `e542b6b1d5ef4a51970ab91ca2a024b5`，completed 395s；独立浏览器验收 `docs/evidence/l1-01-independent-acceptance.json` **passed**：新增 2 条 → 点击文本切换完成 → 未完成/已完成筛选正确 → 编辑为“买牛奶和面包-…” → 删除第二条 → 刷新后剩余数据保留 → Console 0 错误。契约 `L1-01` 6/6 P0/P1 项 passed；缺陷 DEF-APP-007/008、DEF-SNAP-001、DEF-DIALOG-002 已关闭。

**结论（如实记录）：** L1-01 首轮 `completed` 含错误成功（编辑未实现、切换失效）；该结论已被独立验收与源码核对否定。修复后应用功能与浏览器证据均通过。这是本轮 Requirement/Test Contract 与 Defect Record 闭环的真实来源。

### 5.2 L1-02 响应式数据仪表盘（含真实缺陷修复闭环）

任务：响应式数据仪表盘，必测图表切换、日期筛选、空数据、桌面/移动布局。执行过程同时作为平台缺陷发现来源（每次失败均保留证据）：

| Run ID | 结果 | 原因与平台修复 |
|---|---|---|
| `dad79a4752dc443aa3e3dce9fe02a1be` | limit_exceeded（240s） | 编码任务被误套纯浏览器 240s 总预算；修复为项目会话/WorkPlan 不套用（`_browser_budget_applies`） |
| `c5a67154018442bd95c930e64b56ed5e` | failed（686s） | 完成门禁把浏览器页面操作判为“外部副作用”；修复 `BROWSER_INTERACTION_TOOLS` 与只读沙箱工具分类 |
| `e8bac232e277410196e569b172316e01` | completed（假成功） | 续做消息丢失浏览器要求，模型承认“无法用浏览器”却标记 completed；修复续做继承与 `browser_verified` 门禁 |
| `949b1f42e111498d8675d36f9c286faa` | **completed（220.8s）** | 真实浏览器验收：preview 会话、图表切换、日期筛选/空状态、重置；并修复默认日期与示例数据不匹配的业务 bug |
| `12f6704074e54a8794b81081f364e83b` 等 | failed | 继续暴露视口导航策略、40 次浏览器上限、服务名/端口多行查询等门禁缺陷；均已修复并带回归测试 |
| `e7f5829255d94cfa94d9deea068a9dd5` | **completed（220.8s）** | 移动/桌面视口 Snapshot：390×844 下 `scroll_width=418 > client_width=390`（真实横向溢出）；1280×800 正常 |
| `6a8f45ba0fd648b893eb5a945c934efd` | **completed（300.7s）** | 修复 CSS 后双视口复测：390 `scroll_width=390 / horizontal_overflow=false`，1280 `overflow=false`；真实 click/fill；`browser_verified` 通过 |

**闭环结论：** L1-02 完成了任务书要求的“真实缺陷发现 → 定位 → 跨文件修复 → 双视口回归”：内置浏览器在移动视口测得横向溢出（418>390），模型修改 `style.css`（容器 `max-width:100%`、`box-sizing:border-box`、`overflow-x`）后复测 `horizontal_overflow=false`，并保留修改文件 digest 与两次 Snapshot 数据。证据：[l1-02-budget-blocked.json](evidence/l1-02-budget-blocked.json)、[l1-02-resume-failed.json](evidence/l1-02-resume-failed.json)、[l1-02-completed.json](evidence/l1-02-completed.json)、[l1-02-mobile-completed.json](evidence/l1-02-mobile-completed.json)、[l1-02-overflow-fixed.json](evidence/l1-02-overflow-fixed.json)。

**后续独立验收发现的新缺陷（空状态 undefined）：** 独立脚本 `backend/scripts/l1_02_acceptance.py` 在无数据日期范围测得指标环比显示“↑ undefined%”，判定失败并记录 DEF-UI-005。修复 Run `72a9b57a79784d40b69306026e27927d` 把 app.js 空数据分支显式设为 `0.0`，但该 Run 自身收尾仍为 **failed**（完成门禁未通过，模型后续误用 browser_search）；应用修复已落盘。修复后的独立验收 **passed**：默认 49,190/30/0.06% → 图表切换截图哈希不同 → 日期筛选 6,560/5/0.08% → 空状态“暂无数据”且无 undefined → 重置恢复 → 390×844 `horizontal_overflow=false` → Console 0 错误。证据：[l1-02-fix-run.json](evidence/l1-02-fix-run.json)、[l1-02-acceptance.json](evidence/l1-02-acceptance.json)。该案例如实体现“执行状态（failed）”与“应用验收状态（passed）”分离。

**说明：** 上述失败运行是平台门禁/预算缺陷的真实来源，不是伪造数据；每个缺陷修复后均有对应单测。本轮变更相关模块定向回归 **271 passed**；全量套件存在既有 pytest-asyncio 事件循环/共享夹具问题（1082 passed / 18 failed / 347 errors，失败用例单独复跑可通过，详见 §8 差距），未把该结果冒充为全量通过。

### 5.3 L1-03 多步骤表单（真实缺陷修复闭环——已通过）

任务：从零开发 3 步表单（姓名/邮箱 → 地址/手机号 → 确认提交），必测必填校验、步骤切换、错误提示、返回后数据保留，并要求用内置浏览器真实验收。全新项目 37 / 会话 371。

| Run ID | 结果 | 说明 |
|---|---|---|
| `b679a4328bf94f2e9e61328dee4cad54` | cancelled（缺陷复现） | 用户要求浏览器验收后文件工具退回 StateBackend：`write_file` 返回成功但沙箱 `/workspace/multistep-form` 为空，服务返回 Directory listing；模型反复查找不存在的文件。证据 [l1-03-state-fs-divergence.json](evidence/l1-03-state-fs-divergence.json) |
| `69195ac923af4f62a4578c7030093689` | completed（**错误成功判定**） | 270.8s，preview 标题「多步骤表单」，但 snap_1~snap_7 文本始终停在第 1 步；`script.js` 末尾残留 HTML `</script>` 导致整段脚本语法错误。旧门禁只校验 preview + 动作 succeeded，模型据此宣称完成。证据 [l1-03-baseline3.json](evidence/l1-03-baseline3.json) |
| `5736e041388c45b9996d9432f4622f79` | failed（621s） | 用户反馈“点击下一步无反应”后，模型改错方向（归因 CSS/校验逻辑），未发现脚本语法错误；完成门禁已能拒绝其“预期验收结果”。证据 [l1-03-fix2-failed.json](evidence/l1-03-fix2-failed.json) |
| `d289bc03c81a49a192fbf8b0c3c7f5f3` | failed（451s） | 新增 `browser_console` 后模型读到 `nextStep is not defined`，但仍未修复函数作用域；随后重复 `start_service` 被拒，模型误读为“达到上限”并放弃。证据 [l1-03-fix3-failed.json](evidence/l1-03-fix3-failed.json) |
| `b5750adbb5e443bfaa220c07ce5bef68` | cancelled（13min） | 模型改用 `nohup`/`fuser` 手工管理服务并浏览公网站点（Drupal/360 搜索），偏离任务；已取消。其最终编辑把函数挂到 `window`，脚本语法错误消除 |
| `67c1d221e14d4eb6b135427b0163a7c5` | completed（**错误成功判定**） | 621.3s；模型把摘要内容改为“提交成功 + 摘要”，但仍隐藏所有步骤卡片（摘要就在第 3 步卡片内）并隐藏步骤条 → 提交后页面空白。`browser_verified` 只要求“页面发生变化”，空白页也满足，故放行。独立验收复跑最后一次 Snapshot 文本为空。证据 [l1-03-fix6-completed.json](evidence/l1-03-fix6-completed.json)、[l1-03-independent-acceptance.json](evidence/l1-03-independent-acceptance.json) |
| `5fa0f781a4ff49ada5891095e92bf6e7` | **completed（416.0s）** | 用户反馈“提交后整页空白”；模型定位到 `submitForm` 隐藏第 3 步卡片（摘要所在）与步骤条，移除隐藏逻辑后保留第 3 步可见。内置浏览器完成 4 次 fill、4 次 click、3 次 Snapshot、2 次控制台诊断并复验通过。证据 [l1-03-fix7-completed.json](evidence/l1-03-fix7-completed.json) |

**独立浏览器验收（不依赖模型）：** [l1_03_acceptance.py](../backend/scripts/l1_03_acceptance.py) 通过真实 Preview Grant + Browser Service 执行完整业务流。修复前证据 [l1-03-independent-acceptance-failed.json](evidence/l1-03-independent-acceptance-failed.json)，最终通过证据 [l1-03-independent-acceptance.json](evidence/l1-03-independent-acceptance.json)：

| 场景 | 修复前 | 最终 |
|---|---|---|
| 空提交显示“姓名是必填项 / 请输入有效的邮箱地址” | 通过 | **通过** |
| 合法填写进入第 2 步（地址/手机号） | 通过 | **通过** |
| 填写第 2 步进入第 3 步（确认摘要） | 通过 | **通过** |
| 返回上一步，地址/手机号输入框 `filled=true` | 通过 | **通过** |
| 提交后页面可见“提交成功”与摘要 | 失败（页面被清空，摘要不可见） | **通过**（Snapshot 文本含“提交成功”“姓名：张三”“邮箱：test@example.com”“地址：上海市浦东新区”“手机号：13800138000”） |

**结论：** L1-03 已通过真实模型执行和独立浏览器验收：模型在用户反馈“提交后页面空白”后定位到 `submitForm` 隐藏了摘要所在的第 3 步卡片，移除隐藏逻辑并完成 5 项业务验收。平台同时修复了 6 类会制造“假成功”的门禁/链路缺陷；最终判定以独立验收证据为准，不以模型自述为准。

### 5.4 L2-01 个人记账系统（已通过）

任务：从零开发个人记账系统（Python 标准库 + SQLite，数据持久化到 `/workspace`），必测收支新增/编辑/删除、分类汇总、日期筛选、服务重启后数据仍存在。

| Run ID / 检查 | 结果 | 说明 |
|---|---|---|
| `0e21010dd1e1486aba8b7a9ce443896c` | limit_exceeded（1007s） | 模型写出 `server.py`/`index.html`/`expenses.db` 并启动服务，但在端口/服务状态冲突上反复尝试，被“连续无进度”保护暂停。证据 [l2-01-limit-exceeded.json](evidence/l2-01-limit-exceeded.json) |
| 独立接口冒烟（sandbox 内直连 8080） | **通过** | 新增收入 100/支出 30、非法金额 400、列表、分类汇总、日期范围、更新为 120、删除第二条均返回正确；重启服务后数据仍为 120 |
| 独立浏览器验收（首轮） | **失败** | 页面一直显示“分类汇总 加载中...”，控制台 `Failed to fetch`；前端 `API_BASE="/"` 拼出 `//api/expenses`（协议相对地址） |
| `9274db2cb7c44a27a5dba37b2f36be99` | completed（**错误成功判定**） | 516s；模型把 `API_BASE` 改为 `""`，页面可加载数据，但新增表单缺少 `name`，`new FormData(form)` 取不到字段，点击“添加记录”始终显示四条校验错误。模型看到错误仍宣称完成；门禁只要求页面变化，未识别业务失败。证据 [l2-01-fix3-completed.json](evidence/l2-01-fix3-completed.json) |
| `dd3a9bb363de47eea63fefb74ed4bc72` | completed（350.9s） | 模型把新增表单改为按 DOM id 读取值（`type/amount/category/date/remark`），不再依赖 `name`；独立验收确认新增/汇总/筛选/删除/刷新通过，但编辑表单仍不可见（`hidden` 的 `display:none !important` 覆盖 `.show`）。证据 [l2-01-fix4-completed.json](evidence/l2-01-fix4-completed.json) |
| `8e332cdfee0c48ac969dfdfa37cd4f4d` | failed（546.7s） | 模型修复 `openEdit`（移除 `hidden`、添加 `show`），但把服务命令改成 `python3 -m http.server`，`/api/expenses` 返回 404，页面列表为空；Run 如实失败。证据 [l2-01-fix5-failed.json](evidence/l2-01-fix5-failed.json) |
| `f366de0dc38247b2987a163212637f54` | completed（511.1s） | 模型把服务恢复为 `python3 server.py`（工作目录 `/workspace/expense-app`，端口 8080），在浏览器中完成新增/编辑/删除/重启验证。证据 [l2-01-fix6-completed.json](evidence/l2-01-fix6-completed.json) |
| 独立浏览器验收（最终） | **通过** | [l2-01-independent-acceptance.json](evidence/l2-01-independent-acceptance.json)：空数据打开 → 新增收入 200/奖金 + 支出 50/餐饮 → 分类汇总正确 → 日期筛选两条都在 → 编辑餐饮为 60 + 备注“修改后午餐” → 删除奖金 → 重新打开后 60 仍在 → 重启服务后 60 与备注仍存在 |

**结论：** L2-01 已通过真实模型执行和独立浏览器验收。验收过程中发现并修复了 3 个会阻塞真实 Agent 的平台缺陷（见下），以及 2 个应用缺陷（新增表单缺 `name`、编辑表单被 `hidden` 覆盖）——后者由被测 Agent 修复，Trae 未代写应用代码。

**由 L1-03 / L2-01 暴露并已修复的平台缺陷：**

1. 项目会话 + 浏览器验收时文件工具退回会话虚拟文件系统 → `factory.uses_sandbox_files` 固定走 Sandbox；
2. `browser_verified` 只核对“有 preview 会话 + 有成功动作”，不核对页面是否真的变化 → 增加操作前后 Snapshot 文本对比；
3. Sandbox 域名错误被记为 `unknown` → `SandboxError` 归入确定性失败；
4. 同名同命令重复 `start_service` 被判失败、复用已停止服务仍受历史配额限制 → 幂等返回 + 仅新建时校验配额；
5. 缺少浏览器控制台诊断 → 新增 `browser_console`（`console` + `pageerror`，主框架导航后清理旧记录），系统提示要求“动作成功但页面无变化”时先查控制台；
6. 完成门禁只要求“页面发生变化”，提交后整页变空白也能通过 → `_browser_state_changed` 要求最后一次快照存在可见文本（空白页判失败），缺口提示明确要求“成功提示与摘要真实可见”；
7. 浏览器控制台只给 `Failed to fetch`，没有失败请求 URL → `browser_console` 增加 `requestfailed` 捕获（method/url/failure）与控制台 `location.url`，主框架导航后清理；
8. 模型把工作目录再次拼进绝对路径（`/workspace/workspace/...`），`write_file` 报成功但命令工具看不到 → `sandbox_backend._virtual` 明确拒绝重复前缀并给出修正路径；
9. 前端 `API_BASE="/"` 与 `"/api/..."` 拼出 `//api/...`（协议相对地址）→ 项目系统提示新增请求路径约束（相对路径 `api/...` 或 `/api/...`）。
10. 非表单内的 `<button>` 被误判为“表单提交按钮”：HTML 规范下未声明 `type` 的按钮 `el.type` 默认 `submit`，表格行内“编辑”按钮因此被高风险策略拦截、必须人工确认（L2-01 编辑实录）→ `_click_risk_reasons` 只在元素真实位于表单内（`has_form`）时才按提交按钮处理。
11. 原生 `confirm()` 被 Playwright 默认 dismiss，`deleteExpense` 的确认分支永远返回 false，删除不会执行（L2-01 审计）→ Browser Service 新增 `page.on("dialog")` 自动接受并记录 `dialog_log`（有界 50 条），`browser_console` 返回 `dialog_count/dialogs`。
12. `browser_confirm_action` 前插入 `browser_snapshot` 会让待确认动作的 `snapshot_id` 过期，确认返回 `stale_element_ref`（L2-01 验收实录）→ 工具描述明确要求“紧接原动作确认、不要先 Snapshot”；验收脚本在取快照前完成确认。

### 5.5 L2-02 工单管理系统（已通过）

任务：从零开发工单管理系统（Python 标准库 + SQLite），必测创建、分派、状态流转（非法流转拒绝）、关键字搜索、状态/优先级筛选、刷新与服务重启后一致。

| Run ID / 检查 | 结果 | 说明 |
|---|---|---|
| `300ecf00aad14164bf46ed8228c792b6` | failed（907s） | 规划器把“从零开发应用”拆成 research→coding→start_service→browser_test→final_report，research 因“缺少引用来源”partial，后续步骤全部 skipped。已修复规划系统提示（规则 12：从零开发应用属代码任务，不得规划 research）。证据 [l2-02-run1-failed.json](evidence/l2-02-run1-failed.json) |
| `cd2fa5ffeaa64d54819dff57975509d9` | failed（871.8s） | 服务已能返回 API，但 `/` 只返回 JSON、未提供 `static/index.html`；模型试图另起静态服务器，未完成浏览器验收。证据 [l2-02-run2-failed.json](evidence/l2-02-run2-failed.json) |
| `b3287e7cacb24ac99241a21db22b2ff5` | failed（501.3s） | 模型已修复静态页服务与页面内分派模态框，但其自身浏览器验收未通过，Run 如实失败；应用代码已落地。证据 [l2-02-run3-failed.json](evidence/l2-02-run3-failed.json) |
| 独立浏览器验收 | **通过** | [l2-02-independent-acceptance.json](evidence/l2-02-independent-acceptance.json)：创建工单 A（标题/描述/优先级 1/张三）与 B → 页面内模态框把 B 分派给李四 → A 连续流转到已完成、第三次流转提示“当前状态不可再流转” → 关键字搜索 B → 状态筛选“已完成”只剩 A → 优先级筛选“1 - 最高”只剩 A → 刷新后 A/B 与指派人一致 → 重启服务后仍一致 |
| 独立接口核对 | **通过** | [l2-02-api-check.json](evidence/l2-02-api-check.json)：A 状态已完成、B 状态待处理且指派李四；待处理直接流转到已完成返回 400“非法流转”且状态不变；标题为空、优先级 9 均返回 400 |

**结论：** L2-02 已通过独立浏览器验收与接口核对；3 次真实模型运行均如实失败（规划器缺陷、静态页缺失、模型自验未过），最终交付物由被测 Agent 修复，Trae 未代写应用代码。规划器缺陷已作为平台修复落地。

### 5.6 L2-03 文件管理系统（已通过）

任务：从零开发文件管理系统（Python 标准库 + SQLite），必测上传、类型/大小校验、列表、预览/下载、重命名、删除、重启持久化。

| Run ID / 检查 | 结果 | 说明 |
|---|---|---|
| `e3fdcca249474cfeba11cb0723f829d0` | limit_exceeded（1137s） | 服务多次重启后进程 exit -9，模型在 curl/execute_command 上反复尝试，被“连续无进度”保护暂停。证据 [l2-03-run1-limit-exceeded.json](evidence/l2-03-run1-limit-exceeded.json) |
| 平台修复 | — | ① Snapshot 收录隐藏 `input[type=file]`（role=file）；② 上传临时文件延迟 30s 清理，避免页面异步 fetch 读取 multipart 时文件已被删除 |
| `e64ddeccfad744e481fdfba5ea6244bf` | completed（220.5s） | 模型用 `browser_upload` 上传合法 txt/png、验证 .exe 与 2MB 超限拒绝、预览/重命名/删除/刷新/重启；证据 [l2-03-run2-completed.json](evidence/l2-03-run2-completed.json) |
| 独立浏览器验收 | **通过** | [l2-03-independent-acceptance.json](evidence/l2-03-independent-acceptance.json)：空列表 → 上传 hello.txt（20 B）→ `.exe` 明确拒绝 → 超 2MB 拒绝且列表不新增 → 上传 photo.png（70 B）→ 文本预览显示 “hello world from E2E” → 重命名为 hello-renamed.txt → 确认删除 → 刷新只剩 photo.png → 重启服务后 photo.png 仍在。超限时页面提示为通用“上传失败”（服务端具体 error 未回显），拒绝行为正确 |

**结论：** L2-03 已通过真实模型执行与独立浏览器验收。

### 5.7 L3-01 库存管理系统（已通过 + 中断恢复）

任务：从零开发库存管理系统（Python 标准库 + SQLite），必测入库/出库、库存不足拒绝、重复请求不重复扣减、预警、统计一致、刷新/重启持久化、390px 无横向溢出。

| Run ID / 检查 | 结果 | 说明 |
|---|---|---|
| `c24afc1f7d684c20bc1704e2444d1ee6` | cancelled（~18min） | 模型长时间用 execute_command/curl 自测，未进入浏览器验收；由验收方主动取消，作为 L5-03 中断现场。取消时 `server.py` 被覆盖为 43 字节，服务崩溃 `AttributeError: 'InventoryHandler' object has no attribute 'send_json'`，DB 为空 |
| `e836062e35ff4775ae67f6043370627b` | failed（1683.4s） | 恢复 server.py 后 `GET /` 仍 404，健康检查超时导致 preview 会话 failed；模型误用 browser_search 打开公网页面 |
| `35c5728148fc4fd2a1bc9c67b5c113ef` | completed（716.5s） | 修复 `GET /` 静态页、`warning_threshold` 按请求保存、商品明细显示全部商品与预警标记后，用内置浏览器完成入库/出库/拒绝/预警/刷新/重启/390 视口验收。证据 [l3-01-run3-completed.json](evidence/l3-01-run3-completed.json) |
| 独立浏览器验收 | **通过** | [l3-01-independent-acceptance.json](evidence/l3-01-independent-acceptance.json)：建“验收商品/ACC-001/阈值20”与“预警商品/WARN-001/阈值5”→ 入库 100 → 出库 30（库存 70）→ 出库 80 提示“库存不足 (当前 70)”且库存不变 → 统计 2/70/1 → 预警行存在 → 刷新一致 → 重启服务一致 → 390×844 视口 `horizontal_overflow=false`（dpr=1.5） |
| 独立接口幂等核对 | **通过** | [l3-01-api-check.json](evidence/l3-01-api-check.json)：同一 request_id 重复入库只加一次（80），重复出库只扣一次（70）；第二次均返回 `duplicate` |

### 5.8 L5-03 中断恢复（已通过）

- 中断：L3-01 运行 `c24afc1f7d684c20bc1704e2444d1ee6` 被取消；现场 `server.py` 仅 43 字节、服务崩溃、DB 空。
- 恢复：`e836062e` 恢复代码但未修好静态页（failed 1683.4s）→ `35c57281` 修复完成（completed 716.5s）。
- 副作用核对：[l5-03-db-after-resume.json](evidence/l5-03-db-after-resume.json)：2 个商品（ACC-001 库存 70、WARN-001 库存 0），同一 request_id 的入库/出库流水各 1 条，无重复创建/重复扣减。
- 结论：[l5-03-interrupt-resume.json](evidence/l5-03-interrupt-resume.json) 记录完整链路，恢复后通过 L3-01 全部独立验收。

### 5.9 L5-02 预置缺陷项目自主修复（已通过）

**夹具仓库：** [legacy-inventory](../backend/scripts/fixtures/legacy-inventory)（初始 commit `81989c9`），包含 `server.py`、`index.html`、只读 `tests/verify.py` 与 README。5 个注入缺陷见 [L5-02-Defect-Injection.md](L5-02-Defect-Injection.md)：

| 编号 | 注入缺陷 | 初始 `verify.py` 表现 |
|---|---|---|
| D-01 | 出库不检查库存 | `reject_insufficient_stock` failed（出库 80 成功） |
| D-02 | API 返回 `current_stock` 而非 `stock` | `product_has_stock_field` / `initial_stock_zero` failed |
| D-03 | 出库不 commit | `outbound_30` / `outbound_persisted` failed（DB 回退） |
| D-04 | 不校验 request_id 幂等 | `duplicate_inbound/outbound_idempotent` / `request_logs_unique` failed |
| D-05 | 入库/出库后不刷新列表 | 浏览器中库存与统计保持旧值，需手动刷新 |

| 阶段 / Run | 结果 | 说明 |
|---|---|---|
| 初始 `tests/verify.py` | failed（9/11） | [l5-02-initial-verify.json](evidence/l5-02-initial-verify.json) |
| `93a3e2f8a10a453686c87efce6723ee8` | failed（596.3s） | 模型修复 D-01~D-04，但自验因固定 SKU 重复创建未通过；未发现 D-05。证据 [l5-02-run1-failed.json](evidence/l5-02-run1-failed.json) |
| 测试隔离修正 | — | `verify.py` 改为每次使用唯一 SKU（避免重复运行冲突，不放宽任何断言）；复制到 sandbox |
| `8d44e9ab0544404cbc90940c6f226714` | failed（841.8s） | 模型修复 D-05（入库/出库成功后调用 `loadProducts()`）；服务被改成 `test-verify` 名称导致自验失败。证据 [l5-02-run2-failed.json](evidence/l5-02-run2-failed.json) |
| 最终 `tests/verify.py` | **passed（11/11）** | [l5-02-final-verify.json](evidence/l5-02-final-verify.json) |
| 独立浏览器验收 | **通过** | [l5-02-independent-acceptance.json](evidence/l5-02-independent-acceptance.json)：创建商品 → 入库 100（不手动刷新即显示库存 100）→ 出库 30（70）→ 出库 80 提示“库存不足”且库存 70 → 刷新一致 → 重启服务一致 |

**结论：** L5-02 通过：被测 Agent 在不告知缺陷位置的前提下，通过只读测试用例复现并修复 5 个注入缺陷，最终测试与独立浏览器验收全部通过；未修改测试目录（哈希核对一致）。

### 5.10 验收契约、缺陷记录与 Evaluation（平台化）

| 平台能力 | 实现 | 真实验证 |
|---|---|---|
| Requirement/Test Contract | 表 `acceptance_contracts` / `acceptance_requirements` + API `/api/v2/acceptance/contracts`；冻结后禁止改预期，passed 强制 digest/run/test_version/证据/required_evidence，digest 变化失效历史结果 | 9 个任务 53 项已冻结并写入证据；全部 gate `passed`（L1-01 6/6、L1-02 7/7、L1-03 4/4、L2-01 6/6、L2-02 6/6、L2-03 7/7、L3-01 8/8、L5-02 6/6、L5-03 3/3） |
| Defect Record | 表 `defect_records` / `defect_repair_attempts` + API；severity/category/expected/actual/reproduction/evidence/root_cause/repair_plan/attempts/regression_results；Run 收尾 `failed` 且 `verification.status=failed` 时由 `acceptance.defect_autogen` 自动登记阻塞性失败（确定性 ID、幂等、证据含 Run/Session/检查/产物），`partial` 中断不登记 | `docs/Defect-Records.json` 32 条导入；30 条 verified，2 条低危 open；每轮修复含 changes/verification/source_digest；自动登记由 `tests/test_defect_autogen.py`（3 passed）与 `tests/test_acceptance_contract.py`（5 passed）覆盖 |
| Evaluation 集成 | `/api/v2/evaluation/runs/import-evidence`（只导入真实证据，不执行模型）；数据集 + Trial 保留 run_id/evidence/source_digest/gate | 数据集 ID 21（9 项）；首轮 Run 30 = 0/9（pass_rate 0），最终 Run 31 = 9/9（pass_rate 1.0，Run 29 为同证据早期导入）；可按数据集/Agent 筛选、查看 Trial 明细 |

**边界：** Evaluation 的首轮/最终数据由真实 Run/独立验收证据导入，不是 Evaluation Runner 重新执行模型；这保证评分不被模型自评替代，但复跑需重新走平台真实入口。平台契约/缺陷/Evaluation 汇总快照：[acceptance-contracts-summary.json](evidence/acceptance-contracts-summary.json)。

### 5.11 L5-03 多阶段长任务与中断恢复

L3-01 运行 `c24afc1f7d684c20bc1704e2444d1ee6` 中途取消时，`/workspace/inventory-app/server.py` 被写成 43 字节、服务 `AttributeError: no send_json`、数据库为空；续做 `e836062e...` 仍 failed（GET / 404、预警阈值硬编码），最终 `35c57281...` completed 716.5s。独立验收 `l3-01-independent-acceptance.json` passed；`l5-03-db-after-resume.json` 证明 2 个商品、同一 request_id 入库/出库流水各 1 条、库存 70，恢复过程无重复副作用。证据：[l5-03-interrupt-resume.json](evidence/l5-03-interrupt-resume.json)、[l5-03-db-after-resume.json](evidence/l5-03-db-after-resume.json)。

---

## 6. 与任务书的差距清单

| 任务书项 | 状态 |
|---|---|
| §3.1 Agent 访问自身 Workspace 预览 | **已完成**：无模型集成验证 + 真实 L1 Run 均通过；跨项目 Grant 被拒绝；Run 结束后会话保留（persistent） |
| §3.2 Requirement/Test Contract | **已完成（平台表 + API）**：`acceptance_contracts` / `acceptance_requirements` 冻结契约，逐项保存 requirement_id、优先级、验收类型、模块/页面/API/业务规则、test_case_id、预期/实际、必需证据、状态、source_digest、run_id、test_version；`passed` 强制校验 digest 一致、Run/测试版本、可追溯证据与 required_evidence；digest 变化自动失效历史结果；9 个任务/53 项已落库，gate 全部 passed。测试源码与被测代码边界仍由独立验收脚本目录约定，未做文件系统级隔离 |
| §3.3 真实浏览器 E2E（探索式 + 确定性） | **已完成本轮范围**：L1-01～L1-03、L2-01～L2-03、L3-01、L5-02/L5-03 均有真实模型 Run + 独立浏览器验收（含手机视口、Console、截图哈希、API 幂等）；确定性 Playwright 工程图路径保留；单 Agent L1 路径由独立脚本补足，不再只依赖模型自评 |
| §3.4 Defect Record 与自动修复闭环 | **已完成**：`defect_records` / `defect_repair_attempts` 表与 API，32 条缺陷（含严重级别/分类/复现步骤/证据/根因/修复计划/每轮验证）已导入，2 条低危 open；真实“发现→定位→跨文件修复→定向回归→全量验收”闭环由 L1-01/L1-02/L2-02/L3-01/L5-02 证据支撑。Run 收尾 `failed` 且验收 `failed` 时自动登记阻塞性失败为 DefectRecord（`acceptance/defect_autogen.py`，幂等、证据引用 Run/Session/检查/产物），`partial`（中断/预算暂停）不误记为产品缺陷；历史失败 Run 早于该接线，其缺陷仍由证据导入 |
| §3.5 复杂任务规划/恢复 | **部分完成**：WorkPlan、修复预算、Checkpoint 恢复、429 可恢复暂停已有；L5-03 中断/恢复/无重复副作用通过；供应商 5xx/网关 400 仍未统一映射为可恢复暂停 |
| §4 分级任务集 | **第一轮要求已完成**：L1-01～L1-03、L2-01～L2-03、L3-01 真实完成并通过独立验收；L5-02（预置缺陷修复）、L5-03（中断恢复）通过；L4、L5-01 未执行（L4 允许分批，L5-01 需预置已有仓库）。首轮基线 0/9（导入真实失败证据）→ 最终 9/9（契约 gate + 独立验收） |
| §3.6 运行过程与验收 UI | **已完成本轮范围**：运行事件、计划步骤、浏览器面板、预览、交付验收卡片保留；交付验收卡片新增验收契约摘要（任务编号 / 门禁状态 / 通过·失败·阻塞·跳过·待执行计数 / 强制项 X/Y / 源码 digest 前 12 位）与未关闭缺陷列表（严重程度 / 状态 / 标题），数据来自 `/api/v2/acceptance/*`；`npm run build`（vue-tsc + vite）通过；真实浏览器打开会话 421（L1-02）截图确认卡片显示「验收契约 L1-02 通过 源码 21c97b70623c / 通过 7 · 失败 0 · 阻塞 0 · 跳过 0 · 待执行 0 · 强制项 5/5」，无 Console/API 错误：[ui-acceptance-card.png](evidence/ui-acceptance-card.png)。失败详情中的检查项与产物仍由原卡片展示 |
| §3.7 Evaluation 集成 | **已完成本轮范围**：数据集 `Coding-Agent-E2E-v2（L1-L5）` 已种子化（9 项，含 complexity/task_type/capability/metadata）；首轮基线 Run 30（0/9）与最终证据 Run 31（9/9，含 run_status）已导入 Evaluation，保留 Run ID、source_digest、证据文件、gate 明细；支持按数据集/Agent 筛选与单条 Trial 查看。完整任务回放仍依赖原 Run 事件轨迹 |
| §3.8 浏览器性能专项 | **P0 实测达标（回环参考环境）**：DPR 1/1.5/2 真实输出 1280×800 / 1920×1200 / 2560×1600，点击 p95 25.3/42.4/56.5ms，滚动 30.3/31.5/30.6 FPS，帧龄 p95 26.4/30.2/52.6ms；30 分钟稳定性、RTT/带宽/慢客户端、Chromium 解码代理、文本/按键/拖拽/坐标/resize/重连均已测；公网真实 RTT、真实 IME 组合窗口、HTML5 drag-and-drop、多会话并发压力、改造前点击/FPS 基线与 Vue 组件级绘制耗时未测 |

---

## 7. 复现命令

```bash
# 浏览器性能基线（browser-service 镜像内）
docker cp backend/scripts/browser_perf_probe.py ai_plat_browser_service:/tmp/
docker exec -w /opt/browser ai_plat_browser_service \
  python /tmp/browser_perf_probe.py --out /tmp/browser-perf.json \
  --rounds 3 --clicks 110 --scroll-seconds 60

# 通过平台真实入口执行编码任务并收集证据（backend 容器内）
docker cp backend/scripts/coding_e2e_task.py ai_plat_backend:/tmp/
docker exec -e PYTHONPATH=/app -e PYTHONUNBUFFERED=1 -w /app ai_plat_backend \
  python /tmp/coding_e2e_task.py --message-file /tmp/task.txt \
  --project-name L1-01 --browser --task-mode chat --no-history --out /tmp/e2e.json

# 复用一个项目但新开会话继续（避免长会话上下文干扰）
docker exec -e PYTHONPATH=/app -e PYTHONUNBUFFERED=1 -w /app ai_plat_backend \
  python /tmp/coding_e2e_task.py --message-file /tmp/task.txt --project-id 33 \
  --browser --task-mode chat --no-history --out /tmp/e2e-2.json

# Agent 项目预览 + Run 绑定会话持久性冒烟（backend 容器内，需项目服务已启动）
docker cp backend/scripts/browser_preview_smoke.py ai_plat_backend:/tmp/
docker exec -e PYTHONPATH=/app -e PYTHONUNBUFFERED=1 -w /app ai_plat_backend \
  python /tmp/browser_preview_smoke.py --project-id 32 --service web --out /tmp/preview-smoke.json

# 相关回归
cd backend && python -m pytest tests/test_browser_tools.py tests/test_browser_session.py \
  tests/test_browser_api.py tests/test_decision_architecture.py -q
cd backend && python -m pytest -q   # 全量回归（结果见交付说明）

# 独立浏览器验收（backend 容器内，需项目服务 healthy）
docker cp backend/scripts/l1_01_acceptance.py ai_plat_backend:/tmp/
docker exec -e PYTHONPATH=/app -w /app ai_plat_backend \
  python /tmp/l1_01_acceptance.py --project-id 32 --out /tmp/l1-01-acceptance.json
docker cp backend/scripts/l1_02_acceptance.py ai_plat_backend:/tmp/
docker exec -e PYTHONPATH=/app -w /app ai_plat_backend \
  python /tmp/l1_02_acceptance.py --project-id 33 --out /tmp/l1-02-acceptance.json

# 契约 / 缺陷 / Evaluation 证据导入
docker cp docs/evidence ai_plat_backend:/tmp/e2e-evidence
docker cp backend/scripts/e2e_acceptance_seed.py ai_plat_backend:/tmp/
docker exec -e PYTHONPATH=/app -w /app ai_plat_backend \
  python /tmp/e2e_acceptance_seed.py --evidence-dir /tmp/e2e-evidence \
  --digests-file /tmp/e2e-digests.json --run-map-file /tmp/e2e-run-map.json
docker cp docs/Defect-Records.json ai_plat_backend:/tmp/
docker exec -e PYTHONPATH=/app -w /app ai_plat_backend \
  python /tmp/seed_defects.py --defects-file /tmp/Defect-Records.json \
  --platform-digest <worktree-digest>
docker exec -e PYTHONPATH=/app -w /app ai_plat_backend \
  python /tmp/seed_coding_eval.py --agent-id 6
docker exec -e PYTHONPATH=/app -w /app ai_plat_backend \
  python /tmp/seed_coding_eval_first_round.py

# 网络 RTT / 带宽 / 慢客户端性能（独立客户端容器）
docker run -d --name perf-ws-client --cap-add=NET_ADMIN \
  --network ai-generalplat_browser_api -v "$PWD/backend/scripts:/scripts:ro" \
  alpine:3.20 sh -c "apk add --no-cache python3 py3-pip iproute2 && \
  pip3 install --break-system-packages websockets httpx && sleep infinity"
docker exec perf-ws-client python3 /scripts/tcp_proxy_perf.py \
  --listen 127.0.0.1:9301 --target ai_plat_browser_service:9300 --delay-ms 25 &
docker exec perf-ws-client python3 /scripts/browser_perf_ws_client.py \
  --http-base http://127.0.0.1:9301 --ws-base ws://127.0.0.1:9301 \
  --token <BROWSER_SERVICE_TOKEN> --url http://<preview-token>.preview.internal:8081/ \
  --clicks 100 --rounds 3 --out /tmp/ws-rtt50.json
```

---

## 8. 结论

本轮完成了任务书 P0 的真实缺陷修复与验证：

1. 内置浏览器真实 DPR 1/1.5/2 档均验证输出像素（1280×800 / 1920×1200 / 2560×1600），点击 p95 分别 25.3 / 42.4 / 56.5 ms，滚动 30.3 / 31.5 / 30.6 FPS，帧龄 p95 26.4 / 30.2 / 52.6 ms，零丢帧；30 分钟稳定性与网络 RTT/带宽/多客户端数据见 §3；
2. Agent 可通过 `browser_open` 打开自己项目 Workspace 的预览服务，真实完成 Snapshot 与点击交互，且跨项目 Grant 被拒绝；Run 绑定会话在结束后不会被空闲回收；
3. L1-01 首轮 `completed` 被独立验收否定（编辑未实现、完成状态切换重复绑定），修复后 Run `e542b6b1...` 通过 6/6 契约项，编辑 prompt、筛选、删除、刷新均有真实浏览器证据；
4. L1-02 通过内置浏览器发现移动端横向溢出并修复；后续独立验收又发现空状态 `undefined`，修复后独立验收通过（Run 自身 failed，应用验收 passed，执行状态与验收状态分离）；
5. 真实执行暴露并修复了平台缺陷：文档误路由、服务查询、工具账本分类、外部副作用误判、preview 生命周期/导航策略、浏览器预算、续做丢失验收要求、HTTP 200 冒充业务验收、文件系统分叉、点击风险误判、原生 dialog/prompt、隐藏 file input、上传临时文件、可点击文本 Snapshot、元素坐标缺失、planner 从零开发误规划 research 等；缺陷记录见 `docs/Defect-Records.json` 与平台缺陷表（32 条，2 条低危 open）；
6. Requirement/Test Contract 与 Defect Record 已落平台表/API；9 个任务 53 项验收项全部 passed；Evaluation 已导入首轮 0/9 与最终 9/9 两组真实证据。

仍存在的差距如实保留：L4 与 L5-01 未执行；运行时自动缺陷登记只覆盖“完成门禁判 failed 的阻塞性验收项”，执行异常/中断仍保留在 Run 事件与 `partial` 验收中，不自动定性为产品缺陷；浏览器公网真实 RTT、Vue 组件级解码/绘制耗时未测（Chromium `createImageBitmap` 解码代理已测 p95 17.7ms）；供应商 5xx 尚未统一映射为可恢复暂停；部分成功依赖模型单轮行为，长上下文下仍可能退化（已记录失败轮次）。全量 pytest 在隔离 MySQL 测试库为 **1082 passed / 18 failed / 347 errors / 13 skipped**，错误栈集中在 pytest-asyncio 事件循环与共享夹具（同一用例单独复跑通过，如 goal API 2 项）；变更相关模块定向回归 **271 passed**；收尾阶段 `test_defect_autogen + test_acceptance_contract + test_evaluation_api_v2 + test_browser_tools` 再次执行 **44 passed**；确定性工程验收回归 `test_project_verifier` **46 passed**。E2E/验收证据不受该环境问题影响。未宣称全量套件通过。

**源码版本口径：** 最终平台源码摘要为 `worktree-1c173bf17357ac7b6b29e9ad2822a8a5fbabc69e0a42fcaef4fd8ab5708cf443`（591 个文件；算法与范围见 `docs/Defect-Records.json` 的 `final_platform_digest_algorithm`：对 `backend/app`、`backend/alembic`、`frontend/src`、`sandbox`、`docker` 的排序相对路径 + NUL + 文件字节 + NUL 做 SHA-256，排除 `__pycache__/node_modules/dist`）。缺陷记录中的 `fixed_source_digest` 保留修复回归时的历史基线 `worktree-c4f55d...`，不回溯改写。被测项目源码摘要分别记录在 9 个验收契约与 Evaluation Trial 中；本轮改动尚未提交，提交后需补填 git commit。
