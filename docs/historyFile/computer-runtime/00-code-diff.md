# Persistent Computer Runtime 代码差异清单

> 基线：`main` @ `a1fe7d3497dab36ea5f2a14854444b25f223bdea`（实施前已重新核对，任务书中的
> 代码路径、接口与模型在当前分支均存在）。
>
> 标记：**新增** = 本次创建；**修改** = 在既有模块上扩展；**保留** = 明确不改，
> 继续作为回滚路径或第一阶段能力。

## 一、新增模块

### Backend

| 路径 | 作用 |
|---|---|
| `backend/app/models/computer.py` | `ComputerControlLease`（Computer 级唯一控制租约）、`ComputerAccessTicket`（短时访问票据，只存 Hash）、`ComputerRunBinding`（Run 与 Generation / 模板 / 能力快照绑定） |
| `backend/app/services/sandbox/templates.py` | `SandboxRuntimeTemplate` 播种与选择；`workspace-basic` / `computer-browser` / `computer-full` 三档模板；镜像 Digest 固定与白名单 Payload |
| `backend/app/services/computer_runtime/exceptions.py` | Computer API / Tool 统一错误口径（未启用、未就绪、能力缺失、Generation 过期） |
| `backend/app/services/computer_runtime/models.py` | `CapabilityState` / `ComputerSnapshot` / `CommandResult` DTO |
| `backend/app/services/computer_runtime/aio_client.py` | AIO Daemon 客户端（经 Runner Gateway，不直连容器端口；API Key 由 Gateway 注入）；含 `v1/shell/terminal-url` 终端会话创建 |
| `backend/app/services/computer_runtime/capabilities.py` | declared / available / healthy 三层能力探测与健康汇总；可选组件缺失只降级对应能力 |
| `backend/app/services/computer_runtime/workspace_adapter.py` | 命令 / 文件适配（第一阶段继续走 workspace-agent），所有路径限制在 `/workspace`；Terminal 会话只返回受控 `terminal_path + session_id` |
| `backend/app/services/computer_runtime/browser_adapter.py` | 项目内 Chromium / CDP 状态、截图、下载/上传目录约定；返回受控 `cdp_path`（仅路径）与 `viewport`，不暴露容器 IP/端口 |
| `backend/app/services/computer_runtime/desktop_adapter.py` | noVNC 桌面状态与 Gateway 路径；整屏截图（ImageMagick `import`，PNG base64）与白名单键鼠操作（xdotool，命令由 `build_action_command` 生成） |
| `backend/app/services/computer_runtime/session_manager.py` | BrowserSession 与 Sandbox Generation 绑定、旧会话失效、Run 绑定与 Generation 校验；新增 `runtime_lost` 失效（容器停止唤醒后运行时会话不可恢复） |
| `backend/app/services/computer_runtime/facade.py` | `ComputerRuntimeFacade` 统一入口（状态、探测、命令、文件、浏览器、桌面、终端会话、票据、控制权、Run 绑定、空闲唤醒） |
| `backend/app/services/computer_gateway/access_ticket.py` | 访问票据签发 / 校验 / 撤销 / Generation 失效 |
| `backend/app/services/computer_gateway/control_lease.py` | Computer 级控制租约（Fencing + BrowserSession 同步 + Browser Service 控制权同步）；接管/交还/获取/拒绝/超时审计事件与过期清理 |
| `backend/app/services/computer_gateway/policy.py` | 用途白名单、按用途限制 AIO 路径前缀（browser→cdp/、desktop→vnc/、terminal→terminal/static/v1/shell/ws）、Gateway 路径契约、错误类型 |
| `backend/app/services/computer_gateway/websocket_proxy.py` | Computer Gateway 的 HTTP / WebSocket 转发；noVNC HTML 的 `/vnc/` 前缀重写 |
| `backend/app/api/computer.py` | `/api/v2/computer/*`：状态、能力探测、命令、文件、浏览器/桌面/终端、桌面截图与键鼠动作、票据、控制权、空闲唤醒、受控 Gateway；命令/文件写入获取 Workspace 写租约；命令/文件/截图/桌面动作/终端/票据写审计事件 |
| `backend/alembic/versions/b1c2d3e4f5a6_add_persistent_computer_runtime.py` | 新表 + `sandbox_instances` / `browser_sessions` 新列；含 downgrade |
| `backend/scripts/computer_poc.py` | Phase 0 真实容器 PoC：镜像信息、安全档位、能力、一体化用例、重启/重建、延迟与资源采集，输出 JSON + Markdown；支持 `--volume` 与 `--browser-no-sandbox` |
| `backend/scripts/computer_perf.py` | 性能采集：0/50/100ms 注入 RTT 的 CDP 点击→可见变化、终端输入→输出、视口/DPR 核对、CDP screencast 首帧、4/8 并发点击、可配置短稳/2h 长稳与资源；采样后关闭 CDP page target，避免累积渲染进程，输出 JSON + Markdown |
| `backend/scripts/computer_resource_profiles.py` | Basic / Browser / Full 三档真实容器空闲与标准负载后的 CPU / 内存 / PIDs 对照，输出 JSON + Markdown |
| `backend/scripts/computer_resource_sampler.py` | 长稳期间周期采集运行中容器的 CPU / 内存 / PIDs，输出 JSONL 资源曲线 |
| `backend/scripts/browser_screencast_perf.py` | CDP screencast 数据面：首帧、持续 FPS、码率、帧间隔/帧龄、慢客户端 ack 背压 |
| `backend/tests/test_computer_runtime.py` | 模板、能力降级、路径约束、票据、控制租约 Fencing 与审计/过期清理、Generation 失效、Facade、容器规格（`/run` tmpfs、`BROWSER_NO_SANDBOX` 开关）、桌面动作白名单、用户接管时拒绝 Agent 输入、桌面截图保存交付物、Gateway 用途路径白名单（含 `..` 拒绝）、Computer API 写租约冲突、空闲唤醒失效运行时会话 |
| `sandbox/computer/Dockerfile` | 基于 AIO 官方镜像 + workspace-agent 的定制 Computer 镜像；构建期创建 gem(1000)、预置可写目录，并最小化适配 AIO root-only 初始化（supervisord/nginx 用户、chown、`su`、browser-supervisor）；复制脚本后归一化 CRLF，保证 healthcheck 可用 |
| `sandbox/computer/entrypoint.py` | 先启动 workspace-agent，再 exec 原始 AIO Entrypoint/CMD |
| `sandbox/computer/healthcheck.sh` | workspace-agent + AIO Daemon 双健康检查 |
| `sandbox/computer/build.sh` | 自动读取基础镜像 Entrypoint/CMD/User 并注入 Build Args；兼容空 `Cmd` 与空 `RepoDigests` |
| `sandbox/computer/runtime-config/computer.env.example` | Computer 容器运行时环境契约 |
| `docs/computer-runtime/02b-custom-image-hardened-poc.md` | 定制镜像真实 hardened PoC 报告（非 root / CapDrop / NNP / 默认 seccomp） |
| `docs/computer-runtime/poc-results-hardened.json` | 上述 PoC 的原始 JSON 证据 |
| `docs/computer-runtime/02c-custom-image-1.0.1.md` / `poc-results-101.json` | `1.0.1` hardened 复验（含容器 HEALTHCHECK=healthy） |
| `.gitattributes` | 强制 `sandbox/**/*.sh` 使用 LF，避免容器 healthcheck 因 CRLF 失败 |
| `docs/computer-runtime/07-browser-ui-poc.md` | `@agent-infra/browser-ui@0.2.2` 真实渲染兼容性 PoC、许可/依赖风险与接入设计 |
| `docs/computer-runtime/08-terminal-ui.md` | AIO 终端页经 Gateway 的真实页面验证、协议与鉴权说明 |
| `docs/computer-runtime/09-performance-matrix.md` | 注入 RTT 的点击/终端延迟、DPR 核对、4/8 并发与 2h 长稳实测 |
| `docs/computer-runtime/10-resolution-matrix.md` | 1280 / 1920 / 2560 三档视口、DPR、截图像素与延迟对比 |
| `docs/computer-runtime/11-desktop-computer-use.md` | Agent 桌面工具（截图 + 白名单键鼠）设计、权限门禁与真实容器验证 |
| `docs/computer-runtime/12-resource-profiles.md` / `12-resource-profiles.json` | Basic / Browser / Full 三档资源占用实测报告与原始 JSON |
| `docs/computer-runtime/13-screencast-perf.md` / `screencast-results.json` | CDP screencast 首帧、持续 FPS、码率、帧间隔/帧龄与慢客户端 ack 背压实测 |
| `docs/computer-runtime/13b-screencast-2mbps.md` / `screencast-2mbps.json` | 2Mbps 本地限速代理下 CDP 帧流实测、代理计数与限制说明 |
| `docs/computer-runtime/perf-results.json` / `perf-1920x1080.json` / `perf-2560x1440.json` | 性能子集原始 JSON 证据 |
| `docs/computer-runtime/perf-2h-resources.jsonl` | 2h 长稳期间每 5 分钟的资源采样曲线 |

