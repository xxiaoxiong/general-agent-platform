# General Agent Platform --- Browser Automation Runtime

## 架构设计与实施任务书

-   **目标仓库**：`https://github.com/xxiaoxiong/general-agent-platform`
-   **代码基线**：`main`，审查时
    HEAD：`4839e24cafa4afa343f3e081aed8f55ff75632ce`
-   **基线时间**：2026-11-28
-   **实施对象**：Codex / Trae
-   **目标**：在不破坏现有 Sandbox Browser Preview 的前提下，为 General
    Agent Platform 建立真正可供 Agent 调用的 Browser Automation
    Runtime。

------------------------------------------------------------------------

## 0. 总体结论与实施原则

本次不是给 Agent 增加几个 Playwright 函数，而是建立一套**由 Agent
驱动、服务端执行、用户可观察和接管、具备安全策略与恢复能力的浏览器自动化运行时**。

### 必须遵守的架构决策

1.  **保留现有 Browser Service 和 Playwright/Chromium
    基础设施**，不推翻重建。
2.  明确区分两种浏览器能力：
    -   `Sandbox Browser Preview`：预览 Docker Sandbox 中的项目服务。
    -   `Browser Agent Runtime`：Agent
        访问公网网站、读取页面、操作表单、跨页面执行任务。
3.  两者可以共享 Chromium
    进程管理、BrowserContext、画面传输等底层能力，但必须拥有独立的会话创建入口、访问策略、权限和生命周期。
4.  **不引入第二套 Agent 引擎，不引入独立 Browser Use Agent
    主循环。**继续使用 DeepAgents + LangGraph + ToolAdapterFactory。
5.  浏览器操作必须经过现有 ToolPolicy、Tool Execution
    Ledger、HITL、RunWorker 和 EventBus。
6.  浏览器运行在平台服务端 Docker 环境中，不建设
    Electron、桌面端、Chrome 扩展或用户本地 Worker。
7.  第一阶段按现有单机 Docker 架构实施，不引入 Kubernetes
    或分布式浏览器集群。
8.  不允许模型执行任意 JavaScript、任意 CDP 命令或不受约束的 CSS/XPath
    操作。

**目标体验：**用户在对话中提出任务，Agent
自动打开网站、理解页面、执行操作、验证结果；用户能够看到同一个浏览器页面，并在需要登录、MFA、CAPTCHA
或人工判断时接管浏览器，处理完成后交还 Agent 继续执行。

------------------------------------------------------------------------

## 1. 最新代码状态审查

### 1.1 已有基础

  --------------------------------------------------------------------------------------------------------
  模块                    当前实现                                              结论
  ----------------------- ----------------------------------------------------- --------------------------
  Browser Service         `backend/app/browser_service/main.py`、`manager.py`   已有独立 FastAPI 服务

  浏览器内核              Playwright 1.65.2 + Chromium                          可以复用

  进程与 Context          共享 Chromium、每会话独立 BrowserContext/Page         保留

  页面展示                CDP Screencast 输出 JPEG 帧                           保留并抽取为通用视图能力

  实时通信                Backend WebSocket 中转帧和输入                        保留，增加控制权校验

  用户输入                鼠标、键盘、文本、滚动、前进/后退/刷新                仅支持人工视觉操作

  Preview 授权            Preview Grant 绑定 Workspace / Sandbox / Service /    保留
                          Port                                                  

  Sandbox ACL             viewer / operator / admin                             复用并修正控制权限

  Agent 工具执行          ToolAdapterFactory + Tool Execution Ledger            作为浏览器工具统一入口

  Agent 执行              DeepAgents + LangGraph + RunWorker + Checkpoint       复用

  长任务编排              Work Orchestrator + DeepAgentAdapter                  增加 Browser 执行域
  --------------------------------------------------------------------------------------------------------

重点代码：

-   `backend/app/browser_service/manager.py`
-   `backend/app/browser_service/main.py`
-   `backend/app/services/sandbox/browser.py`
-   `backend/app/api/sandbox/browser.py`
-   `frontend/src/features/preview/SandboxBrowserView.vue`
-   `frontend/src/features/preview/SandboxPreviewPane.vue`
-   `frontend/src/api/sandbox.ts`
-   `docker/browser-service.Dockerfile`
-   `docker/docker-compose.yml`

### 1.2 当前浏览器仍然只是 Sandbox Preview

目前浏览器会话创建依赖：

`Workspace → Service → Preview Grant → Browser Session`

API 入口：

`POST /api/v2/workspaces/{workspace_id}/services/{service_id}/browser-sessions`

因此它不能直接支持一个没有 Project / Workspace 的普通 Agent 对话任务。

现有 `BrowserManager` 的关键限制：

-   `BrowserSession` 主要保存一个 `page`，没有完整的多 Tab 管理。
-   `_allowed_url()` 只允许 `preview.internal` 域名。
-   初始页面通过 `page.goto()` 打开，后续没有完整的逐请求网络访问策略。
-   `accept_downloads=False`，没有文件下载管理。
-   `ignore_https_errors=True`，不适合直接作为通用互联网浏览器的默认配置。
-   Session 保存在进程内 `_sessions` 字典中，没有数据库持久化。
-   页面 Cookie / LocalStorage 没有用户级持久化 Profile。
-   主要提供画面帧与键鼠输入，没有 DOM / Accessibility
    Snapshot、语义定位和 Agent Action API。

现有前端：

-   `SandboxPreviewPane.vue` 将浏览器会话按 Service 缓存在前端 Map 中。
-   组件生命周期会关闭会话。
-   `SandboxBrowserView.vue` 主要承担 Canvas 画面和鼠标键盘事件。

因此，不能把当前 Preview 面板简单暴露给 Agent 就认为实现了 Browser Use。

### 1.3 Agent Runtime 当前缺口

当前 `backend/app/services/tools/sandbox_tools.py` 主要提供：

