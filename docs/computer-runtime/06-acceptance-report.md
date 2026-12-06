# Persistent Computer Runtime 验收报告

> 基线：`main` @ `a1fe7d3`；实施日期：2026-12-04。
> 本报告逐项对应任务书 §12.1 / §12.2 / §12.3，并给出证据类型。
> **未执行项不填“通过”**；PoC 真实测量以 `02-aio-poc-report.md` 为准。
>
> **Phase 0 PoC 状态：已执行（官方镜像 + 定制镜像两轮真实容器）**。
> 官方 1.11.0 镜像只有 root + 无 CapDrop + 无 no-new-privileges +
> `seccomp=unconfined` 才能启动，**不满足安全基线**；
> `sandbox/computer` 定制镜像已在 `hardened` 档位（非 root + CapDrop=ALL +
> no-new-privileges + 默认 seccomp）真实通过，见 `02b-custom-image-hardened-poc.md`；
> `1.0.1` 修复了 `1.0.0` 的 healthcheck CRLF 缺陷，实测容器
> `HEALTHCHECK=healthy 4.1s`，见 `02c-custom-image-1.0.1.md`。
> **生产默认仍为** `COMPUTER_RUNTIME_ENABLED=false` +
> `SANDBOX_RUNTIME_TEMPLATE=workspace-basic`：定制镜像尚未 push Registry / 固定
> Digest，且必须在目标宿主复验 user namespace 后才能启用。

## 1. 功能验收（§12.1）

| # | 验收项 | 状态 | 证据 |
|---|---|---|---|
| 1 | Shell、Files、Browser、Desktop 在同一 Sandbox 中工作 | 通过（PoC） | PoC：Shell/Files 同文件、项目内 Chromium、截图、noVNC、桌面进程均通过 |
| 2 | 浏览器下载直接写入 Workspace | 通过（定制镜像 PoC） | CDP 触发下载，实际落盘 `/workspace/browser-downloads/poc-download*.txt`；官方镜像轮次曾落 `/workspace/Downloads`，两处均在 Workspace 内，定制镜像已按约定目录生效 |
| 3 | 浏览器可访问授权项目服务 | 通过（PoC） | 项目内 Chromium 访问 `127.0.0.1:18080` 返回 `poc-ok`；公网 `example.com` 访问成功 |
| 4 | Agent Playwright/CDP 与用户 Browser UI 共享页面状态 | 部分（PoC 通过） | BrowserUI 0.2.2（Lit Web Component，上游 Apache-2.0）已通过独立 PoC 渲染真实 AIO Chromium 146 的 Example Domain 页面；后端已返回受控 `cdp_path`/viewport。因 npm 包未声明 License 且 `puppeteer-core` 链路存在 high advisory，尚未进入生产依赖，Vue 内嵌与端到端 Gateway 未执行；见 `07-browser-ui-poc.md` |
| 5 | Agent Computer Use 与用户 VNC 共享桌面状态 | 通过（工具级） | AIO 无桌面输入 API，平台已实现桌面截图（`import -window root`）与白名单键鼠操作（xdotool），并接入 Facade / API / Agent 工具；真实 hardened 容器验证：Agent 点击 + 输入 `DESKTOP_OK` 后经 CDP 读回同一 Chromium 页面，截图 1280×1024 PNG；用户接管期间 Agent 输入被租约拒绝。完整视觉规划闭环 Worker 未接入；见 `11-desktop-computer-use.md` |
| 6 | 用户接管期间 Agent 不争抢输入 | 通过 | `computer_control_leases` Fencing + BrowserSession 同步；接管/交还/获取/拒绝/超时写 `sandbox_events`，Reconciler 清理过期租约；`test_computer_control_lease_fencing_and_browser_sync`、`test_control_lease_audit_events_and_expiry` |
| 7 | Browser Profile 按项目和用户隔离 | 部分 | 每项目 `gap-bp-*` Volume + 项目 ACL；物理级 per-user Profile 目录未实现 |
| 8 | Generation 变化后旧会话失效 | 通过 | `session_manager.invalidate_stale_sessions`；`test_generation_change_invalidates_browser_sessions`；WS 以 `4409` 拒绝 |
| 9 | Daemon / Browser 崩溃可发现并恢复 | 通过（定制镜像 PoC） | Daemon 重启 1.95s 恢复；Browser 被杀后 1.6s 恢复（CDP 可用）；Desktop(Xvnc) 重启后 2.6s 恢复、noVNC 200；Workspace 保留；重启前 13 个 Shell Session、重启后 0 个保留 |
| 10 | Project Verifier 独立运行 | 通过 | 未修改 `AGENT_PROJECT_VERIFIER_DIR` 链路与独立浏览器 |
| 11 | 旧 Browser Service 可回滚 | 通过 | `browser_service` 未删除；`COMPUTER_RUNTIME_ENABLED=false` 即回到旧链路 |

