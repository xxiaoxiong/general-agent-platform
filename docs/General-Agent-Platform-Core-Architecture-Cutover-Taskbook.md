# General Agent Platform — 核心架构重构与强制切换任务书

> **任务性质：核心执行架构替换 / Breaking Architecture Migration**  
> **代码基线：** `41373628e36af0593813cdcfa0ddf9d7272bbdf1`（2026-12-06）  
> **目标：** 将 Workspace Computer 变成唯一的交互式任务执行环境，完成从分散工具架构向统一电脑架构的生产切换。  
> **实施对象：** Codex / Claude Code / Trae 等具备仓库读写、运行测试与 Docker 联调能力的编码 Agent。

## 1. 改造背景与结论

上一轮 Persistent Computer Runtime 改造已经引入 AIO 沙箱、平台定制镜像、Computer Facade、Gateway、能力探测、控制权租约和性能 PoC。这些是本轮应复用的基础，而不是本轮的最终交付目标。

**当前仍是旧架构主导、新 Computer Runtime 附加的状态。** 不能因为新增了 Computer API、沙箱状态字段、桌面截图工具或 AIO 镜像，就认定 Agent 已经拥有统一电脑。只有真实 Agent 执行的浏览器、代码、文件、终端、桌面及应用服务在同一授权计算环境内协同，才算达到目标。

本轮必须完成核心架构替换与默认生产路径切换。允许实施期间短暂并存，但最终版本不得依赖旧的全局浏览器服务，不得保留静默回退到旧执行架构的路径。

### 1.1 当前代码审计与迁移重点

以下为固定提交上的实际代码及仓库报告证据。执行者应先核对最新 HEAD 是否变化，并提交实际调用图与差异清单；不得以本文的路径名称替代代码调查。

| 当前证据 | 问题 | 本轮要求 |
| --- | --- | --- |
| `backend/app/core/config.py:337–338`：`SANDBOX_RUNTIME_TEMPLATE="workspace-basic"`，`COMPUTER_RUNTIME_ENABLED=False` | 新架构默认关闭 | 默认统一电脑模板；运行时缺失明确报错，不退回旧架构 |
| `backend/app/services/browser/session_service.py:170,229,474,910,1123,1151,1203` 直接调用 `browser_client` | BrowserSession 创建、恢复、DOM、动作、Tab、截图仍走全局服务 | 全部改为按 Computer identity 路由到对应沙箱内的浏览器 |
| `backend/app/services/browser/browser_client.py:36–44` 使用 `BROWSER_SERVICE_URL` | 全局浏览器进程仍是生产依赖 | 移除生产全局服务客户端及其配置依赖 |
| `backend/app/services/computer_runtime/browser_adapter.py:3` 明确说明第一阶段仍由独立 browser-service 承载主链路 | 仅提供 info、截图和目录等辅助能力 | 将 BrowserAdapter 扩展为完整的数据面驱动并接管调用，而非另建第四套 API |
| `backend/app/services/tools/sandbox_tools.py:544–568` 中命令直接调用 `agent_client.exec_command` | 执行工具未统一经过 Computer Facade；操作事实源分散 | 所有工作环境操作通过统一的绑定与授权入口，底层可复用成熟执行机制 |
| `backend/app/services/computer_runtime/facade.py:109–125,174–248` | Facade 已存在但仍受开关约束，尚未覆盖浏览器完整语义 | 作为唯一环境操作契约演进，补齐能力，不重复创建平行 Runtime |
| `docker/docker-compose.yml:329,485–495` | 默认部署仍包含全局 browser-service | 新版默认 Compose 无该服务；删除依赖及旧路由 |
| `frontend/src/features/browser/BrowserTaskPane.vue:19–22,66–68` | 当前变化主要包括 Computer 状态面板，不能证明旧画面流已替换 | 新 UI 必须连接目标 Computer 中真实 Chromium / Desktop |
| `docs/computer-runtime/06-acceptance-report.md:146–194` | 仓库自身确认 Shell/Files/PTY 尚未迁移、Browser UI 未生产接入、AIO 出口隔离仅部分验证 | 这些是发布阻断项，不得降为后续优化 |

补充：上一轮报告记录了定制镜像 hardened PoC、2 小时稳定性、CDP 首帧和 2 Mbps 帧流测试。这证明部分组件可行，不证明完整 Agent → Backend → Runner → Computer → 前端链路可用。

### 1.2 本轮目标与非目标

**目标：** 统一计算环境、统一执行入口、统一身份及代际、统一文件空间、统一浏览器及用户交互、统一恢复与安全边界，迁移所有实际调用方，最终完成生产切换。

