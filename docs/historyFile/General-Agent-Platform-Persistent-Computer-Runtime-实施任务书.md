# General Agent Platform --- Persistent Computer Runtime 架构改造与实施任务书

> **任务目标：** 将现有以命令执行容器为中心的
> Sandbox，升级为可持久化、可接管、由 Agent 与用户共同使用的 Computer
> Runtime。\
> **主要参考：** AIO Sandbox（agent-infra/sandbox）；辅助参考
> OpenSandbox 的运行时分层、E2B 的隔离与快照思路、KasmVNC
> 的桌面传输能力。\
> **代码审查基线：** `general-agent-platform` commit
> `a1fe7d3497dab36ea5f2a14854444b25f223bdea`。实施前必须重新检查最新
> `main`，核实文件路径、接口和模型，不能机械套用旧路径。

------------------------------------------------------------------------

## 一、背景与目标

当前平台已经具备 Workspace、Docker Sandbox
Runner、资源调度、容器生命周期管理、持久化 Volume、Preview
Proxy、Browser Service 和 Agent 工具调用等基础能力。但 Sandbox
仍以命令执行为中心，浏览器相对独立，缺少与 Workspace
同生命周期的桌面环境和 Computer Use 能力。

本次改造以 AIO Sandbox 的一体化 Computer Data Plane
为主要参考，让浏览器、Shell、文件、PTY、桌面和 Computer Use
收敛到同一台项目电脑。Agent
应能在一个连续环境中完成代码开发、依赖安装、服务启动、浏览器访问、文件下载、自动化测试、桌面操作和结果交付；用户也能接管同一台电脑，而不是连接另一个浏览器实例。

**核心目标：从"Agent 调用一组分散工具"升级为"Agent
使用一台具有统一身份、状态和生命周期的持久化电脑"。**

## 二、现状判断与总体决策

### 2.1 已有能力：优先保留

-   `Workspace`：目前与 Project 1:1 关联，作为长期工作空间。
-   `SandboxInstance`：已有 Generation 机制，容器可重建。
-   Workspace Volume：容器重建后保留项目文件。
-   Sandbox Runner：负责 Docker 容器执行。
-   Scheduler / Reconciler：资源预留、节点选择、生命周期对账。
-   Workspace Agent：现有命令、文件和服务管理。
-   Preview Proxy：项目服务预览。
-   Browser Session / Control Lease：已有浏览器会话与控制权基础。
-   Project Verifier：独立浏览器验收链路，必须继续保留。

### 2.2 主要缺口

1.  Sandbox 镜像尚未形成完整桌面环境，缺少
    Chromium、Xvfb/Xvnc、窗口管理器、Computer Use Worker 等组件。
2.  Browser Service 相对独立，项目浏览器没有始终绑定到对应 Sandbox
    Generation。
3.  浏览器下载文件需经过 Browser Service、Backend、Workspace Agent
    等多段传递。
4.  缺少统一 Computer Runtime
    API，命令、文件、浏览器和桌面能力由不同模块分别管理。
5.  缺少 Agent / User 统一控制权协调和完整桌面接管。
6.  Browser UI 的画面链路、网络
    RTT、渲染和带宽表现需要真实对照，不能仅凭架构推断性能提升。

### 2.3 技术决策

  ------------------------------------------------------------------------------------
  领域                                决策
  ----------------------------------- ------------------------------------------------
  Control Plane                       保留现有
                                      Backend、数据库、Runner、Scheduler、Reconciler

  Computer Data Plane                 以 AIO Sandbox / aiod 为主要 PoC 基座

  容器运行时                          第一阶段继续 Docker，不立即引入
                                      Kubernetes、Kata、Firecracker

  持久化                              保留 Workspace Volume；Browser Profile
                                      按安全策略单独持久化

  Agent 工具                          保留现有工具接口，内部逐步接入 Computer Runtime
                                      Facade

  Browser                             项目主链路逐步迁移到项目 Computer 内部 Chromium

  人工接管                            Browser UI 与 Desktop/VNC 两种模式并存

  验收                                Project Verifier 继续使用独立、干净的浏览器环境

  安全                                保留现有租户、项目、路径、网络和容器安全约束
  ------------------------------------------------------------------------------------

