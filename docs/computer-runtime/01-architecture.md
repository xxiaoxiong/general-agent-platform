# Persistent Computer Runtime 架构设计

> 目标：把「Agent 调用一组分散工具」升级为「Agent 使用一台具有统一身份、状态和
> 生命周期的持久化电脑」。本文描述 Control Plane、Computer Data Plane、Gateway、
> 持久化与安全边界，以及第一阶段实际落地的代码位置。

## 1. 总体结构

```
General Agent Platform
┌──────────────────────────────────────────────────────────────┐
│                       Control Plane                          │
│ Agent / LangGraph / DeepAgents                                │
│       │                                                      │
│ ComputerRuntimeFacade (services/computer_runtime/facade.py)   │
│       │                                                      │
│ Workspace / Sandbox Registry / RuntimeTemplate                │
│ Lifecycle / Scheduler / Reconciler                            │
│ Permission / Control Lease / Audit / ComputerAccessGateway    │
└──────────────────────────────┬───────────────────────────────┘
                               │ Runner Gateway（唯一 Docker 入口）
┌──────────────────────────────▼───────────────────────────────┐
│                Project Computer Sandbox                      │
│  AIO Daemon（Browser / Desktop / Computer Use）               │
│  workspace-agent（Command / Files / Service，第一阶段保留）    │
│  Chromium + CDP + noVNC / Xvnc                                │
│  /workspace Volume + Browser Profile Volume                  │
└──────────────────────────────┬───────────────────────────────┘
                               │
                 Computer Access Gateway
                      /                    \
                 Agent Tools              User UI
             DOM / CDP / Computer      Browser UI / noVNC
```

边界原则：

- **Control Plane 不接触 Docker Socket**，只写数据库与入队 Job；唯一 Docker 操作
  仍由 `sandbox_runner` 执行（既有安全约束不变）。
- **Data Plane 不持有平台身份**：容器内 API Key、Agent Token 都由服务端派生并通过
  Runner 注入；前端永远拿不到 aiod / CDP / VNC 的内部地址与密钥。
- **旧链路保留**：`browser_service`、Preview Proxy、Project Verifier 继续可用，
  Computer 新链路按模板与灰度开关逐步接管。

## 2. 身份与生命周期

### 2.1 逻辑 Computer 身份

第一阶段继续以 **Workspace = Project 1:1** 作为 Computer 的逻辑身份，不新增
ProjectComputer 实体：

- `workspaces` 保存 Volume、资源档位、当前 Sandbox、写租约；
- `sandbox_instances` 是 Generation：容器可重建，`(workspace_id, generation)` 唯一；
- `SandboxRuntimeTemplate` 决定镜像、浏览器/桌面能力与安全档位；
- `BrowserSession` / `ComputerAccessTicket` / `ComputerRunBinding` 都必须携带
  `sandbox_id + sandbox_generation`。

### 2.2 Generation 语义

1. Provision 时 `generation = max(generation) + 1`；
2. 新 Generation 创建后立即：
   - 把旧 `SandboxCommandOperation` 标记 `interrupted`；
   - 把旧 `BrowserSession` 标记 `interrupted` / `connection_status=generation_changed`；
   - 撤销旧 Generation 的 `ComputerAccessTicket`；
   - 发布 `computer.generation_changed` 审计事件。
3. 旧 BrowserSession 的 WebSocket 在鉴权阶段直接以 `4409` 拒绝；控制权缓存同步失效。
4. Run 恢复时 `session_manager.check_run_generation()` 比对原绑定，不一致抛
   `ComputerGenerationStale`，由 Agent 重新检查环境，禁止静默续跑旧命令。

### 2.3 持久化边界

| 数据 | 生命周期 | 实现 |
|---|---|---|
| `/workspace` 项目文件 | 跨容器重建保留 | 命名 Volume `gap-ws-*` |
| Browser Profile | 按项目隔离、随 Sandbox 重建保留 | 命名 Volume `gap-bp-*`，挂载到模板声明的 `browser_profile_mount`（AIO 默认 `/home/gem/.config`） |
| 下载文件 | 落入 Workspace | Chromium `Browser.setDownloadBehavior` → `/workspace/browser-downloads` |
| Browser Session / 控制租约 | 数据库权威，进程重启不丢 | `browser_sessions` / `computer_control_leases` |
| 访问票据 | 短时、只存 Hash，Generation 变化即撤销 | `computer_access_tickets` |
| PTY / CDP / Watcher 会话 | 运行时状态，允许重建 | 不持久化；恢复时重新创建并告知 Agent |
| Run / Checkpoint | 既有 Agent Runtime | 不改变 |