**非目标：** 重写 DeepAgents、LangGraph、Durable Run、Goal Runtime、Work Orchestrator、Agent Team、RAG、模型接入或测评体系；引入 Kubernetes、微服务拆分或替换数据库；强制每条普通聊天消息创建容器；将所有外部 API / MCP / 知识检索工具搬进沙箱；将离线隔离 Project Verifier 和生产 Workspace 混为一体。

## 2. 目标架构与设计决策

### 2.1 从旧架构切换到新架构

旧架构（简化）：

```mermaid
flowchart LR
    A[Agent Runtime] --> B[Browser Tools]
    A --> C[Sandbox Tools]
    A --> D[File Tools]
    B --> E[Global Browser Service]
    C --> F[Workspace Sandbox]
    D --> G[Platform files or workspace]
    E -. artifact transfer .-> F
    U[User Browser UI] --> E
```

新架构（目标）：

```mermaid
flowchart TB
    U[User / Web UI] --> API[Backend API / Computer Gateway]
    A[DeepAgents / LangGraph / Durable Run] --> T[Tool Policy / Ledger / HITL]
    T --> F[Computer Runtime Facade]
    API --> F
    T --> E[External API / RAG / MCP]
    F --> B[Computer Binding / Lease / Generation]
    B --> R[Sandbox Runner / Scheduler / Reconciler]
    R --> G[Scoped Data-plane Gateway]
    subgraph C[Workspace Computer - one Docker sandbox]
        D[aiod / local automation adapter]
        D --> S[Shell / PTY / Code]
        D --> W[Files / Artifacts]
        D --> P[Chromium / DOM / CDP]
        D --> X[Desktop / VNC]
        S --> V[Local app services]
        P --> V
        P --> W
        S --> W
        X --> P
        M[(Persistent workspace / scoped browser profile)] --- W
    end
    G --> D
```

Control Plane 保留在平台端，负责权限、编排、调度、持久化状态、审计和访问代理；Computer Data Plane 承担实际工作环境。Agent 大模型推理与 LangGraph 控制循环不必运行于容器中。**统一环境不等于把后端和 Agent Harness 全部塞进一个 Docker 镜像。**

### 2.2 强制架构决策（ADR）

| 决策 | 要求 |
| --- | --- |
| ADR-01：执行环境 | 继续采用项目级 Docker Workspace；浏览器、文件、应用进程、PTY、桌面共同位于同一 Computer Sandbox 的隔离边界内 |
| ADR-02：数据面 | 基于现有平台定制 AIO/aiod 镜像；固定可信镜像 Digest；禁止生产直接使用未通过安全基线的官方镜像 |
| ADR-03：唯一入口 | 演进现有 `ComputerRuntimeFacade`；Agent 工具和用户 API 必须共享 Computer 绑定及授权契约，禁止工具直连全局浏览器或绕过 Runner/Gateway |
| ADR-04：浏览器 | Chromium 在目标 Computer 内运行；迁移成熟 Playwright/DOM 逻辑到沙箱内轻量 automation adapter，优先复用 AIO 浏览器能力；必要时通过受控 CDP 连接同一浏览器，不得另启动远程 Chromium |
| ADR-05：生命周期 | Workspace 持久，Computer 可休眠/重建；Run 生命周期与 Computer 解耦；文件可持久化不代表内存、PID、Tab 或所有浏览器运行态都能跨重建恢复 |
| ADR-06：任务绑定 | 项目任务绑定项目 Computer；非项目任务如需要浏览器/代码/电脑，按用户及会话惰性分配私有临时 Workspace Computer；普通推理不分配计算资源 |
| ADR-07：兼容策略 | 保留必要的 Tool 名称、API schema 和前端事件协议，迁移其实现；最终无双执行内核，无隐式 legacy fallback |
| ADR-08：安全边界 | 不以同容器为天然安全证明；不向模型或用户暴露 Docker Socket、裸 CDP、aiod 管理端口、内部网络凭据 |

选型说明：AIO 负责环境与数据面，不取代现有 Harness。Playwright 的 `connect_over_cdp` 能连接现有 Chromium，但其协议能力并不等价于完整 Playwright 连接；因此必须用固定镜像上的真实场景测试验证上传下载、弹窗、Tab、DOM 和生命周期行为。禁止仅凭上游文档声明支持即标为完成。

## 3. 领域模型与运行机制重构

### 3.1 统一 Computer 身份和事实源

复用现有 Workspace、Sandbox、Computer、Run 绑定、BrowserSession、Control Lease 等模型，清理重复概念；不强制新增一套平行表。最终模型必须能够表达：