### Frontend

| 路径 | 作用 |
|---|---|
| `frontend/src/api/computer.ts` | Computer API 与 Gateway 地址封装 |
| `frontend/src/features/preview/ComputerStatusPanel.vue` | 项目电脑状态、能力、控制权接管/交还、noVNC 桌面入口、Terminal 入口、空闲唤醒 |

## 二、修改模块

| 路径 | 修改内容 |
|---|---|
| `backend/app/models/sandbox.py` | 新增 `SandboxRuntimeTemplate`；`SandboxInstance` 增加 `runtime_template_id` / `runtime_template_version` / `capabilities_json` / `last_capability_probe_at` / `runtime_health_status`；补充运行时能力常量 |
| `backend/app/models/browser.py` | `BrowserSession` 增加 `sandbox_id` / `sandbox_generation` / `browser_runtime_id` / `browser_profile_id` / `connection_status` / `last_seen_at` 与索引 |
| `backend/app/models/__init__.py` | 注册新模型 |
| `backend/app/core/config.py` | 新增 `SANDBOX_RUNTIME_TEMPLATE` / `COMPUTER_*` 配置；启用 Computer 时校验镜像 Digest、AIO 端口、与 Sandbox 开关的依赖；新增 `COMPUTER_BROWSER_NO_SANDBOX` 显式降级开关 |
| `backend/app/main.py` | 注册 `/api/v2/computer` 路由 |
| `backend/app/sandbox_runner/executor.py` | 按模板生成容器规格：`ShmSize`、只读/可写 RootFS、可写目录 tmpfs、Browser Profile Volume、AIO 环境变量、`/dev/shm` 与 `/tmp` 策略；Computer 模板 `/run` tmpfs 放宽为 `1777`（AIO 非 root 需创建 `/run/user/<uid>`）；可选注入 `BROWSER_NO_SANDBOX`；保留 CapDrop / no-new-privileges / 非 privileged |
| `backend/app/sandbox_runner/gateway.py` | 新增 `/gateway/sandboxes/{id}/aio/{path}` 与 `/aio/ws/{path}`：固定容器 IP + AIO 端口，服务端注入 `X-AIO-API-Key` |
| `backend/app/services/sandbox/runtime.py` | Provision 选择模板并写入 Generation；Job Payload 携带模板；Browser Profile Volume 命名；新 Generation 失效旧 BrowserSession / 访问票据并发布 `computer.generation_changed` |
| `backend/app/services/sandbox/bootstrap.py` | 启动时幂等播种运行时模板 |
| `backend/app/services/sandbox/reconciler.py` | Computer 能力 / Daemon / Browser / Desktop 周期对账，健康状态变化发布事件 |
| `backend/app/services/browser/session_service.py` | 创建会话时绑定当前 Sandbox / Generation；`session_view` 返回绑定与连接状态 |
| `backend/app/services/tools/sandbox_tools.py` | 新增只读 `computer_status`、`computer_desktop_screenshot` 与写入型 `computer_desktop_action` 工具；首次解析 Sandbox 时写入 Run-Computer 绑定（Generation / 模板 / 能力快照） |
| `backend/app/services/agent_runtime/tools/policy.py` | 登记 `computer_status` / `computer_desktop_screenshot` 为只读工具，`computer_desktop_action` 为写入工具 |
| `backend/app/services/agent_runtime/tools/adapter.py` | 调用 `resolve_sandbox` 时传递 `run_id` |
| `backend/app/api/browser/__init__.py` | WebSocket 鉴权拒绝 `generation_changed` / `runtime_lost` 的旧会话；控制权缓存同步失效 |
| `frontend/src/features/browser/BrowserTaskPane.vue` | 增加“电脑”入口，嵌入 `ComputerStatusPanel` |
| `backend/tests/test_sandbox_security.py` | `fake_resolve` 适配新增的可选 `run_id` 参数（行为未变） |