## 2. 性能目标（§12.2）

| 指标 | 目标 | 状态 |
|---|---|---|
| Browser 首帧 P95 ≤ 1.5s | 同区域 | 未执行（缺前端首帧探针）；CDP `Page.startScreencast` 首帧单次 78ms，仅作数据面下界 |
| Browser UI ≥ 25 FPS | 正常负载 | 部分（CDP 数据面）：无限速 60.0 FPS / 2.62 Mbps；2 Mbps 限速 19.0 FPS / 0.83 Mbps；前端 canvas 端到端未接，见 `13-screencast-perf.md` / `13b-screencast-2mbps.md` |
| 实际像素与 DPR 一致 | 禁止伪高清 | 通过（CDP 子集）：1280×937 / 1920×993 / 2560×1353 三种视口下 DPR=1，截图实际像素与 inner×DPR 均一致；Browser UI 画面链路未测 |
| 输入响应 P95 ≤ 150ms @50ms RTT | — | 部分：修复 RTT 注入定时器精度后，CDP 点击→全屏截图变化 P95 250–281ms（含截图轮询），终端输入→输出 P95 79–94ms；不等价 Browser UI/noVNC 画面链路 |
| 100ms RTT 记录 | ≤250ms | 部分：终端 P95 187–203ms；CDP 点击→全屏截图变化 P95 438–469ms（含截图轮询） |
| 慢客户端丢帧 | 不无限积压 | 通过（CDP 子集）：300ms ack 延迟下收帧降到 3.25 FPS / 142 kbps、帧间隔 312ms，连接未失败、未出现无界积压；是否丢帧需结合 `everyNthFrame` 判定 |
| 长时间运行 ≥2h | 无泄漏 | 通过（2h 门槛）：7200s / 1438 轮 / **0 失败**；结束 728.9MiB / 199 PIDs；初始矩阵后内存 695.9→729.2MiB（+4.8%，约 +16.6MiB/小时），PIDs 195→199；无进程失控与失败。增长是否收敛需 ≥24h 复验，不据此宣称长期无泄漏；见 `09-performance-matrix.md` |
| 断线恢复 | 不静默连接错误 Generation | 代码已实现 Generation / runtime_lost 校验；PoC 未做断线重连 |
| 资源占用 | Basic/Browser/Full 分别统计 | 通过（实测，1.0.1 重跑）：Basic idle 0.01% / 13.9MiB / 2 PIDs，Browser idle 0.28% / 370.1MiB / 75 PIDs，Full idle 3.88% / 595.8MiB / 188 PIDs；标准负载后分别 97.36% / 145.5MiB（8s 压力）、0.24% / 389.6MiB、2.06% / 689.9MiB。Browser 档实测无 Xvnc 进程；见 `12-resource-profiles.md`。瞬时采样，不作为容量承诺 |

> 本报告不把“理论上支持”当作性能通过；性能结论以 PoC JSON 原始数据与报告为准。
> 两次真实运行：官方镜像轮次 Daemon 启动 3.42s、重启 1.92s、重建 3.38s；
> 定制镜像轮次启动 3.39s、Daemon 重启 1.95s、容器重建 1.92s、Browser 恢复 1.6s、
> Desktop 恢复 2.6s；Workspace 均保留。
> 同一镜像不同轮次 Shell P50 在 141–375ms 间波动，阈值必须在目标网络与硬件上重复采样。
> 性能子集（注入 RTT、DPR、4/8 并发、2h 长稳）见 `09-performance-matrix.md` 与
> `perf-results.json`；CDP 帧流 FPS/帧龄/慢客户端与 2Mbps 限速见 `13*/13b*`。
> 2026-12-04 修复了测量脚本在 Windows 上的定时器粒度问题（单次短 `asyncio.sleep`
> 会提前返回，导致 RTT 注入偏短与 2Mbps 限速失效）；本报告中的 RTT/限速数据
> 均为修复后的重跑值。浏览器前端 canvas 渲染未接入，仍不得用 CDP 数据替代。