| 实体 | 职责 |
| --- | --- |
| Workspace | 持久项目或会话工作区、所有者、权限、数据卷、保留期限 |
| Computer / Sandbox | 当前计算环境、镜像 Digest、Runner、网络、资源规格、期望/观测状态、generation |
| RunComputerBinding | Run 到已授权 workspace/computer/generation 的稳定绑定及操作权限；恢复后显式重绑定 |
| BrowserSession / TerminalSession | Computer 内部会话句柄、Tab/PTY、用户身份及当前 generation；不再代表独立远端电脑 |
| Computer Control Lease | Agent / User 控制权、fencing version、TTL、作用域、接管状态 |
| Operation / Artifact | 工具副作用、命令运行状态、来源、内容摘要、文件路径、校验结果和审计关联 |

同一 Workspace 在正常情况下仅有一个当前可写 Computer generation。创建与唤醒必须具备幂等性、分布式锁或数据库 CAS；并发请求不能创建两台有效电脑。任何过期绑定、访问票据、PTY、BrowserSession、操作句柄均不得指向新一代实例而不经显式校验。

### 3.2 Agent 执行主流程

1. 用户发起对话或任务；Agent Runtime 按现有逻辑创建 Durable Run。
2. 当需要电脑能力时，通过 Computer Resolver 基于可信 Run Context 解析 Workspace，并检查成员权限、资源配额、镜像及能力要求；模型不能自行传入其他用户/项目身份。
3. 创建或唤醒 Computer，确认 generation、Runner、健康状态；建立 RunComputerBinding。
4. DeepAgents 工具经 Tool Policy、HITL、Ledger 进入统一 Facade，按 binding 发送数据面请求。
5. Shell、文件、Browser、Desktop、PTY 和应用服务共同操作该 Workspace；产物通过统一 Artifact 引用交付。
6. 用户从 Computer 工作台观察、接管及交还；Agent 根据控制租约等待或恢复，不无限轮询。
7. Run 完成后释放 Run 租约，但保留符合策略的 Workspace、文件及运行服务；空闲时回收计算资源，后续任务显式恢复。

纯对话或只调用知识检索/API 的任务无需启动电脑。首次工具调用即触发分配也可以，但必须保证后续所有环境工具共享同一绑定。

## 4. 核心实施任务

### P0 — 基线冻结、调用图与迁移清单

- 从实际 HEAD 枚举 Agent 工具注册、DeepAgents 内置文件/backend、Browser API、用户终端、预览、文件上传下载、WorkPlan/Goal/Team、项目验收与测评入口。
- 建立「入口 → handler → domain service → provider → 实际容器进程/路径」迁移矩阵，标注 legacy 调用及依赖。审查生产 Compose、Nginx、环境配置、前端 WS 和部署脚本。
- 固定可回滚版本及数据备份方案；复跑旧版基准用例和已有 PoC，记录 commit、镜像 Digest、环境及原始测试结果。确认现有测试是否 mock 了实际执行路径。
- 交付 `docs/computer-cutover/00-baseline.md` 与逐项迁移清单。只完成清单不算完成本次任务。

### P1 — 重构 Computer Runtime 为唯一工作环境入口

- 在 `backend/app/services/computer_runtime/` 复用并收敛 Facade、Binding Resolver、Session Manager、Provider Adapter 和 Gateway；定义完整的 Command、File、PTY、Browser、Desktop、Service、Artifact 操作契约。
- 所有请求携带可信 Computer identity、generation、Run/actor、operation ID、必要控制租约及超时；Runner 端重新校验目标容器标签、租户、generation 和操作授权，而不是只信任 Backend 的路由参数。
- 重构 `services/sandbox/`、`sandbox_runner/` 之间的职责：Scheduler/Reconciler 管生命周期，Runner 管 Docker，Facade 管环境操作。数据面通过定向内部 Gateway 访问目标容器。
- 建立 ready / waking / busy / sleeping / failed / interrupted 等一致状态；区分缺少能力、资源不足、租约冲突、代际失效及数据面不健康；错误必须结构化、可观测、可恢复。
- 将 `workspace-basic` 从交互式 Agent 生产模板中移除；保留经过验证的 Computer 资源规格（轻量、标准、重任务），规格差异不得导致架构回退。

**验收：** 并发创建 20 个请求只产生一个有效 generation；重建后旧票据、句柄和旧 Runner 操作均被拒绝；实际工具调用与 UI 会话可追踪到同一容器 ID。

### P2 — 浏览器执行内核替换（最高优先级）