## 三、明确保留（第一阶段不改）

| 模块 | 原因 |
|---|---|
| `sandbox/workspace_agent.py` | 第一阶段命令 / 文件 / Service 继续由它承载，避免一次性迁移风险 |
| `backend/app/browser_service/*` | 旧浏览器链路保留为回滚路径；PoC 与新链路验收前不删除 |
| `backend/app/preview_proxy/*` | 项目服务预览与 Grant 边界保持不变 |
| `backend/app/services/sandbox/scheduler.py` / `jobs.py` / `write_lease.py` | 保留现有资源预留、Job 队列与写租约 |
| `backend/app/services/browser/control_lease.py` | Browser 内部租约保留；Computer 级租约在其之上同步 |
| Project Verifier | 继续使用独立验收浏览器，不并入项目 Computer |
| Docker / Scheduler / Reconciler 主流程 | 不替换，只扩展模板与对账 |

## 四、数据库变更

新增表：

- `sandbox_runtime_templates`
- `computer_control_leases`
- `computer_access_tickets`
- `computer_run_bindings`

新增列：

- `sandbox_instances.runtime_template_id`（FK）/ `runtime_template_version` /
  `capabilities_json` / `last_capability_probe_at` / `runtime_health_status`
- `browser_sessions.sandbox_id` / `sandbox_generation` / `browser_runtime_id` /
  `browser_profile_id` / `connection_status` / `last_seen_at`

迁移：`b1c2d3e4f5a6`，down_revision `200e5a4725cf`；`downgrade()` 完整回滚。
`computer_*` 表对 `workspaces` / `users` 的外键使用 `ON DELETE CASCADE`，避免删除
Workspace 时被控制租约/票据/绑定阻塞（已用临时 MySQL 库验证 upgrade → downgrade →
upgrade 与 `DELETE_RULE=CASCADE`）。