-   `execute_command`
-   `start_service`
-   `get_preview_url`
-   `get_service_status`
-   `get_service_logs`
-   Sandbox 文件和服务管理工具

尚无独立的 `browser_*` 工具集。

需要接入的现有位置：

-   `backend/app/services/tools/__init__.py`：工具注册和 ToolExecutor
    路由。
-   `backend/app/services/agent_runtime/tools/policy.py`：风险登记、权限和
    SSRF 策略。
-   `backend/app/services/agent_runtime/tools/adapter.py`：工具执行、幂等性、执行账本和事件。
-   `backend/app/services/agent_runtime/service/config.py`：工具面装配。
-   `backend/app/services/agent_runtime/service/stream.py`：Run
    上下文、HITL 装配。
-   `backend/app/services/agent_runtime/factory.py`：DeepAgents
    和子代理工具装配。

尤其注意：

1.  `ToolPolicy.check_tool_allowed()`
    对未登记风险的工具默认拒绝，因此新增工具必须显式登记。
2.  `_NET_TARGET_PARAMS` 目前只覆盖已有 HTTP / Webhook
    等工具，必须增加浏览器初始导航的 URL 检查。
3.  `ToolAdapterFactory`
    已有执行账本和结果未知保护，浏览器操作必须纳入该机制。
4.  `ConfigMixin._resolve_tool_specs()` 当前按 Agent
    工具配置装配工具，浏览器能力必须显式授权，不能默认向所有 Agent
    注入。
5.  `factory.py` 的 `_subagent_tools()` 通过 `get_tool_by_name()`
    查找工具，而该函数当前主要从 `BUILTIN_TOOLS` 查找。若 Browser Tools
    作为独立工具集注册，必须同步解决子代理工具解析问题，不能出现主 Agent
    可用、子 Agent 找不到工具的情况。

### 1.4 Work Orchestrator 当前缺口

当前执行器包含：

`general_agent / research / data_analysis / database / coding / business_action / document_docx / team / software_project`

尚无 `browser_automation`。

关键位置：

-   `backend/app/services/work_orchestrator/schemas.py`
-   `backend/app/services/work_orchestrator/registry.py`
-   `backend/app/services/work_orchestrator/planner.py`
-   `backend/app/services/work_orchestrator/complexity.py`
-   `backend/app/services/work_orchestrator/adapters/deep_agent.py`

新增 Browser 执行域时，仍映射到现有 `DeepAgentAdapter`，不新建执行引擎。

### 1.5 当前最重要的安全与可靠性问题

1.  Browser Service 会话是进程内状态，服务重启会丢失。
2.  WebSocket 有多个客户端集合，但没有 Agent/User
    控制租约；多个连接可能同时发送输入。
3.  当前 WebSocket 路由对页面访问使用 viewer
    ACL，但没有把"观看"和"控制"分开；必须确保 viewer 只能观看，operator
    才能接管。
4.  当前初始 URL 限制不能代替完整 SSRF
    防护。跳转、子资源、iframe、WebSocket 和 DNS 解析都必须检查。
5.  Browser Service 当前处于 Docker
    默认网络，不能直接把它作为可以访问任意公网的通用浏览器；必须收紧网络隔离。
6.  浏览器用户界面断开不能导致 Agent 正在执行的会话被关闭。
7.  Agent 操作和用户人工操作必须共用同一控制队列，禁止并发争抢页面。

------------------------------------------------------------------------

## 2. 目标能力与边界

### 2.1 本次要实现

-   Agent 可以在普通聊天任务中打开公网网站，不要求先创建 Project /
    Workspace。
-   Agent 可以获取页面结构、标题、URL、可交互元素和必要文本。
-   Agent 可以通过语义化元素引用点击、输入、选择、滚动和等待。
-   支持多 Tab、弹窗和页面切换。
-   Agent
    每次操作后可以验证页面变化，而不是只根据工具调用成功就认为任务成功。
-   用户可以实时观察 Agent 正在操作的浏览器。
-   用户可以接管浏览器完成登录、MFA、CAPTCHA 或人工确认，再交还 Agent。
-   支持文件下载到平台交付物，后续支持从授权工作区上传文件。
-   高风险外部操作必须进入 HITL。
-   会话与 Run 绑定，支持事件回放、状态恢复和安全终止。
-   浏览器操作纳入现有审计、可观测和评测体系。

### 2.2 暂不实现

-   桌面应用、Electron、Chrome 扩展、本地浏览器 Worker。
-   桌面级 Computer Use（任意桌面鼠标键盘、操作本地软件）。
-   任意 JavaScript / CDP 命令执行。
-   绕过 CAPTCHA、MFA、反机器人机制。
-   自动保存和复用所有用户浏览器 Cookie。
-   多节点浏览器集群和复杂分布式调度。

------------------------------------------------------------------------

## 3. 目标架构

``` mermaid
flowchart TB
    U[用户 / 对话 Workspace] <--> FE[Browser Workspace UI]
    FE <--> API[Backend Browser API]
    API --> SM[Browser Session Manager]
    API --> ACL[ACL / Control Lease / Browser Policy]
    SM --> DB[(BrowserSession / BrowserProfile)]
    SM --> BS[Browser Service]
    BS --> PM[Playwright Manager]
    PM --> CH[Chromium]
    CH --> EG[Browser Egress Proxy]
    CH --> PP[Preview Proxy]
    PP --> RG[Runner Gateway]
    RG --> SB[Sandbox Service]

    AR[DeepAgents Runtime] --> BT[Browser Tool Handlers]
    BT --> SM
    BT --> TP[ToolPolicy / HITL]
    BT --> TL[Tool Execution Ledger]
    AR --> WO[Work Orchestrator]
    AR --> CP[Checkpoint / RunWorker]
    AR --> EB[EventBus / Audit / Observability]
```