- 迁移 `services/browser/session_service.py`、`services/browser/browser_client.py`、`services/tools/browser_tools.py`、`api/browser/` 以及相关 WS/控制权调用。保留已有成熟的 DOM 提取、元素引用、动作验证、搜索结果提取、Console、弹窗与 Tab 处理逻辑，移植到目标 Computer 的数据面适配器。
- 所有浏览器 session 创建、导航、快照、截图、点击、填写、按键、选择、滚动、等待、Tab、弹窗、Console、上传下载、关闭和恢复必须指向 Run 已绑定 Computer 内的 Chromium。不允许跨 Computer 路由或仅修改 DB 绑定字段。
- 优先在容器内部运行轻量自动化适配器连接现有 Chromium，避免通过公网链路反复搬运完整 DOM/大文件；如果选择 AIO 原生 API 或 CDP，必须逐项验证能力完整性。不得使用第二台远程 Chromium 做隐式 fallback。
- Browser 元素引用绑定 session、tab 和 snapshot epoch；页面跳转或动态变化后必须重新获取引用，过期引用不得误点。浏览器副作用与 Agent Ledger 关联，未知提交结果先核验再决定是否重试。
- 上传从 `/workspace` 授权文件直接选择；下载在容器本地可靠落盘到项目可访问目录，返回真实路径、大小和 checksum；处理下载完成、失败、同名冲突、路径遍历及符号链接。禁止浏览器文件经 Backend Base64 往返搬运作为正常内部路径。
- 项目内部 Web 应用由该 Computer 的 Chromium 访问同容器受控端口；用户对外预览仍走授权 Preview Gateway。对公网、企业允许域、同项目服务建立明确访问策略，不允许因支持 localhost 而开放所有内部管理端口。

**验收：** 不启动旧 `browser-service`，真实 Agent 完成打开网页、DOM 查找、表单填写、Tab 切换、文件下载、Shell 读取下载物、上传、页面验证；浏览器 PID、沙箱标签、文件哈希和 trace 证明同一环境。

### P3 — Shell、Files、PTY、代码执行与应用服务迁移

- 将 `sandbox_tools.py` 中命令、操作查询、取消、日志及应用服务相关 handler 迁入 Facade 的统一绑定与操作契约，保留原有异步 operation ID、超时、取消、状态恢复等可靠性。
- 基于现有 `workspace_adapter.py` 和 `aio_client.py`，优先迁移到固定 AIO 镜像上的命令/文件/PTY API。若固定版本缺少异步命令持久化或取消等语义，可保留已有本地执行实现作为同一 Computer 内的 provider，但不能绕过 Facade，也不能创建第二个执行环境；需记录 ADR 和契约测试，不得静默降级。
- 审查 DeepAgents 内置文件工具、Python 执行、补丁工具、代码编辑、用户文件管理、附件导入及产物导出。项目和私有临时 Workspace 内的任务文件必须落在同一受控目录；知识库、提示词、对象存储仍作为外部资源，按需导入，不整体迁入容器。
- 命令与 PTY 共用 Computer 与文件目录；不同 shell 的环境变量、cwd 等进程局部状态不得假定天然共享。运行时安装的依赖若需要跨重建持久化，应通过明确卷、依赖锁或重建清单保障。
- 保留 WorkspaceService 的 desired/observed state、端口授权、日志和健康检查；应用进程在当前 Computer 内启动，不由 Backend 宿主运行。Preview Grant 与 generation 关联，重建后重新核验服务状态。

**验收：** Agent 写入项目代码，终端看到相同文件并运行，启动 Web 服务后由同一 Chromium 访问，自动识别缺陷、修改代码、刷新验证、导出文件；无需依赖宿主工作目录。

### P4 — 用户电脑工作台与 Computer Use 接管

- 将现有 BrowserTaskPane / Preview / ComputerStatusPanel 改造为统一 Computer 工作台：浏览器、桌面、终端、文件、应用预览、任务状态共享一个 workspace/computer/generation 上下文。不是只增加一个状态面板。
- Browser UI 的渲染流和 Agent DOM 控制必须来自同一浏览器实例。浏览器页面与 Desktop 的当前窗口、Tab 关联可查证；用户可查看 Agent 正在操作的页面并在授权后接管。
- 接入生产 Browser Gateway、Desktop Gateway、PTY 流及重连机制。数据流采用有界队列、过时帧丢弃、背压和分辨率/码率调整；不把图像 Base64 当作持续视频传输协议。
- 统一现有 Browser Control Lease 与 Computer Gateway 租约的权限语义，明确浏览器/桌面交互租约和终端写入租约是否冲突；默认防止同一浏览器被双方同时操作。用户接管后阻断旧 Agent 输入；交还后重新观察页面再继续。
- 完成视觉 Computer Use 闭环：截图 → 模型/Agent 判断 → 坐标动作 → 结果观察；使用现有视觉能力，区分 DOM 模式与 GUI 模式；不可操作或无视觉模型时明确反馈，不冒充成功。无需另造独立模型编排内核。
- 现有 `@agent-infra/browser-ui` 仅为候选组件；若采用，必须完成许可、依赖漏洞和实际 Vue 集成审查；不允许把未通过审查的 PoC 组件直接加入生产。