**不要整体替换现有 Sandbox Control Plane，也不要直接将 AIO 的全部 MCP
工具暴露给 Agent。**

## 三、目标架构

``` text
                    General Agent Platform
┌──────────────────────────────────────────────────────────────┐
│                       Control Plane                          │
│ Agent / LangGraph / DeepAgents                                │
│       │                                                      │
│ ComputerRuntimeFacade                                        │
│       │                                                      │
│ Workspace / Computer Registry                                │
│ Lifecycle / Scheduler / Reconciler                           │
│ Permission / Control Lease / Audit / Access Gateway          │
└──────────────────────────────┬───────────────────────────────┘
                               │ Runner Gateway / Docker
┌──────────────────────────────▼───────────────────────────────┐
│                Project Computer Sandbox                      │
│  AIO Daemon: Command / Files / PTY / Browser / Computer      │
│                                                              │
│  Workspace          Browser              Desktop             │
│  ├─ Shell           ├─ Chromium          ├─ Xvnc              │
│  ├─ Python/Node     ├─ CDP               ├─ XFCE/Openbox      │
│  ├─ Git             ├─ Playwright        ├─ Computer Use      │
│  └─ Project Files   └─ Browser Profile   └─ noVNC             │
│                                                              │
│  Persistent Workspace Volume / Browser Profile Volume        │
└──────────────────────────────┬───────────────────────────────┘
                               │
                    Computer Access Gateway
                         /            \
                    Agent Tools      User UI
                DOM/CDP/Computer   Browser UI/VNC
```

**Control Plane 负责：** Computer 身份、Workspace
绑定、生命周期、资源调度、用户权限、Run/Generation
绑定、控制租约、访问票据、网络策略和审计。

**Computer Data Plane 负责：** 容器内统一操作
API、Shell、Files、PTY、Chromium、Computer
Use、能力探测和内部组件健康状态。

## 四、Phase 0：AIO Computer PoC（最高优先级）

未经 PoC 验证，不允许直接替换生产 Sandbox 或 Browser Service。

### 4.1 部署与基础验证

1.  获取 AIO 官方 Computer 镜像和对应版本信息，记录 Tag、Digest、Daemon
    版本、CPU 架构和许可证。
2.  先运行官方镜像，再基于官方组件制作平台定制镜像。
3.  在独立测试 Docker 环境运行，不修改生产默认镜像。
4.  验证 aiod 健康检查、API Key、Capability Discovery、日志和进程重启。
5.  明确 aiod 重启后 Command / PTY / Watcher 等运行时 Session
    的丢失范围。
6.  记录镜像体积、启动耗时、空闲 CPU / 内存及桌面启用后的额外开销。

### 4.2 一体化环境用例

-   在 `/workspace` 创建文件，通过 Shell、AIO Files API、Browser
    下载三种方式访问同一文件。
-   在 Computer 内启动 Vite / FastAPI 服务，Chromium 访问该项目服务。
-   Chromium 访问公网，并验证现有 Egress / SSRF 策略。
-   浏览器下载直接落入
    `/workspace/browser-downloads`；上传直接读取授权文件。
-   Agent 通过 CDP / Playwright 操作页面。
-   Agent 通过 Computer Use 操作桌面。
-   用户通过 noVNC 看到 Agent 当前操作的同一桌面和浏览器。
-   用户接管鼠标键盘后，Agent 输入操作暂停；交还后 Agent 可继续。
-   Browser、Desktop、Daemon 分别重启，验证健康状态和恢复行为。
-   Sandbox 重建后，验证 Workspace 文件和约定的 Browser Profile
    是否保留。

### 4.3 安全兼容性

当前 Sandbox 已有非 root、只读 RootFS、CapDrop、no-new-privileges、tmpfs
等安全约束。PoC 必须验证 AIO / Chromium /
桌面组件能否在受控安全配置下运行。