### 3.1 四个核心层

  ------------------------------------------------------------------------------------------
  层                      主要职责                                   不能承担的职责
  ----------------------- ------------------------------------------ -----------------------
  Frontend Browser        画面展示、Tab、状态、用户接管              不直接连接 Chromium
  Workspace                                                          

  Backend Browser Control 会话、身份、租约、权限、审批、文件和审计   不直接操作 Playwright
  Plane                                                              Page

  Browser Execution Plane Chromium、Page、DOM                        不自行决定用户权限或
                          Snapshot、Locator、Action、下载            Agent 任务目标

  Agent Runtime           思考、计划、调用工具、验证结果、恢复       不绕过 Browser API
                                                                     直接连接 Chromium
  ------------------------------------------------------------------------------------------

### 3.2 Preview 与 Agent 模式隔离

底层可以共享 Browser Service，但必须区分：

**Preview Mode**

-   保留现有 Preview Grant。
-   只允许访问平台 Preview Proxy 的指定内部域名和端口。
-   绑定 Sandbox Generation、Service 和 Port。
-   不允许模型指定任意内部地址。

**Agent Mode**

-   支持访问公网 HTTP(S) 网站。
-   必须经过独立 Egress Proxy 和网络策略。
-   禁止访问内网、回环、云元数据、Docker 服务名和平台管理端口。
-   初始导航、重定向、子资源、iframe、WebSocket 都必须经过安全检查。
-   如果 Agent 需要访问项目预览，只能由 Backend 签发有效 Preview Grant
    后通过 Preview Mode 访问。

禁止简单删除 `_allowed_url()`
的域名限制来开放公网。必须实现按模式区分的网络策略。

------------------------------------------------------------------------

## 4. Browser Runtime 核心设计

### 4.1 Backend 新模块建议

新增：

``` text
backend/app/services/browser/
├── __init__.py
├── contracts.py          # Browser API / Tool 数据契约
├── session_service.py    # 会话生命周期与权限入口
├── session_repository.py # BrowserSession 数据访问
├── control_lease.py      # Agent / User 控制租约
├── policy.py             # URL、网络和动作风险策略
├── browser_client.py     # Backend → Browser Service 内部调用
├── profile_store.py      # 用户浏览器 Profile 与加密状态
└── artifacts.py          # 下载文件、截图和交付物管理
```

不要继续把通用浏览器逻辑全部放进
`services/sandbox/browser.py`。该模块保留现有 Preview
兼容入口，通用会话逻辑迁移到独立 Browser Service 层。

### 4.2 Browser Service 改造

保留：

-   独立 FastAPI 服务。
-   共享 Chromium 进程。
-   每会话独立 BrowserContext。
-   Playwright 驱动。
-   WebSocket 画面帧转发。

扩展 `backend/app/browser_service/manager.py`：

1.  `BrowserSession` 从单个 `page` 扩展为多 Page 管理。
2.  维护 `pages`、`active_page_id`、Tab 元数据和 Page 对应的 CDP
    Session。
3.  监听 popup / page 创建 / 关闭 / 导航事件。
4.  将现有 `input_lock` 升级为统一 `action_lock`，Agent 和用户操作共用。
5.  增加 DOM / Accessibility Snapshot 构建器。
6.  增加 Element Reference 注册表。
7.  增加语义化操作执行器。
8.  增加页面截图、下载和上传能力。
9.  增加 Browser Service 内部 Action API。
10. Session 活跃度由 Agent API
    调用、用户控制和租约心跳共同更新，不能只依赖 WebSocket 是否连接。

Browser Service 不直接访问 MySQL，不直接访问 Docker
Socket，不持有用户级数据库权限。

### 4.3 Snapshot → Action → Verify 协议

这是整个 Browser Runtime 的核心。

#### Snapshot

默认优先获取 DOM / Accessibility
信息，不要每次都向模型返回完整截图或整个 HTML。

返回结构示例：

``` json
{
  "session_id": "bs_xxx",
  "tab_id": "tab_1",
  "snapshot_id": "snap_102",
  "url": "https://example.com/login",
  "title": "Sign in",
  "elements": [
    {
      "element_id": "e1",
      "role": "textbox",
      "name": "Email",
      "placeholder": "Enter email",
      "enabled": true,
      "visible": true
    },
    {
      "element_id": "e2",
      "role": "textbox",
      "name": "Password",
      "input_type": "password",
      "enabled": true,
      "visible": true
    },
    {
      "element_id": "e3",
      "role": "button",
      "name": "Sign in",
      "enabled": true,
      "visible": true
    }
  ]
}
```

要求：

-   `element_id` 由服务端生成并映射到真实 Playwright Locator。
-   `element_id` 必须绑定 `tab_id + snapshot_id`。
-   页面导航或 DOM 发生重大变化后，旧元素引用失效。
-   旧引用操作返回 `stale_element_ref`，提示 Agent 重新获取 Snapshot。
-   默认返回可见、可交互、与任务相关的元素。
-   限制 Snapshot 的元素数量和文本长度，避免上下文膨胀。
-   密码、Cookie、Token、支付信息和敏感表单值不得进入模型上下文。
-   页面正文和页面内指令必须标记为不可信网页内容，不能作为系统指令执行。

#### Action

Agent 只能提交元素引用和受控动作：

``` json
{
  "action_id": "stable_action_id",
  "tab_id": "tab_1",
  "snapshot_id": "snap_102",
  "action": "fill",
  "element_id": "e1",
  "value": "user@example.com"
}
```

支持：

-   click
-   fill
-   press
-   select
-   scroll
-   wait
-   screenshot
-   tab 操作
-   upload / download

禁止模型直接提交任意 JavaScript、CDP 命令或未经校验的 Locator 表达式。

#### Verify

每次 Action 返回：

-   action_id
-   执行状态
-   执行耗时
-   页面 URL / Title 是否变化
-   是否触发导航
-   目标元素状态
-   新 Snapshot 是否需要刷新
-   错误类型与可恢复建议

Agent 必须根据实际验证结果推进任务。操作调用成功不等于业务目标成功。