**验收：** 真实 Web 前端呈现 Agent 操作的同一页面；用户接管点击后 Agent 可观察变化；终端写入文件后文件面板立即可见；断线重连不创建新浏览器；视口缩放下坐标命中准确。

### P5 — 持久化、长任务、多 Agent 与异常恢复

- 将 RunComputerBinding 接入 Durable Worker、Goal、Work Orchestrator、Team、Checkpoint 与取消机制。恢复时检查 generation 和外部 operation 状态，不把 LLM checkpoint 等同于电脑状态。
- 同一项目的 Team 成员共享同一 Computer 时，定义文件写入锁/冲突策略、浏览器交互租约与并发额度；并行浏览可使用同电脑内授权独立 Tab/Context，但浏览器 Profile 必须按授权身份隔离。无授权不得访问队友或其他用户的私有登录态。
- Workspace 与 Browser Profile 分开定义保留策略。多人项目共享代码不意味着共享 Cookie、密码或登录态；按用户/项目授权范围隔离 Profile，持久化敏感状态需加密、访问控制、清理和审计。无法安全实现时禁用持久登录，而不是共享默认 Profile。
- 容器休眠或重建时保留项目文件、允许保留的 Profile 与服务定义；进程、PTY、未保存页面状态可能中断。对旧 generation 操作标记 interrupted/unknown；非幂等动作不得盲目重放。
- 明确 Run 取消、Computer 停止、项目删除的不同含义；Run 取消不误杀其他 Run，项目删除需显式处理卷与数据保留；数据库与 Runner 失联后由 Reconciler 清理孤儿资源。
- Project Verifier 可继续使用独立的干净验收容器（只读源产物或受控快照），以独立复现为目标，不是 Agent 的第二台交互式电脑；浏览器 E2E 验证仍须真实执行，记录 verifier 与 production computer 的差异。

**验收：** Agent Worker 重启、Backend 重启、浏览器崩溃、容器重建、Runner 暂时不可达、用户接管等故障均得到明确状态与合理恢复；持久文件哈希一致；未确认外部提交不会重复执行。

### P6 — 安全、网络与生产镜像门禁（贯穿 P1–P5）

- 复用 `sandbox/computer/` 定制镜像；发布至受信 Registry 并锁定 Digest。非 root、非 privileged、CapDrop、no-new-privileges、seccomp、资源限制与 Chromium sandbox 必须在目标 Docker 宿主实测。不得用 `--no-sandbox`、host network、Docker Socket 挂载或扩大权限来解决普通功能错误。若安全基线无法满足，阻断发布并提交差距报告。
- 重点迁移旧 browser-service 的 Egress/SSRF 防护。网络边界覆盖 Chromium、shell、代码、子进程、代理、DNS、重定向、iframe、WebSocket 等实际数据面，而非仅在初始 URL 校验。默认拒绝平台控制面、宿主、其他租户、metadata 地址及非授权私网；企业内网访问采用显式目的地白名单与专用代理。
- 同一容器内的工作代码与 aiod、浏览器、桌面属于同一计算环境，不能假设它们天然彼此隔离。控制面凭据不得进入普通进程环境；数据面服务需限制权限、入口和可访问路径。具备 Shell 的任务可能直接发起网络请求或调用本地自动化接口，因此必须在环境/网络层落实不可绕过的策略；不能仅依赖模型工具审批。
- Gateway 按用户、workspace、computer、generation、purpose、scope、expiry 授权，禁止路径穿越、票据复用越权、开放代理与裸 CDP/VNC；用户接管输入及文件写入均校验当前租约。敏感日志、屏幕、Cookie、命令内容按策略脱敏与保留。
- 文件访问防目录逃逸、符号链接、归档穿越；设置磁盘/CPU/内存/PID/网络/会话配额；控制并发、闲置回收、孤儿清理。多租户 Docker 的宿主内核共享风险必须记录，不能声称等价于 VM 隔离。