-   不允许默认使用 `privileged`。
-   不允许为快速跑通而无条件使用 `seccomp=unconfined`。
-   保持非 root；尽量保留只读 RootFS，确需写入的目录逐项挂载。
-   明确 `/dev/shm`、X11、D-Bus、字体缓存、浏览器缓存目录需求。
-   采用最小必要 capabilities 和自定义 seccomp Profile。
-   CDP、aiod、Computer Use、VNC 管理端口不得直接暴露公网。
-   Browser 不得访问其他 Workspace、平台管理接口、Docker
    Socket、数据库、Runner 或云元数据地址。
-   不允许将整个 localhost 无条件加入浏览器代理 bypass。
-   项目服务访问必须经过服务注册表和端口白名单。

若官方镜像无法满足安全要求，应制作定制镜像或调整运行方式，不得直接降低生产隔离等级。

### 4.4 性能对照实验

至少比较：

  方案             浏览器/桌面                   画面链路
  ---------------- ----------------------------- ----------------------------
  A 当前基线       当前 Browser Service          Backend WebSocket + Canvas
  B Browser UI     当前或测试 Chromium           Browser UI / CDP
  C AIO Computer   Sandbox Chromium + XFCE/VNC   Browser UI + noVNC
  D 可选           AIO + KasmVNC                 CDP + 桌面视频流

测试条件：0/50/100ms RTT、正常带宽和 2Mbps
限速、1280×800/1920×1080（可用时 2560×1440）、单会话/4 并发/8
并发、普通网页/复杂页面/滚动/动画/弹窗/多
Tab、慢客户端/断线重连/长时间运行。

记录首帧时间、输入到可见变化 P50/P95、实际帧尺寸/CSS Viewport/DPR、持续
FPS、帧龄、丢帧率、带宽、CPU/内存、连接重建时间和慢客户端积压情况。

现有仓库历史测试中的约 31.8 FPS、帧龄 P95 约 37.1ms、点击可见变化 P95 约
41.7ms，仅是特定受控环境结果，不能当作所有网络下的生产承诺。

**PoC 输出：《AIO Computer PoC
验证报告》**，必须给出是否采用、组件选型、定制镜像、安全差距、性能对比和遗留风险。

## 五、Phase 1：Runtime Template 与 Runner 扩展

### 5.1 运行时模板

将"资源规格"和"运行环境模板"分离，建议增加 `SandboxRuntimeTemplate`：

  字段                          说明
  ----------------------------- -----------------------------
  id / name / version           模板标识及版本
  image / image_digest          镜像及不可变摘要
  runtime_type                  docker，预留 kata / microvm
  capabilities                  能力声明
  browser_enabled               是否启用浏览器
  desktop_enabled               是否启用桌面
  computer_use_enabled          是否启用 Computer Use
  shm_size                      `/dev/shm` 配额
  security_profile              容器安全配置
  default_resource_profile_id   默认资源规格
  enabled                       是否启用

初期提供三类模板：

-   `workspace-basic`：Shell、Files、项目服务，不启动桌面。
-   `computer-browser`：Shell、Files、Browser、CDP、Browser UI。
-   `computer-full`：在 Browser 模板上增加 Desktop、VNC、Computer Use。

模板必须版本化，镜像使用 Digest 固定，不能依赖浮动 Tag。

### 5.2 Runner 改造

根据模板生成容器规格：镜像、启动命令、环境变量、Workspace
Volume、Browser Profile Volume、`/dev/shm`、CPU/Memory/PID/Disk
限制、网络和端口策略、安全 Profile、健康检查。

保留现有 Sandbox Generation、资源预留、生命周期 Job、幂等键和
Reconciler。

### 5.3 Capability Discovery

区分：

-   `declared_capabilities`：模板声明能力；
-   `available_capabilities`：Daemon 实际探测能力；
-   `healthy_capabilities`：通过健康检查的能力。

状态至少包含状态值、版本、最后探测时间和错误原因。可选组件不可用时，Basic
Shell / Files 不应整体失效。

**验收：** 旧 Sandbox 与新 Computer Sandbox 并存；Basic
不承担桌面资源成本；Runner 能识别能力缺失并正确降级。

## 六、Phase 2：Computer Runtime Facade 与 AIO Adapter

建议新增独立适配模块（路径可按现有项目规范调整）：