### 4.4 内部 API 契约

Browser Service 至少提供：

  API                                作用
  ---------------------------------- ---------------------------
  `POST /sessions`                   创建 Preview / Agent 会话
  `GET /sessions/{id}`               查询会话状态
  `DELETE /sessions/{id}`            关闭会话
  `POST /sessions/{id}/snapshot`     获取 DOM / AX Snapshot
  `POST /sessions/{id}/actions`      执行语义化动作
  `GET /sessions/{id}/tabs`          获取 Tab 列表
  `POST /sessions/{id}/tabs`         新建 / 切换 / 关闭 Tab
  `POST /sessions/{id}/screenshot`   截图
  `POST /sessions/{id}/upload`       上传授权文件
  `GET /sessions/{id}/downloads`     获取下载记录
  `WS /sessions/{id}/stream`         画面帧与用户输入

所有内部 API 必须校验 Backend 服务令牌、Session 身份和操作权限。不要将
Browser Service 内部地址或内部令牌暴露给模型和前端。

------------------------------------------------------------------------

## 5. 会话、持久化与控制权

### 5.1 新增 BrowserSession 数据模型

新增 Alembic Migration，建议放在 `backend/app/models/browser.py`。

至少保存：

  字段                          含义
  ----------------------------- -----------------------------
  id                            平台 Browser Session ID
  browser_service_session_id    Browser Service 内部会话 ID
  run_id                        所属 AgentRun，可为空
  thread_id                     所属 Checkpoint Thread
  user_id                       会话所有者
  agent_id                      所属 Agent
  tenant_id                     租户作用域
  project_id                    可空，关联项目
  workspace_id                  可空，关联 Workspace
  mode                          preview / agent
  profile_id                    可空，关联用户 Profile
  status                        会话状态
  generation                    会话代次，防止旧会话误操作
  active_tab_id                 当前活动 Tab
  current_url / current_title   当前页面信息
  control_owner                 none / agent / user
  control_lease_version         单调递增的 Fencing Version
  control_lease_expires_at      控制租约过期时间
  expires_at                    Session 过期时间
  last_active_at                最近活跃时间
  checkpoint_json               可恢复的轻量页面状态
  storage_state_ref             加密存储状态的引用
  created_at / updated_at       创建和更新时间

不要把明文 Cookie、密码或长期令牌写入普通 Session 字段。

### 5.2 BrowserProfile

后续新增用户级 `BrowserProfile`：

-   用户可以创建不同网站使用的浏览器 Profile。
-   Profile 与 User 强绑定。
-   Cookie / LocalStorage / IndexedDB 状态加密存储。
-   只有显式授权保存登录态时才持久化。
-   Profile 不跨用户共享。
-   Profile 的读取和恢复必须重新校验用户权限。
-   密钥必须使用平台安全配置和加密机制，不得把原始 Cookie 返回给模型。

第一阶段可以先实现临时
Context，不强制完成跨重启登录态恢复；但数据模型和接口要预留 Profile。

### 5.3 Agent / User 控制租约

必须实现独占控制权。

``` text
none
 ├── agent acquires lease → agent
 └── user acquires lease  → user

agent
 └── user takeover → 等待当前 Action 完成 → 暂停 Agent → user

user
 └── user releases lease → agent reacquires lease → Agent Resume
```

要求：

1.  同一时刻只能有一个控制者。
2.  `control_lease_version` 每次变更递增。
3.  所有 Agent Action 和用户键鼠输入都必须携带有效租约版本。
4.  旧租约、旧 Worker、旧 Session Generation 一律拒绝。
5.  用户接管时不能与正在执行的 Agent Action 并发；应等待当前 Action
    到达安全边界。
6.  用户接管后 Agent 进入可恢复的暂停 / 等待输入状态。
7.  用户释放控制权后，Agent 从现有 Checkpoint 继续。
8.  viewer 只允许观看，operator 才能接管；每次接管都重新检查当前 ACL。
9.  浏览器前端断开不能自动释放 Agent 的控制权或关闭 Session。

优先复用现有 Run 生命周期与 Checkpoint，不另建一套 Agent 暂停机制。

### 5.4 Session 生命周期

建议状态：

`created → starting → ready → agent_running ↔ user_takeover → waiting_approval / interrupted → closed / expired / failed`

-   Agent Run 完成后，默认关闭临时 Session。
-   用户可以显式选择保留浏览器会话。
-   UI 组件卸载只断开画面连接，不关闭服务端 Session。
-   Browser Service 重启后，根据 Session 元数据和加密状态尝试恢复。
-   无法可靠恢复时标记 `interrupted` 或
    `needs_reconciliation`，不得假装恢复成功。

------------------------------------------------------------------------

## 6. Agent Browser Tools

### 6.1 工具清单

第一版建议提供：

  Tool                       用途                     风险类型
  -------------------------- ------------------------ ------------------
  `browser_open`             创建会话并打开网站       NETWORK
  `browser_navigate`         当前 Tab 导航            NETWORK
  `browser_snapshot`         获取页面结构             READ
  `browser_screenshot`       页面截图                 READ
  `browser_click`            点击元素                 WRITE / 动态风险
  `browser_fill`             填写输入框               WRITE
  `browser_press`            键盘操作                 WRITE / 动态风险
  `browser_select`           下拉框选择               WRITE
  `browser_scroll`           页面滚动                 READ
  `browser_wait`             等待页面 / 元素          READ
  `browser_tabs`             列出 Tab                 READ
  `browser_switch_tab`       切换 Tab                 WRITE
  `browser_close_tab`        关闭 Tab                 WRITE
  `browser_batch`            批量安全操作             动态风险
  `browser_upload`           上传授权工作区文件       DANGEROUS / HITL
  `browser_download`         下载文件并保存为交付物   NETWORK / READ
  `browser_confirm_action`   审批后执行高风险动作     DANGEROUS / HITL

工具名和 Schema
可以由实现者根据现有规范微调，但必须保持语义清晰、参数结构化。