“容器重启后文件还在”不等于“浏览器会话自动恢复”：浏览器进程、Tab、CDP Session
与页面状态分别定义恢复策略；第一阶段只承诺文件、服务配置与 Profile 目录持久化。

### 2.4 空闲停止与唤醒

- 现有 `idle_reclaim` 在 `idle_timeout_seconds` 后把 Sandbox 置为 `stopped` 并
  释放计算资源，Volume（Workspace / Browser Profile）保留；
- Computer API 新增 `POST /workspaces/{id}/wake`：停止状态复用同一 Volume /
  Generation 启动；启动中的重复请求返回 `woken=false`；
- 同 Generation 的活动 BrowserSession 在唤醒时标记 `runtime_lost`，Browser
  WebSocket 以 `4409` 拒绝；旧 PTY / CDP / Tab 不恢复；
- 唤醒后由 Reconciler 或显式 `/probe` 重新探测能力，服务按
  `auto_start_on_sandbox_start` 恢复。

## 3. 运行时模板

`SandboxRuntimeTemplate` 已落地三档：

| 模板 | 能力 | RootFS | `/dev/shm` | 说明 |
|---|---|---|---|---|
| `workspace-basic` | shell / files | 只读 | 64MB | 保持现有轻量 Sandbox，不承担桌面成本 |
| `computer-browser` | shell / files / browser / browser_ui / cdp | 按模板 | 1GB | 项目内 Chromium，不启动完整桌面 |
| `computer-full` | 上述 + desktop / vnc / computer_use | 按模板 | 2GB | 在 Browser 上增加 Xvnc / XFCE / noVNC |

约束：

- 模板版本化，`(name, version)` 唯一；
- `COMPUTER_REQUIRE_IMAGE_DIGEST=true` 时启用 Computer 必须固定
  `COMPUTER_IMAGE_DIGEST`（或镜像内嵌 `@sha256:`），启动期校验；
- 模板由服务端选择（`SANDBOX_RUNTIME_TEMPLATE`），Agent / 用户不能传入镜像；
- `security_profile` 只由服务端生成 HostConfig：`CapDrop=ALL`、
  `no-new-privileges`、非 privileged；**默认不使用 `seccomp=unconfined`**。
- 生产必须使用 `sandbox/computer` 定制镜像：官方 1.11.0 镜像在非 root /
  CapDrop / NNP 下无法启动（PoC 实测）。定制镜像运行期为 `gem(1000)`，
  依赖镜像内预置的可写目录与 `/run` tmpfs `mode=1777`（由 Runner 按模板生成）。
- 若宿主内核禁用非特权 user namespace，Chromium 命名空间沙箱不可用；只能通过
  `COMPUTER_BROWSER_NO_SANDBOX=true` 显式降级，并在验收记录中登记。

## 4. 能力探测（Capability Discovery）

`services/computer_runtime/capabilities.py`：

- `declared`：模板声明；
- `available`：Daemon 实际暴露（HTTP 探测）；
- `healthy`：通过健康检查的能力。

每个能力状态包含 `status / version / probed_at / error`。规则：

- Shell / Files 由 workspace-agent `/health` 判定；
- Browser / CDP / Browser UI 由 AIO `/v1/browser/info` 判定；
- Desktop / VNC 由 noVNC 页面探测；
- Computer Use 依赖桌面健康状态推导；
- 可选组件不可用 → `degraded`，Basic Shell / Files 不整体失效；
- 结果写入 `sandbox_instances.capabilities_json` 与 `runtime_health_status`，
  Reconciler 每 `COMPUTER_CAPABILITY_PROBE_INTERVAL` 秒对账并发布
  `computer.health_changed`。

## 5. Computer Runtime Facade 与 Adapter

`ComputerRuntimeFacade` 是 Agent 工具与 API 的唯一入口：