``` text
backend/app/services/computer_runtime/
    facade.py
    models.py
    capabilities.py
    aio_client.py
    workspace_adapter.py
    browser_adapter.py
    desktop_adapter.py
    session_manager.py
    exceptions.py
```

Facade 统一提供 Computer
查询、能力查询、命令执行、文件读写、PTY、Browser 操作、Desktop
操作和控制权管理接口。

**迁移原则：**

1.  第一阶段保留 `workspace-agent` 的命令、文件和 Service 能力。
2.  新增 `AioDaemonClient`，优先接入 Browser、Desktop、Capability
    Discovery。
3.  Agent 现有 Tool 名称和参数尽量保持兼容。
4.  Agent 不直接依赖 AIO API 细节。
5.  不重复暴露一套 AIO MCP 工具，避免重复工具和权限旁路。
6.  后续只有在路径安全、输出截断、超时、取消、长任务、日志和权限兼容测试通过后，才评估迁移
    Shell / Files / PTY。
7.  Service Manager 的启动、健康检查、日志和自动重启能力必须保留。

**验收：** Agent
工具接口不因底层替换而大规模变化；命令、文件、浏览器下载和项目服务共享同一文件系统。

## 七、Phase 3：Browser Runtime 与人工接管

### 7.1 BrowserSession 绑定

现有 BrowserSession 应明确绑定：

-   `workspace_id`
-   `sandbox_id`
-   `sandbox_generation`
-   `browser_runtime_id`
-   `browser_profile_id`
-   `run_id`
-   `control_owner`
-   `control_lease_version`

Generation 变化后旧 BrowserSession 必须失效，不能连接旧容器或其他项目。

### 7.2 项目浏览器

项目主链路逐步改为：

``` text
Project Workspace
  └── Computer Sandbox
        └── Chromium
              ├── CDP / Playwright
              ├── Browser UI
              ├── Browser Profile
              └── /workspace 文件读写
```

要求：

-   每个 Project Computer 拥有独立 Browser Runtime / Context。
-   不同 Workspace 不共享 Cookie、LocalStorage、下载目录或 Profile。
-   下载直接写入 Workspace，上传直接读取授权文件。
-   公网和项目服务访问均受 Egress / Port Gateway 策略控制。
-   保留 Playwright / CDP DOM 操作、URL 静态校验、请求拦截和 WebSocket
    安全策略。
-   Browser UI 与 Agent 操作同一个浏览器实例和页面状态。

### 7.3 Browser UI

优先 PoC 集成 `@agent-infra/browser-ui`，检查 Vue 前端、CDP
版本、输入事件、截图、DPR、缩放、多 Tab 兼容性。

-   Browser UI 用于页面级人工观察和交互。
-   CDP 不直接暴露给客户端，通过 Computer Access Gateway 代理
    WebSocket。
-   使用绑定用户、Computer Generation、用途和过期时间的短时访问票据。
-   UI 显示实际分辨率和缩放状态，不允许低分辨率放大冒充高清。
-   慢客户端采用最新帧覆盖 / 丢帧策略，不允许无限积压。
-   支持断线重连、页面切换和会话过期提示。

### 7.4 Desktop / VNC

完整桌面按需启用，不让所有 Basic Sandbox
默认运行桌面。桌面用于文件选择器、非 DOM
页面、桌面应用、多窗口、视觉操作和用户接管。

优先验证 AIO 自带 noVNC；只有画质、带宽、延迟或编码效率不足时，再对比
KasmVNC，不要未经测试同时维护多套桌面协议。

### 7.5 统一控制权

扩展现有 Browser Control Lease 为 Computer 级控制租约，避免 Browser 和
Desktop 各自争抢控制权。

-   Agent 控制时，用户默认只读观察。
-   用户接管后，Agent 鼠标键盘输入暂停。
-   用户接管期间，Agent
    可按策略执行非交互后台工作，但不得操作同一桌面输入。
-   用户交还或租约过期后，按策略恢复 Agent 控制。
-   接管、交还、失败和超时事件必须审计。

**验收：** 用户和 Agent 操作同一台 Computer、同一 Chromium
状态，控制权无并发冲突。

## 八、Phase 4：持久化、生命周期与长程任务恢复