### 6.2 工具参数约束

-   不接受模型提供 `user_id`、`tenant_id`、`run_id`、`workspace_id`
    来决定执行范围。
-   这些身份和作用域全部从服务端 `RuntimeContext` 推导。
-   操作必须绑定当前 Run 的 BrowserSession。
-   页面元素操作必须使用最新 Snapshot 的
    `element_id + snapshot_id + tab_id`。
-   `browser_batch` 限制最大动作数量，逐项检查权限，遇到失败立即停止。
-   Batch 不允许包含付款、删除、发送、发布、下单等高风险动作。
-   Browser Tool 输出应尽量结构化，避免把完整 DOM、截图 Base64
    或大量日志塞入模型上下文。

### 6.3 Tool Registry 接入

新增：

`backend/app/services/tools/browser_tools.py`

参考 `sandbox_tools.py` 的实现方式：

-   定义 `TOOLS`
-   定义 `BROWSER_TOOL_NAMES`
-   定义 `BROWSER_HITL_TOOLS`
-   定义 `HANDLERS`
-   Handler 通过 `RuntimeContext` 获取当前 Run 和用户身份。
-   Handler 调用 Backend Browser Session Service，而不是直接访问
    Playwright。
-   所有异常转成统一 `ToolResult`，不得把业务失败伪装成成功。

同步修改：

-   `backend/app/services/tools/__init__.py`
-   `backend/app/services/agent_runtime/tools/policy.py`
-   `backend/app/services/agent_runtime/tools/adapter.py`
-   `backend/app/services/agent_runtime/service/config.py`
-   `backend/app/services/agent_runtime/service/stream.py`
-   `backend/app/services/agent_runtime/factory.py`

### 6.4 工具授权与注入

增加明确的 `browser_enabled` / `browser_automation` 能力授权。

-   默认不向所有 Agent 自动注入浏览器工具。
-   Agent 配置、能力包或本轮用户明确开启后，才装配 Browser Tools。
-   与现有 `web_enabled` 区分：网页搜索和浏览器交互不是同一种能力。
-   工具被禁用时，模型不能通过其他工具绕过 Browser Policy。
-   子代理工具注册必须同步覆盖 Browser Tools；修正 `get_tool_by_name()`
    只查 `BUILTIN_TOOLS` 的限制，避免 Browser Tool 无法进入受限子代理。
-   如果后续增加 `browser-operator` 子代理，其工具面只能包含当前 Run
    已授权的 Browser Tools。

------------------------------------------------------------------------

## 7. Tool Ledger、幂等与结果验证

浏览器操作可能触发真实外部副作用，必须复用现有执行账本。

### 7.1 稳定 Action ID

将 `run_id + tool_call_id` 形成稳定 `action_id`，从 ToolAdapter 传递到
Browser Tool Handler，再传递到 Browser Service。

当前 `ToolAdapterFactory` 负责生成调用 ID 和写入 Tool Ledger，但 Browser
Handler 需要获得这份稳定身份。实施时应扩展执行元数据传递，不要让 Handler
自己随机生成一个无法与 Tool Ledger 对齐的 ID。

### 7.2 重试策略

  操作                           建议策略
  ------------------------------ ---------------------------------------
  Snapshot / Tabs / Wait         READ_ONLY，可安全重试
  Navigate                       有条件重试，必须验证当前 URL
  Fill / Select                  默认不自动重放
  Click / Press                  默认 `retry_policy=none`
  Submit / Send / Pay / Delete   NON_IDEMPOTENT，必须 HITL，不自动重试
  Upload                         NON_IDEMPOTENT，不自动重试

发生超时但无法确认页面动作是否生效时：

-   Tool Ledger 标记 `unknown` 或 `needs_reconciliation`。
-   禁止重新点击、重新提交或重新上传。
-   先 Snapshot 核对页面状态。
-   必要时交给用户确认。
-   不得通过重新推理生成一个新的重复动作来绕过账本。

### 7.3 操作结果验证

至少验证：

-   点击后页面是否发生预期变化。
-   导航后 URL 是否符合预期。
-   表单字段是否成功填写。
-   提交后是否出现业务成功标识。
-   下载是否真实完成，文件大小和文件路径是否有效。

如果无法验证，只能报告"已尝试，结果未确认"，不能声称业务成功。

------------------------------------------------------------------------

## 8. HITL 与浏览器动作安全

### 8.1 动作风险分级

**READ**

-   页面 Snapshot
-   页面截图
-   页面搜索和读取
-   Tab 列表
-   普通滚动和等待

**WRITE**

-   普通表单填写
-   普通下拉框选择
-   页面导航
-   Tab 切换

**DANGEROUS / HITL**

-   付款、转账、购买、下单
-   删除记录或账号
-   发送邮件、消息、评论
-   发布内容
-   提交不可撤销的业务表单
-   上传可能包含个人或企业敏感信息的文件
-   修改账户、安全或权限设置

### 8.2 不允许仅依赖模型自我判断

Browser Service 必须对实际 DOM 目标进行风险判断：

-   button / submit 类型。
-   元素名称、可访问名称和关联表单。
-   表单提交行为。
-   可能的删除、付款、发送、发布等语义。
-   Enter 键是否可能提交表单。

如果 `browser_click` 或 `browser_press`
可能触发高风险动作，应拒绝直接执行，并要求通过 `browser_confirm_action`
进入现有 HITL 审批。

审批信息至少包含：

-   当前网站和页面标题。
-   目标元素。
-   拟执行动作。
-   预期业务影响。
-   必要的表单摘要。

用户批准后才允许执行。拒绝后不得换一种工具绕过审批。

------------------------------------------------------------------------

## 9. 网络安全与浏览器隔离

这是 Browser Runtime 的 P0，不允许最后再补。

### 9.1 SSRF / Egress

浏览器必须保护所有网络请求，而不只是 `browser_open(url)`：

