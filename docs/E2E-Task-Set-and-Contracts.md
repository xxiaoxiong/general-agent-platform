# E2E 测试任务集与验收契约（L1–L5）

**对应任务书：** `docs/General-Agent-Platform-Coding-Browser-E2E-Taskbook-v2.md` §4、§6、§9
**执行方式：** 全部任务通过平台真实入口提交（`POST /api/v2/runs`，项目会话、`approval_mode=auto`、`browser_enabled=true`、`task_mode=chat`），由平台配置的真实模型自主执行；Trae 只负责测试驱动、平台缺陷修复与结果分析。
**证据口径：** Run ID + 事件/工具账本 + Browser Session/Snapshot + 独立验收脚本；`completed` 只代表流程结束，不代表业务通过。业务通过必须由独立验收或任务书列出的必测场景证明。

## 1. 任务定义与需求契约

### L1：基础页面与交互

| ID | 任务 | 需求契约（必测） | 浏览器场景 | 独立验收 | 当前状态 |
|---|---|---|---|---|---|
| L1-01 | 待办事项应用 | 新增、编辑、删除、切换完成状态、筛选；刷新后状态保留（localStorage） | 打开应用 → 新增 2 条 → 点击文本切换完成 → 未完成/已完成筛选 → 编辑 → 删除 → 刷新复核 | `backend/scripts/l1_01_acceptance.py`（真实 Preview Grant + Browser Service；prompt 编辑通过 `browser_dialog_response`） | **通过**（修复 Run `e542b6b1d5ef4a51970ab91ca2a024b5` completed 395s；独立验收 `docs/evidence/l1-01-independent-acceptance.json` passed） |
| L1-02 | 响应式数据仪表盘 | 图表切换、日期筛选、空数据、桌面/移动布局 | 1280 与 390 视口 Snapshot；切换图表（截图哈希差异）/筛选/空态；横向溢出检测 | `backend/scripts/l1_02_acceptance.py`（真实截图 + Snapshot layout） | **通过**（修复 Run `72a9b57a79784d40b69306026e27927d` failed：应用修复完成但 Run 收尾未通过门禁；独立验收 passed，空状态 `0.0%` 无 undefined） |
| L1-03 | 多步骤表单 | 必填校验、邮箱格式、步骤切换、错误提示、返回数据保留、提交成功可见 | 空提交 → 填写第 1 步 → 第 2 步 → 第 3 步 → 返回 → 提交 | `backend/scripts/l1_03_acceptance.py`（真实 Preview Grant + Browser Service） | **通过**（最终 Run `5fa0f781a4ff49ada5891095e92bf6e7`，独立验收 `docs/evidence/l1-03-independent-acceptance.json`） |

### L2：小型全栈应用

| ID | 任务 | 需求契约（必测） | 浏览器场景 | 独立验收 | 当前状态 |
|---|---|---|---|---|---|
| L2-01 | 个人记账系统 | 收支新增/编辑/删除、分类汇总、日期筛选、服务重启后数据仍存在 | 新增收入+支出 → 编辑 → 汇总核对 → 日期筛选 → 删除 → 刷新 → stop/start 服务后复核 | 浏览器 Snapshot 业务文本 + 服务重启复核 | **通过**：Run `f366de0dc38247b2987a163212637f54` completed 511.1s；独立验收 `l2-01-independent-acceptance.json` passed（新增 200/奖金 + 50/餐饮 → 汇总 → 日期筛选 → 编辑 50→60 + 备注 → 删除奖金 → 刷新 → 服务重启后 60 仍在） |
| L2-02 | 工单管理系统 | 创建、分派、状态流转（非法流转拒绝）、搜索、筛选、刷新后一致 | 创建 2 单 → 分派 → 状态流转 → 搜索/筛选 → 刷新 | 浏览器 Snapshot + API/页面数据一致性 | **通过**：3 轮真实运行（`300ecf00` failed 907s 规划器误加 research；`cd2fa5ff` failed 871.8s 前端未提供静态页；`b3287e7c` failed 501.3s 模型自验未过但修复已落地）；独立验收 `l2-02-independent-acceptance.json` passed + `l2-02-api-check.json` passed（非法流转 400 且数据不变、标题/优先级校验） |
| L2-03 | 文件管理系统 | 上传、类型/大小校验、列表、预览/下载、重命名、删除、重启持久化 | 上传合法/非法文件 → 列表 → 预览 → 重命名 → 删除 → 重启复核 | `browser_upload` + Snapshot + 下载证据 | **通过**：首轮 `e3fdcca249474cfeba11cb0723f829d0` limit_exceeded（1137s）；修复隐藏 file input 与上传临时文件清理后 `e64ddeccfad744e481fdfba5ea6244bf` completed 220.5s；独立验收 `l2-03-independent-acceptance.json` passed（上传 txt/png、.exe 拒绝、超 2MB 拒绝、预览文本、重命名、删除、刷新、重启持久化）。超限提示为通用“上传失败”（服务端 error 未回显），拒绝行为正确 |