### 8.1 持久化边界

  数据                          要求
  ----------------------------- -----------------------------
  `/workspace` 项目文件         必须持久化
  项目服务配置                  必须可恢复
  Browser Profile               按用户授权和安全策略持久化
  下载文件                      必须落入 Workspace
  CDP / PTY / Watcher Session   运行时状态，允许重建
  临时截图 / 缓存               可清理
  Agent Run / Checkpoint        由现有 Agent Runtime 持久化

不能把"容器重启后文件还在"等同于"浏览器会话自动恢复"。浏览器进程、Tab、CDP
Session 和页面状态必须分别定义恢复策略。

### 8.2 Run 与 Generation 绑定

每个 Run 记录
`workspace_id`、`sandbox_id`、`sandbox_generation`、`runtime_template_version`、`image_digest`
和 `capability_snapshot`。

恢复 Run 时先检查原 Generation。若容器已重建：

1.  不得静默连接新 Generation 后继续执行旧命令。
2.  重新获取能力状态。
3.  检查 Workspace 文件和服务状态。
4.  重建 Browser / PTY Session。
5.  将环境变化告知 Agent。
6.  由 Agent 根据 Checkpoint 决定继续、重试或重新规划。

### 8.3 休眠与唤醒

第一阶段不实现复杂 VM 快照，先实现空闲检测、容器停止但保留
Volume、按需启动、能力重探测、项目服务恢复、Browser Profile 恢复和
Session 失效通知。后续再评估 Docker Checkpoint、Kata / Firecracker
Snapshot 或 Warm Pool。

## 九、Phase 5：安全、规模化与旧链路迁移

### 9.1 安全要求

1.  AIO Daemon 管理 API 只能由 Runner / Computer Gateway 访问。
2.  CDP、VNC、Computer Use Worker、PTY 内部端口不允许公网直连。
3.  API Key 只存放于容器 Secret / 安全配置，不能返回前端。
4.  访问票据绑定用户、Workspace、Sandbox Generation、用途和过期时间。
5.  文件操作限制在授权 Workspace。
6.  不同 Workspace 的文件、Browser Profile 和服务必须隔离。
7.  Egress 继续进行 DNS/IP 校验，防止 SSRF、DNS Rebinding 和内网访问。
8.  项目服务访问通过服务注册表和端口白名单。
9.  容器继续使用非 root、最小权限、资源限制和 PID 限制。
10. 审计 Browser 导航、文件访问、桌面接管、权限拒绝和网络拒绝事件。

### 9.2 资源治理

-   一个 Project 的 Computer 不得被其他 Project 复用。
-   同一 Workspace 写操作继续遵守现有写租约。
-   同一 Computer 桌面控制必须有唯一控制权。
-   CPU、内存、`/dev/shm`、磁盘、PID、Browser 并发均纳入资源账本。
-   Desktop 按模板和场景启用。
-   监控 Computer 创建失败、资源不足、能力缺失、容器/Daemon/Browser
    异常。

### 9.3 迁移与回滚

1.  旧 Browser Service 保留为回滚路径。
2.  新 Computer Browser 先对内部测试项目开放。
3.  按项目或用户灰度迁移。
4.  对比性能、稳定性、资源占用和体验。
5.  稳定后再逐步迁移项目浏览器主链路。
6.  Project Verifier 继续使用独立验收浏览器。
7.  旧 Browser Service 仅在无生产依赖后下线。

## 十、建议代码改造位置