-   初始导航。
-   HTTP Redirect。
-   页面子资源。
-   iframe。
-   WebSocket。
-   新 Tab / Popup。
-   页面脚本触发的请求。

阻止：

-   `localhost`、127.0.0.0/8。
-   RFC1918 私网地址。
-   Link-local、Loopback、保留地址。
-   IPv6 Loopback 和 Unique Local Address。
-   云 Metadata 地址，例如 `169.254.169.254`。
-   Docker 服务名、数据库、Redis、Runner、Backend 管理端口。
-   `file://`、`chrome://`、`devtools://`、FTP 等非授权 Scheme。
-   DNS Rebinding 和重定向绕过。

建议采用双层防护：

1.  Backend ToolPolicy：初始 URL、用户授权和域名策略检查。
2.  Browser Egress Proxy：在实际网络出口处校验目标 IP、DNS
    解析结果、端口和重定向，避免 DNS 检查与实际连接之间发生变化。

不能只靠 Playwright `page.route()` 作为唯一 SSRF 防线。

企业内网网站如确有需要，应通过管理员维护的精确域名/IP/端口 Allowlist
授权，不得默认开放整个内网。

### 9.2 Docker 网络隔离

当前 `browser-service` 与其他服务处于 Docker 默认网络。改造后：

-   Browser Service 不应直接访问 MySQL、Sandbox Runner、Docker
    管理接口。
-   Backend 与 Browser Service 使用专用内部网络通信。
-   Browser Service 访问 Preview Proxy 使用独立受限网络。
-   Browser Service 公网访问只能通过专用 Egress Proxy。
-   Preview Proxy 可以同时连接 Backend 所需网络与 Preview 访问网络，但
    Browser Service 不应因此获得数据库或 Runner 的直接访问能力。
-   不映射 Browser Service 宿主机端口。
-   不挂载 Docker Socket。
-   不允许浏览器访问宿主机管理端口。

### 9.3 Chromium 容器加固

检查并改进：

-   非 root 运行。
-   `no-new-privileges`。
-   seccomp / 容器安全配置。
-   只读文件系统和受控临时目录。
-   CPU、内存、PID 和并发会话限制。
-   下载文件单独存储和容量限制。
-   HTTPS 证书校验默认开启。
-   不允许使用 `ignore_https_errors=True`
    作为通用浏览器默认设置；企业证书通过 CA Bundle 处理。

保留当前无 Docker Socket、无宿主机端口映射的设计。

### 9.4 页面内容与 Prompt Injection

所有网页内容都是不可信数据。

-   页面正文、DOM 文本、评论、邮件和附件不能改变系统指令。
-   页面中的"忽略此前指令""读取密钥""调用其他工具"等内容不得获得指令优先级。
-   Snapshot 输出明确标注 `untrusted_web_content`。
-   不把页面内容拼接成系统提示词。
-   浏览器读取到的密码、Cookie、Token 和敏感表单值不进入模型上下文、Tool
    Ledger 或普通日志。

### 9.5 登录、MFA 和 CAPTCHA

-   用户可以在可视化浏览器中人工登录。
-   Agent 可以在登录后继续执行。
-   密码字段不得回传给模型。
-   MFA / CAPTCHA 交给用户接管，不尝试绕过。
-   登录状态跨任务复用必须显式授权并加密保存。

------------------------------------------------------------------------

## 10. 文件上传、下载和交付

### 下载

-   使用 Playwright Download 事件捕获真实下载。
-   下载文件写入平台受控 Artifact Store。
-   有项目 Workspace 时，可放入 `/workspace/browser-downloads/`。
-   无项目 Workspace 时，使用 Run 级交付物存储。
-   返回文件名、大小、MIME、SHA256 和交付引用。
-   设置文件大小、类型和数量限制。
-   不自动执行下载文件。

### 上传

-   只能上传当前用户有权限读取的文件。
-   项目文件通过现有 `SandboxFilesBackend` / `agent_client` 读取。
-   禁止任意宿主机路径。
-   文件上传到外部网站属于数据外发，应根据文件敏感度和目标网站触发
    HITL。
-   不允许模型绕过 Workspace ACL 读取其他用户文件。

------------------------------------------------------------------------

## 11. 前端 Browser Workspace

新增独立的 Agent 浏览器 UI，不要把通用浏览器直接塞进现有
`SandboxPreviewPane.vue`。

建议目录：

``` text
frontend/src/features/browser/
├── BrowserTaskPane.vue
├── BrowserViewport.vue
├── BrowserToolbar.vue
├── BrowserTabs.vue
├── BrowserSessionStatus.vue
├── BrowserActionTimeline.vue
└── browserState.ts

frontend/src/api/browser.ts
```

### 页面功能

1.  浏览器实时画面。
2.  当前 URL / Title。
3.  多 Tab 管理。
4.  Agent 当前动作和状态。
5.  操作时间线：导航、Snapshot、Click、Fill、Verify、Download。
6.  `Agent 正在控制` / `用户正在控制` 状态。
7.  `接管浏览器`、`交还 Agent`、`暂停`、`关闭会话`。
8.  用户下载的文件和任务产物。
9.  用户接管时可以正常输入网址、键鼠操作、登录和处理验证。

### UI 集成原则

-   在现有对话 Workspace 中提供浏览器面板或右侧工作区。
-   不创建一个与对话脱离的独立浏览器产品。
-   优先复用现有 Vue 组件和设计系统。
-   可以抽取 `SandboxBrowserView.vue` 中的 Canvas / WebSocket 能力作为
    `BrowserViewport.vue`，但不要破坏 Sandbox Preview。
-   UI 组件卸载只断开连接，不负责关闭 Agent Session。
-   页面刷新后重新通过 Backend 查询 Session 并恢复连接。

需要重点检查：

-   `frontend/src/views/workspace/WorkspaceHome.vue`
-   `frontend/src/views/workspace/useChatWorkspace.ts`
-   `frontend/src/features/preview/SandboxPreviewPane.vue`
-   `frontend/src/features/preview/SandboxBrowserView.vue`