| 方法 | 说明 |
|---|---|
| `snapshot` | 状态 / 模板 / Generation / 能力 / 控制权 |
| `probe` | 重新探测并持久化能力快照 |
| `run_command` / `read_file` / `write_file` / `list_dir` | 第一阶段路由到 workspace-agent；文件路径强制限制在 `/workspace` |
| `browser_status` / `browser_screenshot` | 项目内 Chromium 状态；CDP 地址只返回内部标识 |
| `desktop_status` | noVNC 状态与 Gateway 路径 |
| `desktop_screenshot` | 截取 `:99` 整屏，返回 PNG base64（只读） |
| `desktop_action` | 白名单键鼠操作（click / double_click / move / type / key / scroll）；用户接管时拒绝 |
| `issue_ticket` | 短时访问票据（browser / desktop / terminal） |
| `takeover` / `release` | Computer 级控制权 |
| `bind_run` / `check_generation` | Run 与 Generation 绑定 / 恢复校验 |

迁移原则：AIO 只用于 Browser / Desktop / Capability Discovery；Shell / Files / PTY
仍走 workspace-agent，待路径安全、截断、超时、取消、长任务、日志与权限兼容测试
通过后再评估迁移。

## 6. Computer Access Gateway

`services/computer_gateway`：

- **票据**：`secrets.token_urlsafe(32)`，数据库只存 `sha256`；绑定
  user / workspace / sandbox / generation / purpose / expires_at；
- **Gateway HTTP**：`/api/v2/computer/workspaces/{id}/gateway/{purpose}/{path}`，
  票据可放 query 或同路径 HttpOnly Cookie（供 noVNC 子资源使用）；
- **Gateway WS**：同一路径前缀 + `/ws/` 兼容路径，上游只允许
  `ws://<container_ip>:COMPUTER_AIO_PORT`；
- **用途路径白名单**：`browser` 只允许 `cdp/`，`desktop` 只允许 `vnc/`，
  `terminal` 只允许 `terminal` / `static/` / `v1/shell/ws`；票据不能跨用途
  调用 AIO 其他 API（`policy.validate_path`，HTTP / WS 均强制）；前缀按路径段
  匹配（拒绝 `terminalXYZ`），并拒绝 `..`、反斜杠与二次编码的 `%2e/%2f/%5c`；
- **noVNC**：HTML 中 `/vnc/` 绝对路径重写到 Gateway 前缀，避免直连容器端口；
- **Terminal**：AIO `/terminal` 页面与 `v1/shell/ws` 使用相对路径，经同一
  Gateway 前缀访问；HTTP 命中后写入 `computer_gateway_ticket` Cookie，页面静态
  资源与 WebSocket 复用该 Cookie；API Key 仍由 Runner 注入；
- **CDP / aiod / VNC 管理端口**：不映射宿主端口、不暴露公网；只经 Runner Gateway
  与 Computer Gateway。

## 7. 控制权

`computer_control_leases` 是 Computer 级唯一控制权：

- `controller_type = none | agent | user`，`lease_token` 单调递增（Fencing）；
- 用户接管后 Agent 写操作被拒绝；
- 租约变更同步所有活动 `BrowserSession.control_owner` 与
  `browser_client.set_control()`，避免“数据库已交还、Browser Service 仍认为用户控制”；
- 租约过期/交还后按策略恢复 Agent 控制；
- 接管、交还、Agent 获取、拒绝/冲突、超时写 `sandbox_events`
  （`computer.control.takeover / release / agent / rejected / expired`）；
- Reconciler 每轮调用 `control_lease.expire_stale`：过期租约释放为 `none`、
  `lease_token+1`、同步 BrowserSession，并写 `computer.control.expired`。

## 8. Run 与恢复

- Run 首次使用 Computer 时写入 `computer_run_bindings`
  （`run_id / workspace_id / sandbox_id / sandbox_generation / runtime_template_version /
  image_digest / capability_snapshot`）；
- 恢复 Run：先查绑定；Generation 不一致 → `ComputerGenerationStale`，重新探测能力、
  检查文件/服务、重建 Browser / PTY；
- 环境变化通过事件与工具结果告知 Agent，由 Agent 根据 Checkpoint 决定继续/重试/重规划；
- 第一阶段不实现 VM 快照与跨节点热迁移。

## 9. 安全边界

1. Computer API 的命令执行与文件写入先获取 Workspace 写租约；其他 Run 持有
   写租约时返回明确冲突，避免 Agent 与用户并发写同一 Workspace。