**验收：** 实际运行跨项目访问、DNS/重定向/私网、shell 网络绕过、过期票据、旧 generation、用户接管竞态、目录逃逸等负向用例；所有 P0 安全测试通过后才能执行生产切换。

### P7 — 强制切换与旧架构退出

这是本任务与上一轮的最大区别，必须实际完成。

1. **准备阶段：** 完成数据库向前迁移、旧 Workspace 文件清单/哈希、镜像发布、兼容性检查和回滚演练。只允许迁移期临时存在双架构，不允许新旧架构同时写同一 Workspace。
2. **切换阶段：** 停止接收旧环境的新 Run，排空或显式中断存量任务；旧容器停止后复用经过验证的项目卷创建 Computer generation；旧 BrowserSession 标记失效，用户必要时重新登录。不得无授权复制全局浏览器 Profile。
3. **生产默认：** 新部署与升级部署均以 Computer 模板为默认。删除或拒绝 `COMPUTER_RUNTIME_ENABLED=false` 及交互式 `workspace-basic` 等旧路由组合；`BROWSER_SERVICE_URL` 不再作为正常生产依赖。
4. **物理下线：** 从默认 Compose、生产 Nginx 路由、部署脚本、健康检查、依赖网络和环境示例中移除全局 `browser-service`。将必要代码迁入新 adapter 后删除不可达 legacy 实现；兼容 API 仅作为新架构包装，不保留旧执行能力。
5. **失败语义：** 新 Computer 无法启动时返回可诊断失败、等待资源或按新架构重试；禁止静默切换到旧 Browser Service、Backend 本机执行、临时无绑定容器。
6. **回滚：** 仅在发布级别，通过明确运维操作恢复旧版本部署与兼容数据备份；冻结写入、评估新产物和数据库迁移是否可逆，优先向前修复，严禁自动降级或通过业务开关路由回旧运行时。回滚包不进入新版常态运行链路。

**验收：** 默认 `docker compose up` 部署（按仓库实际入口执行）在旧服务不存在、旧地址不可达的情况下通过完整真实任务。CI 静态依赖检查和运行 trace 同时证明无旧路径；新架构故障注入时无 legacy 请求。

## 5. 强制端到端验收体系

必须使用真实 Docker、真实 Backend/Worker/Runner、真实 Chromium、真实前端和至少一种实际配置的大模型。采用本地可控 fixture 站点复现任务，以可重复的断言为主，公网场景作补充。Mock、单元测试、PoC、截图证明和手工描述不能替代生产链路验收。

| 编号 | 验收任务 | 必须提供的证据 |
| --- | --- | --- |
| E01 | 无项目对话中 Agent 使用浏览器下载 CSV，再调用 Python 分析并生成文件 | 临时 Computer 绑定、下载路径、输入输出哈希、产物可下载 |
| E02 | 项目内开发 Web 应用，启动服务，用浏览器执行功能验证，自动修复错误并再次验收 | 相同 Computer ID、服务日志、DOM/截图、真实断言、修复前后差异 |
| E03 | 用户在 Agent 操作期间观察、接管、登录或修改页面，再交还 | 同一 Browser/Tab，租约版本变化，旧动作拒绝，恢复后重新观察 |
| E04 | 浏览器下载较大文件、Shell 处理、文件工具读取、浏览器上传处理后的文件 | 同一挂载目录和 SHA-256；无 Backend Base64 内部搬运；服务端接收校验 |
| E05 | 纯视觉 GUI 操作与 DOM 操作交替 | 同一 Chromium，截图及操作结果一致，异常时明确失败 |
| E06 | 多轮任务中断、Worker 重启、浏览器重启、Computer generation 更新 | Durable Run 继续或明确 interrupted，文件不丢，旧票据拒绝，非幂等动作不重复 |
| E07 | 多项目、多用户并发；Team 成员协作 | 各 Computer 网络/卷/身份独立；同项目锁及 Profile 隔离正确；超额时排队或拒绝 |
| E08 | 新部署和存量 Workspace 升级 | Compose 不存在旧 browser-service，迁移前后文件哈希一致，旧会话合理失效 |
| E09 | 网络与权限对抗测试 | Shell 和 Browser 均无法越权访问平台、宿主、其他租户；票据及路径攻击被拒绝 |
| E10 | AIO/Runner 停止、不可达或缺少能力 | 结构化错误、恢复行为及告警；不存在旧服务、宿主或新临时容器隐式 fallback |
| E11 | Goal 长任务、WorkPlan、Agent Team、测评任务回归 | 关键链路正常，生产型验收使用统一 Computer，独立 Verifier 不被误改 |
| E12 | 前端生产画面流和终端实测 | 浏览器端到端 FPS、首帧、帧龄、输入至绘制 P95、资源曲线、断线恢复 |