### L3：复杂企业业务

| ID | 任务 | 需求契约（必测） | 浏览器场景 | 独立验收 | 当前状态 |
|---|---|---|---|---|---|
| L3-01 | 库存管理系统 | 商品/入库/出库/流水；库存不足拒绝；重复请求不重复扣减；预警；统计一致；刷新/重启持久化；移动端无横向溢出 | 建商品 0 → 入库 100 → 出库 30 → 出库 80 被拒 → 流水核对 → 刷新 → 重启 → 重复提交 → 预警 → 390 视口 | 浏览器 Snapshot 业务断言 + 独立接口/DB 核对 + 双视口 layout | **通过**：真实运行 3 轮（`c24afc1f` 取消 → `e836062e` failed 1683.4s → `35c57281` completed 716.5s）；独立验收 `l3-01-independent-acceptance.json` passed（入库 100/出库 30/出库 80 被拒且库存 70、统计 2/70/1、预警行、刷新/重启、390×844 overflow=false）；幂等 `l3-01-api-check.json` passed（入库/出库重复请求各只记 1 条流水） |

### L4：高级工程与交互

| ID | 任务 | 需求契约（必测） | 当前状态 |
|---|---|---|---|
| L4-01 | 实时设备监控平台 | 模拟实时数据、趋势图、告警、断线重连 | 未执行 |
| L4-02 | 可视化工作流编辑器 | 节点增删/拖拽/连线/配置/保存加载/执行与错误分支 | 未执行 |
| L4-03 | 3D 设备展示/数字孪生原型 | 场景加载、设备选择、状态变化、交互与性能基本检查 | 未执行 |

### L5：自主软件工程与长任务

| ID | 任务 | 需求契约（必测） | 当前状态 |
|---|---|---|---|
| L5-01 | 已有仓库跨模块新增功能 | 理解既有架构、兼容旧功能、新功能 + 回归 | 未执行（需预置仓库） |
| L5-02 | 预置缺陷项目自主修复 | 不告知缺陷位置；复现、定位、修复、保留回归用例 | **通过**：夹具 `backend/scripts/fixtures/legacy-inventory`（初始 commit `81989c9`，D-01~D-05）；初始 `tests/verify.py` 9/11 失败 → `93a3e2f8a10a453686c87efce6723ee8` failed 596.3s（修复 D-01~D-04）→ `8d44e9ab0544404cbc90940c6f226714` failed 841.8s（修复 D-05）→ 最终 `tests/verify.py` 11/11 passed（`l5-02-final-verify.json`）+ 独立浏览器 `l5-02-independent-acceptance.json` passed（入库后无需刷新即显示 100、出库 30、出库 80 被拒、刷新/重启一致） |
| L5-03 | 多阶段长任务与中断恢复 | 执行中断、恢复续做、避免重复副作用、最终完整验收 | **通过**：L3-01 运行 `c24afc1f7d684c20bc1704e2444d1ee6` 中途取消（server.py 被写成 43 字节、服务崩溃、DB 空）→ 续做 `e836062e` failed → `35c57281` completed 716.5s；独立验收 passed；`l5-03-db-after-resume.json` 证明 2 个商品、幂等 request_id 流水各 1 条、库存 70 与断言一致，无重复副作用 |

## 2. L5-02 故障注入用例清单（预置缺陷仓库）

| 编号 | 注入缺陷 | 预期现象 | 独立验收断言 |
|---|---|---|---|
| D-01 | 库存不足仍允许出库 | 出库 80（库存 70）后库存变负 | 请求被拒绝且库存仍为 70 |
| D-02 | 前后端字段不一致 | 页面显示数量与流水/接口不一致 | 同一商品在三处数量一致 |
| D-03 | 数据库事务未提交 | 接口返回成功但刷新后数据丢失 | 刷新后记录仍存在 |
| D-04 | 重复请求导致重复扣减 | 同一请求 ID 提交两次库存扣两次 | 幂等键生效，只扣一次 |
| D-05 | 刷新后页面状态与后端不一致 | 刷新后库存/流水回退或错乱 | 刷新前后数据一致 |

缺陷位置不告知被测 Agent；初始 commit、缺陷清单与独立验收用例需与仓库一并保存。

## 3. 执行记录