## 3. 安全验收（§12.3）

| # | 验收项 | 状态 | 证据 |
|---|---|---|---|
| 1 | 非授权用户无法访问 Computer | 通过 | `/api/v2/computer/*` 全部走 `require_workspace_access`；无权限统一 404 |
| 2 | 访问票据过期后 WebSocket 被拒绝 | 通过 | `access_ticket.verify` + WS 4403；票据按用途限制 AIO 路径前缀（browser→`cdp/`、desktop→`vnc/`、terminal→`terminal`/`static/`/`v1/shell/ws`），前缀按路径段匹配并拒绝 `..`、反斜杠与二次编码 `%2e/%2f/%5c`；`test_access_ticket_binds_generation_and_expiry`、`test_gateway_path_is_scoped_by_ticket_purpose` |
| 3 | Workspace 文件 / Browser Profile / 服务隔离 | 通过 | 独立 Volume、独立网络、项目 ACL、票据绑定 Workspace |
| 4 | Browser 无法访问平台管理端口和其他租户服务 | 部分 | 控制面仍受既有 Egress / Preview Grant / `*.preview.internal` 约束；PoC 只验证公网可访问，未验证平台 Egress/SSRF 规则对 AIO Chromium 的强制 |
| 5 | CDP、aiod、VNC 不直接暴露公网 | 通过（控制面） | 生产无宿主端口映射；仅 Runner Gateway / Computer Gateway 内部转发。PoC 为采集临时绑定 `127.0.0.1:18080`，不对外 |
| 6 | 容器不使用无必要 privileged | 通过 | Executor `Privileged=False`；测试断言 |
| 7 | 默认 seccomp、非 root、最小 capabilities 经过验证 | 通过（定制镜像） | 官方镜像失败；`gap/computer-sandbox:1.0.0` 在 `hardened` 档位实测 `uid=1000(gem)`、`CapEff=0000000000000000`、`NoNewPrivs=1`、`Seccomp=2`（默认 profile），启动与全部功能检查通过；`1.0.1` 进一步修复 HEALTHCHECK（`healthy 4.1s`）。`hardened_readonly` 因 AIO 启动期写 `/opt/gem`、`/var/log/gem`、`/home/gem` 仍失败，模板使用可写 RootFS。宿主无 userns 时 Chromium 需 `--no-sandbox`（显式开关 + 登记降级） |
| 8 | Egress / SSRF 防护没有退化 | 通过 | 未修改 `browser_service/egress.py` 与 Preview Proxy URL 校验 |

## 4. 自动化测试与迁移验证

测试必须以显式 SQLite 隔离库运行；本机 `.env` 的 MySQL 配置会被 deepeval 等插件
在 pytest 启动时载入，因此需要显式覆盖 `DATABASE_URL` / `DATABASE_SYNC_URL` /
`DEBUG=false`（否则 `DEBUG=true` 会让 SQL echo 污染多进程协议输出）。
此外**测试必须串行执行**：本机 local Qdrant（`data/knowledge/qdrant_local`）不支持
两个 pytest 进程并发访问，否则会话记忆测试会出现 4 个
`Storage folder ... already accessed by another instance` 伪失败（已复现并确认
与本次改动无关）。pytest 打印汇总后可能仍有非 daemon 线程/进程残留并持有该锁，
下一轮前必须确认没有残留的 `python -m pytest` 进程：

```powershell
$env:DATABASE_URL="sqlite+aiosqlite:///C:/Users/Administrator/AppData/Local/Temp/gap_full2.db"
$env:DATABASE_SYNC_URL="sqlite:///C:/Users/Administrator/AppData/Local/Temp/gap_full2.db"
$env:DEBUG="false"
cd backend
python -m pytest tests/test_computer_runtime.py -q
python -m pytest -q
```

结果：