以下路径基于指定审查基线，实施前必须重新核对最新分支：

  ----------------------------------------------------------------------------------------------
  代码位置                                                  改造方向
  --------------------------------------------------------- ------------------------------------
  `backend/app/models/sandbox.py`                           Runtime Template、Generation
                                                            和能力信息

  `backend/app/sandbox_runner/executor.py`                  按模板生成容器规格、安全配置和挂载

  `backend/app/services/sandbox/runtime.py`                 模板选择、Provision、Generation
                                                            生命周期

  `backend/app/services/sandbox/scheduler.py`               新模板资源需求和桌面资源预留

  `backend/app/services/sandbox/reconciler.py`              Daemon / Browser / Desktop 健康对账

  `backend/app/services/sandbox/agent_client.py`            保留现有 Workspace
                                                            Agent，评估统一客户端

  `backend/app/services/agent_runtime/sandbox_backend.py`   保留文件后端并统一路由到当前
                                                            Workspace

  `backend/app/browser_service/manager.py`                  旧浏览器保留回滚，新链路逐步迁移

  `backend/app/services/browser/session_service.py`         BrowserSession 与 Sandbox ID /
                                                            Generation 绑定

  `backend/app/services/browser/control_lease.py`           扩展 Computer 级控制租约

  `backend/app/api/sandbox/browser.py`                      Browser Gateway / WebSocket 授权

  `frontend/src/features/preview/SandboxBrowserView.vue`    评估替换或集成 Browser UI

  `sandbox/Dockerfile`                                      基于 AIO 组件制作平台定制 Computer
                                                            镜像

  `sandbox/workspace_agent.py`                              第一阶段保留，后续评估迁移
  ----------------------------------------------------------------------------------------------

建议新增：

``` text
backend/app/services/computer_runtime/
    facade.py
    aio_client.py
    capabilities.py
    browser_adapter.py
    desktop_adapter.py
    session_manager.py

backend/app/services/computer_gateway/
    access_ticket.py
    websocket_proxy.py
    control_lease.py
    policy.py

sandbox/computer/
    Dockerfile
    supervisord.conf
    healthcheck.sh
    runtime-config/
```

## 十一、关键数据模型建议

### 11.1 SandboxRuntimeTemplate

`id`、`name`、`version`、`image`、`image_digest`、`runtime_type`、`capabilities_json`、`security_profile`、`shm_size_bytes`、`default_resource_profile_id`、`enabled`、时间字段。

### 11.2 SandboxInstance 扩展

在保留 Generation、Runner、资源配额的基础上，增加或明确：

-   `runtime_template_id`
-   `runtime_template_version`
-   `image_digest`
-   `capabilities_json`
-   `last_capability_probe_at`
-   `runtime_health_status`

### 11.3 BrowserSession 扩展

-   `sandbox_id`
-   `sandbox_generation`
-   `browser_runtime_id`
-   `browser_profile_id`
-   `connection_status`
-   `last_seen_at`

### 11.4 Computer Control Lease

优先扩展现有 Control Lease，避免重复创建 Browser Lease 与 Desktop
Lease。至少包含
`workspace_id`、`sandbox_id`、`sandbox_generation`、`controller_type`、`controller_id`、`lease_token`、`expires_at`、`heartbeat_at`、`status`。

所有数据库变更必须提供迁移脚本、索引和回滚方案。第一阶段继续以 Workspace
作为逻辑 Computer 身份，不为抽象而过度新增实体。

## 十二、性能与验收标准

所有性能数据必须由自动化脚本采集，并保存原始 JSON、环境、镜像 Digest
和报告。

### 12.1 功能验收

-   [ ] Shell、Files、Browser、Desktop 在同一 Sandbox 中工作。
-   [ ] 浏览器下载直接写入 Workspace。
-   [ ] 浏览器可访问授权项目服务。
-   [ ] Agent Playwright/CDP 与用户 Browser UI 共享页面状态。
-   [ ] Agent Computer Use 与用户 VNC 共享桌面状态。
-   [ ] 用户接管期间 Agent 不争抢输入。
-   [ ] Browser Profile 按项目和用户隔离。
-   [ ] Generation 变化后旧会话失效。
-   [ ] Daemon / Browser 崩溃可发现并恢复。
-   [ ] Project Verifier 独立运行。
-   [ ] 旧 Browser Service 可回滚。

### 12.2 性能目标

以下是建议的项目验收目标，不是 AIO 官方性能承诺，最终阈值应在 PoC
后根据实际网络和硬件确认。

  指标           建议目标
  -------------- ---------------------------------------------------------
  Browser 首帧   同区域网络 P95 ≤ 1.5 秒
  Browser UI     正常负载持续约 25 FPS 或更高
  画面清晰度     实际像素与 DPR 一致，不允许低分辨率放大冒充高清
  输入响应       RTT ≤ 50ms 时端到端 P95 目标 ≤ 150ms
  100ms RTT      记录端到端数据，目标 ≤ 250ms
  慢客户端       丢弃过期帧，不允许无限积压
  长时间运行     至少 2 小时，无会话失控和明显内存泄漏
  断线恢复       可重连或明确提示失效，不得静默连接错误 Generation
  资源占用       分别统计 Basic、Browser、Full 模板空闲和峰值 CPU / 内存