每个用例报告 `run_id / workspace_id / sandbox_id / container_id / generation / browser_runtime_id / operation_id` 等适用字段，附机器可读 trace、断言与失败日志；可使用脱敏 ID。证据不足标记 NOT VERIFIED，不得标记 PASS。

### 5.1 性能、容量和稳定性目标

以下为本任务拟定的初始发布 SLO，不是当前代码已经达成的成绩，也不是硬件无关的容量承诺。基准须注明宿主、镜像、客户端、RTT、页面负载、采样次数和并发 Computer 数；不得拿单个 CDP 数据面测试替代前端表现。

| 指标 | 初始验收目标 |
| --- | --- |
| 浏览器生产链路首帧 | Computer 已就绪时，局域网 P95 ≤ 1s |
| 用户点击至可见画面更新 | RTT ≤ 20ms 时 P95 ≤ 250ms；RTT 50ms 时 P95 ≤ 450ms |
| 画面清晰度 | 默认支持 1920×1080，坐标及 DPR 正确；高分辨率配置可选 |
| 动态页面帧率 | LAN 标准 1080p 测试页面 ≥ 20 FPS；2 Mbps / 50ms RTT 自适应场景 ≥ 10 FPS，禁止持续堆积旧帧 |
| 终端交互 | 局域网输入至输出 P95 ≤ 150ms，测量真实前端链路 |
| 稳定性 | 至少 2 小时多工具连续运行及 8 小时长任务/空闲唤醒混合测试；无未处理崩溃、数据丢失或孤儿容器 |
| 并发 | 至少 4 个真实独立 Computer 联调；目标宿主资源允许时测 8 个；资源不足时验证准入和排队，不虚报容量 |
| 对照 | 同宿主同任务与旧版记录对比任务完成率、工具延迟、峰值内存/CPU、画面质量和失败率；重大回归须说明并解决或明确申请放行 |

P95 等延迟指标必须有足够采样（建议每个场景不少于 100 次操作，帧流至少 60 秒）；UI 画面测试含动态内容及滚动，禁止只测试静态网页。若 SLO 无法达到，提交真实瓶颈及优化数据，不自行降低门槛或把失败改为通过。

### 5.2 CI 与发布硬门禁

- 单元、契约、迁移、集成、真实 E2E、安全、前端构建及性能回归测试通过；不允许删除既有有效测试、扩大 skip/xfail 或用 mock 掩盖缺失实现。
- 静态检查：生产代码中不得存在对旧全局 Browser Client 或 legacy 路由的有效依赖；历史文档、迁移脚本和负向测试可以保留必要字符串。检查所有工具注册与 API 入口，不仅检查代码文件是否删除。
- 部署检查：新默认配置、镜像 Digest、安全档位、数据库迁移和 Compose 渲染结果正确；`docker compose config --services` 中无旧全局浏览器服务。
- 动态检查：全部交互式工具执行 trace 具有真实 Computer identity；legacy provider 调用计数为零，跨环境调用拒绝计数符合预期；网络隔离不是仅靠 mock 验证。
- E01–E11 必须 PASS；E12 必须提交生产端到端实测，未达标不得宣称已完成生产级强制切换。环境缺失或测试未执行则列为阻断，不得伪造证据。

## 6. 实施顺序与交付物

| 阶段 | 主要交付 | 退出条件 |
| --- | --- | --- |
| A：架构冻结 | P0、ADR、基线及迁移矩阵 | 明确所有旧调用方、生产依赖与回滚方案 |
| B：执行内核切换 | P1–P3，P6 基础安全 | 命令、文件、浏览器共享同一真实 Computer；E01/E02/E04 通过 |
| C：产品与可靠性 | P4–P5，P6 完整安全 | 用户工作台、接管、恢复、多人、多任务链路真实通过 |
| D：强制切换 | P7，CI/部署迁移 | 旧全局浏览器物理下线；新旧数据迁移及回滚演练完成 |
| E：发布验收 | 完整 E01–E12、性能、安全与回归报告 | 全部硬门禁通过，生产默认路径唯一 |

要求在一个改造周期内完成 A–E；各阶段为依赖顺序，不是把切换任务无限延期的理由。执行者遇到缺少依赖时优先在本地可控环境修复并继续；无法验证的真实阻断项必须说明，不得自称交付完成。

最终提交以下内容：