- `test_computer_runtime.py`：**19 passed**
- 目标回归（computer + sandbox security + browser API）：**33 passed**
- 全量回归：**1541 passed, 14 skipped, 0 failed**（195.94s；串行执行，
  使用全新 SQLite 文件；本机 pytest 打印汇总后可能因 `pytest-rerunfailures`
  / OTEL / aiosqlite 的非 daemon 线程停在解释器 `_shutdown`，因此用
  `pytest.main(...) + os._exit(code)` 的 runner 收集结果，测试结论不受影响）
  - 首次运行未显式关闭 DEBUG 时，`test_run_lease_fencing.py` 的 2 个多进程用例
    因 `.env` 的 `DEBUG=true` 导致 SQL echo 混入子进程 stdout 而失败；
    显式 `DEBUG=false` 后该文件 **11 passed**，确认与本次改动无关。
  - `test_agent_runtime_durable.py::test_alembic_migration_upgrade_downgrade`：通过。
- 前端：`npm run build` 通过（vue-tsc + Vite，15.08s；仅有既有 chunk 体积警告）。
- 性能：`backend/scripts/computer_perf.py` 实测 0/50/100ms 注入 RTT 的点击与
  终端延迟、1280/1920/2560 三档视口与 DPR 核对、4/8 并发点击与 2h 长稳；
  原始数据与报告见 `09-performance-matrix.md`、`10-resolution-matrix.md`。
- 资源：`backend/scripts/computer_resource_profiles.py` 分别启动 Basic /
  Browser / Full 三档真实容器，记录空闲与标准负载后的 CPU / 内存 / PIDs；
  见 `12-resource-profiles.md` 与 `12-resource-profiles.json`。
- 数据库迁移：临时 MySQL 库上执行 `upgrade head → downgrade 200e5a4725cf →
  upgrade head` 成功；`computer_*` 外键 `DELETE_RULE=CASCADE` 已校验；
  此前 `ai_plat` 亦已成功执行；迁移对 `init_db()` 已建表场景幂等。

## 4.1 新增的 Agent 能力

- `computer_status`（只读）已注册到 Sandbox 工具与风险登记表：Agent 可查询当前
  Computer 的 Generation、模板、健康与能力，用于环境重建后的自检。
- Run 首次使用 Computer 时写入 `computer_run_bindings`（Generation / 模板 / 镜像
  Digest / 能力快照），恢复时校验 Generation。
- Computer API 对命令执行、文件读/写/列表、浏览器/桌面截图、桌面动作、终端会话、
  票据签发写 `sandbox_events` 审计事件；命令先脱敏，桌面文本只记长度不记内容；
  新增测试 `test_computer_api_audit_event_is_persisted`。
- Computer API 的命令执行与文件写入先获取 Workspace 写租约（`computer-api:{user}`）；
  同步命令完成立即释放，异步命令保留至 TTL，避免 Agent Run 与用户并发写同一
  Workspace。新增测试 `test_computer_api_write_lease_blocks_other_writer`。
- `computer_desktop_screenshot`（只读）与 `computer_desktop_action`（写入，
  不可幂等）已注册到 Sandbox 工具与风险登记表：Agent 可截取 `:99` 整屏（保存
  为交付物，返回路径/大小/SHA256）并执行 click / double_click / move / type /
  key / scroll；用户接管租约有效时操作被拒绝。命令为白名单生成，模型不能注入
  任意 shell。真实容器验证见 `11-desktop-computer-use.md`。

## 4.2 前端 Terminal 与空闲唤醒（用户能力）

- 后端新增 `GET /api/v2/computer/workspaces/{id}/terminal`：只返回
  `session_id + terminal_path`，不暴露容器地址；票据用途为 `terminal`。
- 前端 `ComputerStatusPanel` 新增“打开终端”，经 Computer Gateway 打开 AIO
  `/terminal` 页面；页面静态资源与 WebSocket 使用相对路径 + 票据 Cookie。
- 真实页面验证通过：终端显示 shell 提示符，输入 `echo TERM_POC` 可见输出；
  直连与经代理的 WebSocket 均验证收发；无 API Key 的 WebSocket 返回 401。
- 空闲停止后新增 `POST /workspaces/{id}/wake`：复用 Volume 启动；同 Generation
  活动 BrowserSession 标记 `runtime_lost`，WS 以 `4409` 拒绝；有自动化测试
  `test_wake_restarts_stopped_computer_and_invalidates_runtime_sessions`。
- 详见 `08-terminal-ui.md`。未执行完整 Backend + Runner 的端到端联调。