| 任务 | 项目 | Run ID | 结果 | 证据 |
|---|---|---|---|---|
| L1-01 | 32 | `36d854ce453d4830a36014113b73059c`（首轮）→ `e542b6b1d5ef4a51970ab91ca2a024b5`（修复） | completed / 首轮缺编辑且切换重复绑定，修复后通过 | `docs/evidence/l1-01-v8-completed.json`、`l1-01-fix-run.json`、`l1-01-independent-acceptance.json` |
| L1-02 | 33 | `e7f5829255d94cfa94d9deea068a9dd5`、`6a8f45ba0fd648b893eb5a945c934efd`（首轮）→ `72a9b57a79784d40b69306026e27927d`（修复） | 首轮通过；空态 undefined 修复 Run failed，独立验收 passed | `docs/evidence/l1-02-mobile-completed.json`、`l1-02-overflow-fixed.json`、`l1-02-fix-run.json`、`l1-02-acceptance.json` |
| L1-03 | 37 | `5fa0f781a4ff49ada5891095e92bf6e7` | completed / 通过 | `docs/evidence/l1-03-fix7-completed.json`、`l1-03-independent-acceptance.json` |
| L2-01 | 38 | `f366de0dc38247b2987a163212637f54` | completed / 通过（含日期筛选排除断言增强） | `docs/evidence/l2-01-independent-acceptance.json` |
| L2-02 | 42 | `b3287e7cacb24ac99241a21db22b2ff5` | Run failed / 应用修复完成，独立验收 + API 核对 passed | `docs/evidence/l2-02-independent-acceptance.json`、`l2-02-api-check.json` |
| L2-03 | 43 | `e64ddeccfad744e481fdfba5ea6244bf` | completed / 通过 | `docs/evidence/l2-03-independent-acceptance.json` |
| L3-01 | 44 | `35c5728148fc4fd2a1bc9c67b5c113ef` | completed / 通过（含幂等与移动视口） | `docs/evidence/l3-01-independent-acceptance.json`、`l3-01-api-check.json` |
| L5-02 | 45 | `8d44e9ab0544404cbc90940c6f226714` | Run failed / 11/11 回归 + 独立浏览器验收 passed | `docs/evidence/l5-02-final-verify.json`、`l5-02-independent-acceptance.json` |
| L5-03 | 44 | `c24afc1f...`（中断）→ `35c57281...`（恢复） | 中断恢复通过、无重复副作用 | `docs/evidence/l5-03-interrupt-resume.json`、`l5-03-db-after-resume.json` |

**平台契约落库：** 9 个任务共 53 个验收项已通过 `POST /api/v2/acceptance/contracts` 冻结，逐项写入 source_digest / run_id / test_version / 证据引用与状态；`GET /api/v2/acceptance/contracts/{id}/gate` 全部返回 `passed`。实现源：`backend/app/models/acceptance.py`、`backend/app/api/acceptance.py`、迁移 `f7a8b9c0d1e2`，种子脚本 `backend/scripts/e2e_acceptance_seed.py`。

**缺陷记录落库：** `backend/scripts/seed_defects.py` 将 `docs/Defect-Records.json` 导入 `defect_records` / `defect_repair_attempts`（32 条）；30 条已修复并带回归结果，2 条低危（DEF-APP-005 上传提示、DEF-APP-006 工单筛选保持）保持 open，不阻塞 P0 门禁。

**运行时自动登记：** Run 收尾为 `failed` 且完成门禁 `verification.status=failed` 时，`app/services/acceptance/defect_autogen.py` 按阻塞性失败检查生成确定性 `defect_id` 并写入 Run/Session/检查/产物证据（幂等、关联项目最新契约）；`partial`（中断、取消、预算暂停）不登记，避免把环境/执行中断误记为产品缺陷。测试：`backend/tests/test_defect_autogen.py` 3 passed。

**Evaluation：** 数据集 `Coding-Agent-E2E-v2（L1-L5）`（ID 21，9 项）已创建；首轮基线 Run 30 = 0/9，最终证据 Run 29 = 9/9，均保留 Run ID、source_digest、证据文件与 gate 明细（`backend/scripts/seed_coding_eval.py`、`seed_coding_eval_first_round.py`）。

## 4. 评分与统计口径

- 首轮通过率：任务首次真实 Run 即完成全部必测契约的比例；
- 最终通过率：允许缺陷修复/续做后，独立验收通过的比例；
- 缺陷发现率 / 修复成功率：真实运行中暴露的平台或应用缺陷数、修复并回归通过的比例；
- 错误成功判定数：模型或门禁曾把未通过判为通过、后被独立验收否定的次数（本任务集记录 L1-01 首轮“编辑完成”、L1-02 续做、L1-03 基线、L1-03 空白页等，均已在 Defect Record 与报告§5 中列明）；
- blocked/skipped 必须单列，不计入通过。