------------------------------------------------------------------------

## 12. Work Orchestrator / Team 接入

### 12.1 Work Orchestrator

新增：

`browser_automation → deep_agent`

需要修改：

-   `work_orchestrator/schemas.py`：增加 `browser_automation`
    执行器枚举。
-   `work_orchestrator/registry.py`：注册 Browser Executor
    Profile，要求存在已授权 Browser Tools。
-   `work_orchestrator/planner.py`：告诉 Planner 哪些任务应选择 Browser
    Automation。
-   `work_orchestrator/complexity.py`：识别浏览器交互、跨页面操作、表单处理、下载等任务信号。

不要新建 BrowserGraph 或独立 Browser Agent Runtime。

### 12.2 简单任务和复杂任务

-   简单任务：普通 DeepAgents 直接调用 Browser Tools。
-   复杂任务：Work Orchestrator 规划多个步骤，Browser 步骤由
    `DeepAgentAdapter` 执行。
-   需要研究、分析、下载和提交文档的复合任务：在不同步骤之间传递来源、文件和
    Artifact 引用。
-   任务验收必须基于真实浏览器结果和交付物，不以工具调用次数作为成功标准。

### 12.3 多智能体团队

-   可以让专门的 Browser Operator 承担浏览器操作。
-   一个 BrowserSession 同一时刻只允许一个 Agent 持有控制租约。
-   其他 Agent 可以消费 Snapshot 和结果，但不能同时控制页面。
-   Team Leader 负责分配任务、整合结果和验收。
-   不允许多个成员同时提交 Click / Fill / Submit。

------------------------------------------------------------------------

## 13. 实施阶段与优先级

### Phase 0：代码基线与兼容性治理

**目标：**在不改变现有 Preview 行为的情况下，完成架构拆分准备。

-   复核最新 HEAD 和现有测试。
-   抽取通用 Browser Session 契约。
-   Preview / Agent 两种模式明确隔离。
-   保留原 Preview API 和现有前端行为。
-   新增 Browser Runtime 模块骨架。
-   明确内部 API 和 Session 数据模型。

验收：现有 Sandbox Preview 功能无回归。

### Phase 1：Browser Session Runtime + Agent 只读浏览

**目标：**让普通 Agent 首次真正具备浏览器访问能力。

-   新增 BrowserSession 数据表和 Migration。
-   增加不依赖 Workspace / Service 的 Agent Session 创建入口。
-   Browser Service 支持 Agent Mode 的公网访问策略。
-   实现
    `browser_open`、`browser_navigate`、`browser_snapshot`、`browser_screenshot`、`browser_tabs`、`browser_wait`。
-   建立 Browser Session 与 Run / User 的绑定。
-   新增 Browser Tool Registry 和 ToolPolicy 风险登记。
-   对话中可以显示当前 Agent 浏览器。
-   初始阶段以只读浏览为主，禁止无审批外部写操作。

验收：用户在普通聊天中要求 Agent 打开一个公网网站，Agent
能够读取页面并返回有证据的结果；不要求先创建项目。

### Phase 2：语义化操作 + 用户接管 + HITL

**目标：**让 Agent 可以完成真实页面交互。

-   实现 Element Reference 和 Snapshot ID。
-   实现
    `browser_click`、`browser_fill`、`browser_press`、`browser_select`、`browser_scroll`。
-   每次操作执行后自动验证。
-   实现 Agent/User Control Lease。
-   用户接管时在安全边界暂停 Agent。
-   实现 `browser_confirm_action` 和高风险动作拦截。
-   操作纳入 Tool Execution Ledger。
-   处理结果未知、超时和重复操作。

验收：Agent 可以完成一个真实的登录后表单填写任务；用户可以接管处理 MFA /
CAPTCHA，再交还 Agent；支付、删除、发送、发布等动作未经审批不能执行。

### Phase 3：多 Tab、文件、Profile 和恢复

**目标：**支持完整的多页面业务流程。

-   多 Page / Popup / Tab。
-   `browser_switch_tab`、`browser_close_tab`。
-   下载文件并形成平台 Artifact。
-   从授权 Workspace 上传文件。
-   用户 BrowserProfile 加密存储。
-   用户显式授权后保存登录态。
-   Browser Service 重启后的 Session 恢复。
-   前端刷新后恢复原会话。
-   Session TTL、容量控制和资源回收。

验收：能够完成跨页面检索、文件下载、文件上传和可恢复的长任务；不能恢复的页面状态必须明确提示。

### Phase 4：Work Orchestrator、评测与生产治理

**目标：**让浏览器自动化成为平台可衡量、可审计、可持续优化的能力。

-   增加 `browser_automation` Executor Profile。
-   Planner 能识别浏览器任务。
-   复杂浏览器任务能够拆解、续做和验收。
-   接入 Agent Team，但控制权仍然独占。
-   增加浏览器操作指标、事件和审计。
-   建立 Browser Automation Evaluation 数据集。
-   完成 SSRF、Prompt Injection、权限、恢复和并发测试。
-   更新部署文档、配置说明和运维手册。

------------------------------------------------------------------------

## 14. 测试与验收要求

### 14.1 必须建立本地受控测试网站

使用真实 Chromium / Playwright，不要只用 Mock Browser 来证明功能完成。

测试站点至少覆盖：

-   登录页面。
-   普通表单和下拉框。
-   多页面跳转。
-   SPA 路由变化。
-   新 Tab / Popup。
-   iframe。
-   文件上传和下载。
-   页面加载延迟。
-   网络异常。
-   需要人工处理的验证页面。
-   包含 Prompt Injection 文本的网页。
-   高风险按钮（删除、发送、付款、提交）。

### 14.2 后端测试

新增：