### 12.3 安全验收

-   [ ] 非授权用户无法访问 Computer。
-   [ ] 访问票据过期后 WebSocket 被拒绝。
-   [ ] Workspace 文件、Browser Profile 和服务隔离。
-   [ ] Browser 无法访问平台管理端口和其他租户服务。
-   [ ] CDP、aiod、VNC 不直接暴露公网。
-   [ ] 容器不使用无必要的 privileged 权限。
-   [ ] 默认 seccomp、非 root、最小 capabilities 经过验证。
-   [ ] Egress / SSRF 防护没有退化。

## 十三、第一阶段明确不做的事情

1.  不重写 LangGraph、DeepAgents 和 Agent Runtime 主流程。
2.  不整体替换现有 Docker Runner / Scheduler / Reconciler。
3.  不立即引入 Kubernetes、Kata、Firecracker 或完整 OpenSandbox Control
    Plane。
4.  不立即实现 VM 内存快照和跨节点热迁移。
5.  不把 AIO 全部 MCP 工具直接暴露给 Agent。
6.  不让所有 Basic Sandbox 默认启动完整桌面。
7.  不删除 Project Verifier。
8.  不在 PoC 前下线旧 Browser Service。
9.  不为兼容桌面组件而无条件关闭容器安全限制。
10. 不把文件持久化误认为浏览器和进程会话自动恢复。

## 十四、交付物

1.  架构设计文档：Control Plane、Computer Data
    Plane、Gateway、持久化与安全边界。
2.  AIO Computer PoC
    验证报告：功能、安全、性能、资源占用、兼容性和选型。
3.  定制镜像：Dockerfile、进程管理、健康检查、版本和 Digest。
4.  数据库迁移：Runtime Template、Sandbox、BrowserSession、Control
    Lease。
5.  Backend：AIO Client、Computer Runtime
    Facade、Gateway、权限和生命周期集成。
6.  Frontend：Browser UI、Desktop/VNC、Terminal、状态和控制权 UI。
7.  自动化测试：功能、并发、网络、恢复、安全和性能。
8.  部署手册：镜像构建、环境变量、端口、Volume、网络和升级。
9.  回滚手册：恢复旧 Browser Service 和旧 Sandbox 镜像。
10. 最终验收报告：逐项通过情况、未解决问题、风险和后续计划。

## 十五、执行要求

1.  重新检查最新 `main`，确认本任务书中的代码路径、接口和模型仍然成立。
2.  先输出代码差异清单，标注新增、修改、保留模块。
3.  先完成 Phase 0 PoC 和对照实验，形成报告。
4.  根据 PoC 结果确定 AIO 版本、镜像 Digest、Browser UI 和桌面传输方案。
5.  经确认后再进入 Phase 1--5，按阶段提交。
6.  每个阶段必须有自动化测试、部署说明和回滚路径。
7.  新链路验收前不得删除旧链路。
8.  不允许用 Mock、静态截图或伪造能力状态代替真实容器测试。
9.  不允许把 AIO Daemon API Key 或管理端口暴露给前端。
10. 关键决策必须有真实测试证据，不能以"理论上支持"作为完成标准。

### 最终 Definition of Done

平台具备一台与 Workspace 绑定的持久化 Computer。Agent
能在其中完成代码开发、命令执行、服务启动、浏览器自动化、桌面视觉操作和文件处理；用户能够通过
Browser UI / VNC
观察并接管同一台电脑；平台统一管理资源、权限、网络、生命周期和恢复；现有
Agent Runtime、Workspace、Runner
和独立验收链路继续可用，并通过真实安全、性能和长程任务测试。

**最终交付不是"接入了 AIO"，而是 General Agent Platform
真正具备可管理、可持久化、可接管的 Persistent Agent Computer Runtime。**