2. AIO Daemon 只由 Runner Gateway 访问；API Key 只注入容器，不写数据库、不返回前端。
3. 访问票据绑定用户 / Workspace / Generation / 用途 / 过期时间，Generation 变化即撤销；
   用途同时限制可访问的 AIO 路径前缀，票据不能越权调用其他内部 API。
4. 文件操作强制限制在 `/workspace`；`/workspace/../` 与绝对路径逃逸直接拒绝。
5. 不同 Workspace 的 Volume、Browser Profile、Service、票据与租约相互隔离。
6. 容器保持非 root、`CapDrop=ALL`、`no-new-privileges`、CPU/Memory/PID 限制；
   只读 RootFS 优先，确需写入的目录逐项 tmpfs / Volume。AIO 1.11.0 实测无法在
   只读 RootFS 下启动（启动期写 `/opt/gem`、`/var/log/gem`、`/home/gem`），
   因此 Computer 模板使用可写 RootFS，但可写范围仍由独立 Volume 与 tmpfs 约束。
7. 不默认 `privileged`，不无条件 `seccomp=unconfined`；若官方镜像必须放宽，
   PoC 报告必须标注安全差距。
8. 公网访问继续受既有 Egress / SSRF 策略约束；项目服务经服务注册表与端口白名单。
9. 审计：Computer API 的命令/文件/截图/桌面动作/终端/票据写 `sandbox_events`
   （命令脱敏、桌面文本不落内容）；导航、网络拒绝、Generation 变化继续由既有
   Browser/Preview/Sandbox 审计链路记录；Computer API 的 ACL 拒绝目前为结构化
   HTTP 日志，尚未写入 `sandbox_events`。

## 10. 灰度与回滚

- `COMPUTER_RUNTIME_ENABLED`：Computer 数据面总开关；
- `SANDBOX_RUNTIME_TEMPLATE`：默认模板；旧 Sandbox 可继续使用 `workspace-basic`；
- 旧 Browser Service / Preview Proxy / Project Verifier 保留；
- 新模板先对内部测试项目开放，按项目/用户灰度；
- 回滚路径见 `05-rollback.md`。

## 11. 当前已知边界

- AIO 官方镜像不满足安全基线；定制镜像已在 `hardened` 档位通过真实 PoC
  （`02b-custom-image-hardened-poc.md`），但尚未 push Registry / 固定 Digest；
- 定制镜像的 Chromium 沙箱取决于宿主 user namespace；本次 Docker Desktop
  环境只能以 `--no-sandbox` 运行（容器级隔离不变）；
- 性能子集已实测（0/50/100ms 注入 RTT 的点击/终端延迟、1280/1920/2560 视口与
  DPR 核对、4/8 并发、2h 长稳，见 `09-performance-matrix.md` /
  `10-resolution-matrix.md`；CDP 帧流首帧/FPS/帧龄/慢客户端/2Mbps 限速见
  `13*/13b*`）；Browser UI 前端 canvas 的端到端首帧/FPS/帧龄仍未执行，
  现有数字只代表本机受控环境；
- Browser UI：`@agent-infra/browser-ui@0.2.2`（Lit Web Component）已完成独立
  兼容性 PoC（真实渲染 AIO Chromium 146），但 License 未声明、依赖含高危
  advisory，暂未进入生产依赖；当前保留平台自有画面链路，接入设计见
  `07-browser-ui-poc.md`；
- Shell / Files / PTY 尚未迁移到 aiod；
- Terminal 页面/WS 已用等价 Gateway 代理做真实页面验证，但完整 Backend + Runner
  联调与 xterm resize/多会话/断线重连测试尚未执行；
- AIO 1.11.0 OpenAPI 未暴露桌面输入 / Computer Use API；平台已实现工具级
  桌面截图 + 白名单 xdotool 键鼠操作（受控制租约约束，真实容器验证见
  `11-desktop-computer-use.md`），但视觉观察-规划-执行闭环的完整 Computer Use
  Worker、拖拽/剪贴板/多显示器尚未接入；
- Browser Profile 采用“项目 Volume + 平台 ACL”隔离，物理级 per-user Profile
  目录切换需后续版本评估；
- 桌面传输优先 noVNC，KasmVNC 仅在画质/带宽/延迟不足时再对比。