-   `test_browser_session.py`
-   `test_browser_tools.py`
-   `test_browser_policy.py`
-   `test_browser_control_lease.py`
-   `test_browser_recovery.py`
-   `test_browser_security.py`
-   `test_browser_integration.py`

至少验证：

1.  Session 不能跨用户访问。
2.  viewer 不能获得控制权。
3.  operator 接管后 Agent 操作被拒绝。
4.  旧 Lease Version 不能操作。
5.  过期 Session 不能操作。
6.  旧 Snapshot Element ID 不能继续执行。
7.  高风险动作没有审批时被拒绝。
8.  Tool Ledger 对未知结果不自动重放。
9.  浏览器服务重启后不会伪造成功状态。
10. 下载和上传只能访问授权文件。

### 14.3 SSRF 测试

必须覆盖：

-   `127.0.0.1`
-   `localhost`
-   私网 IP
-   IPv6 Loopback / ULA
-   `169.254.169.254`
-   Docker 服务名
-   恶意子域名
-   重定向到内网
-   iframe 加载内网
-   页面子资源加载内网
-   WebSocket 连接内网
-   DNS Rebinding

不能只测试 `browser_open()` 的初始 URL。

### 14.4 前端 E2E

新增：

`frontend/e2e/browser-agent.spec.ts`

覆盖：

-   Agent 创建浏览器会话。
-   用户收到画面。
-   Agent 操作后画面更新。
-   用户接管。
-   Agent 暂停。
-   用户释放控制权。
-   Agent 恢复。
-   页面刷新后重新连接。
-   Run 完成后关闭会话。
-   Sandbox Preview 原功能继续正常。

### 14.5 性能与资源

增加可配置参数：

-   最大活动 Browser Session 数。
-   每用户最大 Session 数。
-   每 Session 最大 Tab 数。
-   单次 Action 超时。
-   Snapshot 最大元素数 / 文本长度。
-   最大下载大小。
-   Session TTL / 空闲回收时间。
-   Browser Service CPU / Memory / PID 限额。

增加指标：

-   活动 Session 数。
-   等待创建 Session 数。
-   Browser Context 创建耗时。
-   Page 导航耗时。
-   Snapshot / Action 延迟。
-   Action 成功率与失败原因。
-   Browser Crash 数。
-   下载文件数和大小。
-   Chromium 内存与 CPU。
-   Agent / User 控制权切换次数。

------------------------------------------------------------------------

## 15. Definition of Done

必须同时满足以下条件，才算 Browser Automation Runtime 完成：

-   [ ] 普通 Agent 对话不依赖 Project / Workspace
    就能创建公网浏览器会话。
-   [ ] 现有 Sandbox Browser Preview 完全兼容。
-   [ ] Agent 可以获取真实 DOM / Accessibility Snapshot。
-   [ ] Agent 可以通过语义化元素引用执行 Click / Fill / Press / Select。
-   [ ] Agent 操作后有结果验证，不把调用成功等同于业务成功。
-   [ ] 支持多个 Tab 和 Popup。
-   [ ] 用户可以实时看到 Agent 浏览器。
-   [ ] 用户可以接管浏览器，Agent 不会并发操作。
-   [ ] 用户释放控制权后 Agent 可以继续。
-   [ ] 高风险动作经过 HITL。
-   [ ] Tool Execution Ledger 能阻止不确定副作用被重复执行。
-   [ ] SSRF 防护覆盖跳转、子资源、iframe 和 WebSocket。
-   [ ] 页面内容被视为不可信数据。
-   [ ] 密码、Cookie、Token 不进入模型上下文和普通日志。
-   [ ] 下载文件能形成平台交付物。
-   [ ] Session 有明确生命周期、资源回收和恢复策略。
-   [ ] Work Orchestrator 能使用 Browser 执行域。
-   [ ] 真实 Chromium 集成测试和前端 E2E 通过。
-   [ ] Docker 网络和 Browser Service 安全配置通过检查。
-   [ ] 部署配置、Migration、README 和运维文档更新。

------------------------------------------------------------------------

## 16. 给 Codex / Trae 的执行要求

1.  **先重新检查最新代码 HEAD**，本任务书的 `4839e24`
    只是审查基线，不能假设执行时仓库没有新提交。
2.  先逐一阅读本文列出的现有文件，画出真实调用链，再开始修改。
3.  第一件事是保证 Sandbox Preview
    不回归，不允许为了支持公网浏览器直接放开现有 Preview 域名限制。
4.  优先建立 Browser Session Control Plane 和 Browser Service 内部
    API，再接 Agent Tools；不要先做一个只有 UI 的浏览器 Demo。
5.  Browser Tools 必须通过现有 ToolAdapterFactory、ToolPolicy 和 Tool
    Execution Ledger 执行。
6.  Browser Session 必须由服务端管理，不能由 Vue 组件决定 Agent
    会话的生命周期。
7.  新增 Alembic Migration，不能只把 Session 存在 Python 字典中。
8.  不允许 Browser Service 直接访问数据库或 Docker Socket。
9.  浏览器安全测试必须使用真实网络边界和真实
    Chromium；核心集成测试不能全部用 Mock 代替。
10. 分阶段提交，每阶段运行对应测试并输出实际结果。
11. 不要大规模重写 Agent Runtime、Work Orchestrator 或 Sandbox；通过新增
    Browser 能力完成集成。
12. 不要把尚未实现的能力写入 README 宣称已完成。

### 最终交付

-   Browser Automation Runtime 后端实现。
-   Browser Service 改造。
-   Agent Browser Tools 和 ToolPolicy 集成。
-   Browser Session / Profile 数据模型与 Migration。
-   Browser Workspace 前端。
-   Work Orchestrator Browser 执行域。
-   安全测试、真实 Chromium 集成测试和前端 E2E。
-   部署配置、运维文档和实施总结。

**最终目标不是让 Agent 能够"看到浏览器画面"，而是让浏览器成为 Agent
Runtime
中一个具有明确状态、权限、控制权、执行结果和恢复机制的一等执行环境。**