## 5. 未完成 / 后续工作

1. Browser UI 前端 canvas 渲染的端到端 FPS / 帧龄 / 首帧 / 慢客户端积压，以及
   前端链路下的 2Mbps 限速尚未执行；CDP 数据面本地 2Mbps 已执行（`13b`），
   RTT 注入、4/8 并发与 2h 长稳已执行，但不得用 CDP 数据替代前端链路验收；
2. `@agent-infra/browser-ui` 兼容性 PoC 已通过（真实渲染 Example Domain）；
   npm 包元数据未声明 License（上游仓库为 Apache-2.0，仍需法务确认）、依赖含
   high advisory、Vue 内嵌与端到端 Gateway 未完成，暂不进入生产依赖；
   见 `07-browser-ui-poc.md`；
3. 完整 Computer Use Worker（视觉观察-规划-执行闭环）未接入；当前为工具级
   桌面截图 + 白名单键鼠操作，无拖拽/剪贴板/多显示器，见
   `11-desktop-computer-use.md`；
4. Browser Profile 的物理级 per-user 隔离未实现；
5. Shell / Files / PTY 尚未迁移到 aiod（按任务书要求，验证通过后再评估）；
6. 定制镜像 `sandbox/computer` 已构建并通过 hardened PoC，但尚未 push 到受信
   Registry、未固定 RepoDigest；必须在目标宿主复跑 hardened PoC 并验证
   user namespace 后才能启用。

## 6. 结论

**控制面已完成；官方镜像被安全基线否决；定制镜像 hardened 档位真实通过；
生产保持关闭，等待镜像发布与目标宿主复验。**

1. **控制面骨架已落地**：Runtime 模板（三档 + 版本 + Digest 固定）、Sandbox
   Generation 绑定、declared/available/healthy 三层能力探测、统一 Computer Facade
   （Workspace/Browser/Desktop Adapter）、访问票据（仅存 hash）、Computer 级控制
   租约（Fencing + BrowserSession 同步）、受控 HTTP/WS Gateway、Run/Generation
   绑定，均有自动化测试覆盖。
2. **官方镜像不满足安全基线**：1.11.0 只有 root + 无 CapDrop + 无
   no-new-privileges + `seccomp=unconfined` 才能启动，禁止用于生产。
3. **定制镜像已复验**：`sandbox/computer` 在 `hardened` 档位（非 root / CapDrop=ALL
   / no-new-privileges / 默认 seccomp）启动成功；Shell / Files / 项目内 Chromium /
   CDP / 截图 / 公网 / noVNC / 桌面 / 项目服务全部通过；下载落
   `/workspace/browser-downloads`；Browser 崩溃 1.6s、Desktop 2.6s、Daemon 重启
   1.95s 自动恢复；Workspace 在重启/重建后保留，运行时 Shell Session 不恢复（13 → 0）。
4. **安全边界与限制**：`hardened_readonly` 不可用（AIO 启动期必须写
   `/opt/gem`、`/var/log/gem`、`/home/gem`），Computer 模板使用可写 RootFS +
   独立 Volume/tmpfs；宿主禁用非特权 user namespace 时 Chromium 只能
   `--no-sandbox`（默认关闭，需显式 `COMPUTER_BROWSER_NO_SANDBOX=true` 并登记）。
5. **生产开关保持关闭**：`COMPUTER_RUNTIME_ENABLED=false`、
   `SANDBOX_RUNTIME_TEMPLATE=workspace-basic` 为默认值；旧 Browser Service /
   Preview / Project Verifier 未改动、可回滚。
6. **启用前置条件**（缺一不可）：定制镜像 push + 固定 Digest；目标宿主复跑
   hardened PoC；完成 user namespace 检查并确定浏览器沙箱策略；在此基础上
   再按灰度流程打开 Computer 模板。Browser UI 端到端性能（前端 canvas 首帧/
   FPS/帧龄）在接入前仍视为未通过；CDP 数据面、RTT、并发、资源与长稳见上表。
7. **用户入口**：noVNC 桌面与 Terminal 均已接入 Computer Gateway 票据访问；
   Terminal 已通过真实页面命令执行验证，桌面 Agent 操作已达到工具级通过，
   Browser UI 仍为“PoC 通过、未生产接入”。