- 实际代码、数据库迁移、定制镜像构建配置、生产 Compose 和前端实现；不只提交方案文档。
- `docs/computer-cutover/00-baseline.md`：基线、真实调用链、迁移前后对照。
- `docs/computer-cutover/01-architecture.md`：最终架构、ADR、身份/生命周期、数据面接口及安全边界。
- `docs/computer-cutover/02-migration-cutover.md`：存量升级、发布切换、回滚及旧架构退出清单。
- `docs/computer-cutover/03-acceptance.md`：逐项验收及原始证据位置、测试命令、结果、已知限制、未通过项。
- `docs/computer-cutover/04-performance-security.md`：真实生产链路性能、资源预算、网络与安全实测。
- 可一键执行的端到端验收脚本、静态架构门禁及机器可读报告；按仓库现有规范组织文件，避免增加冗余框架。

## 7. 完成定义（Definition of Done）

本次任务的最终判断不是“Persistent Computer Runtime 做了多少功能”，而是“旧的分散执行架构是否已经退出”。只有以下条件全部成立，才能宣告完成：

- 新部署及升级后的交互式任务默认且唯一使用 Workspace Computer。
- 浏览器实际进程、Shell、工作文件、应用服务、用户交互位于同一授权 Computer 环境，运行证据可核查。
- Agent 原有浏览器/文件/命令工具及 UI 已迁移；不存在旧全局浏览器或宿主执行回退。
- 真实复杂任务能够跨浏览器、代码、文件、应用验证及交付完成闭环。
- 长任务、接管、恢复、隔离、性能及安全验收全部通过。
- 旧生产服务、配置依赖和不可达执行代码完成清理；回滚仅通过明确发布操作实现。

**禁止以新增 Facade、接口数量、PoC 通过、默认关闭的开关、单元测试覆盖率或截图作为替代完成条件。若核心调用链尚未迁移，或者旧服务仍承载生产浏览器，则本轮任务未完成。**

## 8. 参考资料与证据边界

### 仓库（固定基线）

- [最新提交 4137362](https://github.com/xxiaoxiong/general-agent-platform/commit/41373628e36af0593813cdcfa0ddf9d7272bbdf1)
- [上一轮与当前提交差异](https://github.com/xxiaoxiong/general-agent-platform/compare/a1fe7d3497dab36ea5f2a14854444b25f223bdea...41373628e36af0593813cdcfa0ddf9d7272bbdf1)
- [Browser Session Service](https://github.com/xxiaoxiong/general-agent-platform/blob/41373628e36af0593813cdcfa0ddf9d7272bbdf1/backend/app/services/browser/session_service.py)
- [Computer Browser Adapter](https://github.com/xxiaoxiong/general-agent-platform/blob/41373628e36af0593813cdcfa0ddf9d7272bbdf1/backend/app/services/computer_runtime/browser_adapter.py)
- [Computer Runtime Facade](https://github.com/xxiaoxiong/general-agent-platform/blob/41373628e36af0593813cdcfa0ddf9d7272bbdf1/backend/app/services/computer_runtime/facade.py)
- [现有验收报告](https://github.com/xxiaoxiong/general-agent-platform/blob/41373628e36af0593813cdcfa0ddf9d7272bbdf1/docs/computer-runtime/06-acceptance-report.md)
- [现有性能报告](https://github.com/xxiaoxiong/general-agent-platform/blob/41373628e36af0593813cdcfa0ddf9d7272bbdf1/docs/computer-runtime/09-performance-matrix.md)

### 外部技术依据

- [AIO Sandbox 开源项目](https://github.com/agent-infra/sandbox)：统一浏览器、Shell、文件等计算环境及共享文件系统。
- [AIO Sandbox / aiod 文档](https://sandbox.agent-infra.com/daemon/start/introduction)：统一数据面 API；具体 API 以当前锁定镜像及 OpenAPI 契约为准，不假设最新版功能已存在于旧镜像。
- [OpenAI Agents SDK Sandbox Agents](https://openai.github.io/openai-agents-python/sandbox_agents/)：持久工作环境与 Agent 控制逻辑解耦的参考，非要求替换当前框架。
- [Playwright BrowserType Python API](https://playwright.dev/python/docs/api/class-browsertype)：CDP 与 Playwright 协议差异、持久浏览器上下文的参考。

说明：本文依据仓库提交差异、关键源文件以及仓库已有验收/部署报告形成；没有实际启动目标生产环境或独立复跑 PoC，因此不将历史报告当作本次独立验收。具体执行适配器选择、初始性能门槛、非项目临时 Computer 与多人 Profile 隔离方案为本任务提出的设计决策，实施者需验证并记录 ADR；不得因此降低“核心架构切换”的硬性要求。
