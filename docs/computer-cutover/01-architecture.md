# 01 目标架构与实现

## 1. 运行时拓扑

```mermaid
flowchart TB
    UI[Vue BrowserTaskPane] --> API[Backend Browser API / WS]
    AGENT[DeepAgents / Work Orchestrator] --> TOOLS[Browser Tools / Sandbox Tools]
    API --> ROUTER[Browser Data-plane Router]
    TOOLS --> ROUTER
    ROUTER --> GW[Runner Gateway]
    GW -->|固定容器 IP + 派生令牌| BS[容器内 browser_service :9300]
    GW -->|固定容器 IP + 派生令牌| AG[workspace-agent :19999]
    GW -->|固定容器 IP + API Key| AIO[AIO Daemon :8080]
    subgraph C[Workspace Computer 容器（internal 网络）]
        BS --> CDP[CDP 127.0.0.1:9222]
        CDP --> CHR[AIO Chromium]
        BS --> WS[/workspace]
        AG --> WS
        AIO --> CHR
        AIO --> WS
        BS -->|HTTP(S)_PROXY| EG[sandbox-runner Egress Proxy :9310]
    end
    WS[(项目 Volume)] --- C
    EG --> NET[(公网 / 受控目的地)]
```

## 2. 关键实现

### 2.1 浏览器数据面

- `backend/app/browser_service/manager.py` 新增 CDP 模式：`COMPUTER_BROWSER_CDP_URL` 非空时
  `playwright.chromium.connect_over_cdp()`，不再自行 `launch()`。
- 容器镜像 `docker/computer.Dockerfile` 安装 `playwright==1.65.2`（仅驱动，不下载浏览器），
  复制 `browser_service` 并通过 `docker/sandbox/computer/browser_service_run.py` 启动在 `0.0.0.0:9300`。
- `docker/sandbox/computer/entrypoint.py` 在 Computer 模式下启动浏览器服务，再执行 AIO 原始入口；
  SIGTERM 同时终止两个子进程。
- 浏览器服务令牌按 `sandbox_id + generation` 从 `SANDBOX_RUNNER_TOKEN` 派生：
  `runtime.browser_service_token()`；Runner Gateway 转发时注入，前端与模型不可见。
- 帧流可观测性：`_frame_pump` 在二进制 JPEG 前发送
  `{"type":"frame","captured_at_ms":...,"sent_at_ms":...}`；旧前端忽略该消息，
  前端探针按“最新二进制帧 ↔ 最近元数据”计算采集→绘制帧龄（E12）。
- 有界队列与背压：Agent 浏览器与项目预览两条 Backend WS 中继都只保留**最新一帧**，
  上游读循环不被慢客户端阻塞；帧被替换时旧帧与旧元数据直接丢弃，控制消息与
  二进制帧共用发送锁，避免并发写同一 ASGI WebSocket（P4）。
- 自适应码率/分辨率：前端每 2 s 上报真实绘制 fps 与平均帧龄；BrowserService 按
  **最差观看端**降级（5 档：默认画质 → 质量×0.85/分辨率×0.8 → ×0.7/0.6 →
  ×0.55/0.4 → ×0.4/0.27，JPEG 下限 25、比例下限 0.3），持续 10 s 良好后
  才升一档，阈值带滞回，避免弱网下“越看越落后”（P4）。`stream_stats` 属于
  观看质量遥测，不触发用户接管、不要求控制租约。

### 2.2 Backend 路由

- `browser_client.browser_available()`：Computer 模式只要求 Runner 控制地址与令牌，不再依赖
  `BROWSER_SERVICE_URL`。
- `browser_client._endpoint()`：按 BrowserSession 的 `sandbox_id` 组装
  `{RUNNER}/gateway/sandboxes/{id}/browser{path}`；会话未绑定 Computer 时返回明确错误，
  **不会静默回退旧服务**。
- Browser WS：`api/browser/__init__.py` 按同一规则连接 Runner Gateway 的
  `/gateway/sandboxes/{id}/browser/sessions/{sid}/stream`。
- `session_service.create_session()` 在只给 `project_id` 时解析对应 Workspace 并绑定最新
  **未删除** Sandbox Generation。
- 项目服务预览浏览器 API（`/api/v2/workspaces/{id}/services/{sid}/browser-sessions`）
  同样切到 Computer：会话 token 携带 `sandbox_id`，上游为 Runner Gateway
  `/gateway/sandboxes/{id}/browser`；不再使用全局 `browser-service`。
- 全局 browser-service 客户端分支、`BROWSER_SERVICE_URL/TOKEN` 配置、独立启动入口
  与旧 `browser-service.Dockerfile` 已删除；容器内 `browser_service` 仅作为
  Computer 数据面适配器保留。
- Backend 本机 Chromium 启动回退已删除：未配置 `COMPUTER_BROWSER_CDP_URL` 时
  `browser_service/manager.py` 直接抛 `BrowserDisabledError`，拒绝在 Backend 宿主
  启动浏览器；BrowserSession 未绑定 Computer 同样返回明确错误。
- Chromium 崩溃/重启后 Browser Service 的 `get(session_id)` 会检查 Browser 连接与
  Page 存活，旧 Context 返回 404；Backend 标记会话 `interrupted`，`browser_open`
  经 `recover_session` 重建 Context；恢复前重新解析最新 Sandbox/Generation，
  避免向已删除的旧容器发请求。

### 2.3 同容器项目服务

- `_preview_target()` 在 Computer 模式返回 `http://127.0.0.1:{service.port}{path}`，
  `mode="local"`，并携带 `allowed_origins=[origin]`。
- 浏览器服务 `local` 模式只允许：
  - `127.0.0.1 / localhost / ::1`；
  - Origin 精确命中 Backend 授权；
  - 端口不在控制面黑名单（8080 aiod、9222 CDP、9300 自动化、9310 出口代理、
    8100 MCP、19991/8091/8092/8200/8888/19999）。
- 这样 Agent 浏览器与项目服务位于同一容器回环，不再经 Preview Proxy 绕出。

### 2.4 网络边界与统一出口

- Runner `_ensure_network()` 在启用统一出口代理时把 Sandbox 网络设为 Docker
  `internal=true`；容器没有宿主/平台/公网直连路由。
- Runner 进程内启动 `EgressProxy`（`0.0.0.0:9310`），并以别名
  `gap-egress-proxy` 加入每个 Sandbox 网络；代理复用 Browser EgressPolicy：
  重新解析 DNS、校验 IP/端口/域名，连接已校验 IP。
- Runner 重启后 `attach_managed_networks()` 会校验每个 Sandbox 网络的
  `gap-egress-proxy` 别名；缺失时断开重连以刷新 Endpoint Aliases，
  避免恢复网络后 Shell/浏览器无法解析出口代理。
  回归：`test_runner_reattach_restores_egress_proxy_alias`。
- 容器注入 `HTTP_PROXY/HTTPS_PROXY/COMPUTER_EGRESS_PROXY_URL` 与
  `NO_PROXY=127.0.0.1,localhost,::1,0.0.0.0`；项目服务与 AIO 回环不经代理。
- 浏览器 Agent 模式直接使用该外部代理；local/preview 模式不使用代理。
- 生产配置拒绝 `SANDBOX_EGRESS_PROXY_ENABLED=false`（egress 策略时）。

### 2.5 桌面 / 终端

- `computer-browser v2` 声明 `desktop/vnc/computer_use`，AIO 自带 Xvnc/noVNC 与
  Openbox 在默认模板中可用。
- 终端/桌面 iframe 统一经 Backend `/api/v2/computer/workspaces/{id}/gateway/{purpose}`
  + 访问票据；purpose 只允许 `terminal` / `desktop` 对应 AIO 路径前缀。
- 前端 Nginx 增加 Computer Gateway 专用 location，显式转发 WebSocket Upgrade；
  修复了终端页面显示“Connection lost. Attempting to reconnect”的问题。

### 2.6 文件闭环

- 下载：CDP 下载直接落 `/workspace/browser-downloads/{session}/`，记录包含
  `workspace_path`；Backend `browser_download` 只登记 `BrowserDownload.storage_path`，
  不再把字节搬到 Backend。
- 上传：Backend 只发送 `/workspace/{relative}`；容器内浏览器服务校验路径后直接
  `set_input_files`，不再 Base64 往返。
- 会话关闭时保留 Workspace 内下载文件（用户交付物），只回收临时上传副本。

### 2.7 用户工作台

- `BrowserTaskPane` 统一为 Computer 工作台页签：浏览器 / 电脑 / 终端 / 桌面 / 服务 / 文件。
- 浏览器页签使用 Computer 内 Chromium 的 CDP screencast；页面显示首帧、帧率与
  帧龄（采集时间元数据），电脑页签展示同一
  workspace/computer/generation 的状态与租约；终端/桌面使用 Computer Gateway 票据；
  服务页签读取真实 WorkspaceService；文件页签切到同一 `/workspace` 文件面板。
- 头部显示 `Computer #{sandbox_id} · g{generation}`，用户可直接核对页面所属 Computer。

### 2.8 生命周期与资源

- `latest_sandbox()` 排除 `desired_state=deleted`，避免已删除代际覆盖当前环境。
- 新增 `computer` 资源档：2 CPU / 4 GiB / 2048 PIDs / 10 GiB，浏览器模板未显式选档时自动使用；
  低于 1024 PIDs 的档位会被明确拒绝。
- 存量 Volume 升级：Runner 在 `_provision()` 前运行一次性 root 辅助容器
  `chown -R 1000:1000 /workspace [profile_mount]`；无网络、只读 rootfs、
  CapDrop=ALL + CapAdd=CHOWN/DAC_OVERRIDE/FOWNER、非 privileged，完成后删除。
- Compose 默认删除 `browser-service`、`browser_api`、`browser_preview` 与
  `BROWSER_SERVICE_URL`；`COMPUTER_RUNTIME_ENABLED` 默认 true，生产配置校验拒绝关闭。
- `workspace-basic` 模板播种为 `enabled=false`；默认 Computer 模板升级为
  `computer-browser v2`（含 desktop/vnc/computer_use）。
- Browser Profile Volume 跨 Generation 复用时，entrypoint 启动前清理旧容器的
  Chromium `SingletonLock/SingletonCookie/SingletonSocket`（同一 Profile 卷同一时刻
  只允许一个 Computer 容器）。
- 服务代际重绑：`service_manager._bind_current_sandbox()` 在 stop/restart 时按
  Workspace 最新 ready Sandbox 解析并回写 `workspace_services.sandbox_id`；
  新代际容器没有旧进程时 restart 回退为按注册命令首次启动，避免“服务不存在”。
- 空闲回收：`idle_reclaim()` 除活动 Agent Run 外，还检查活动 BrowserSession 与
  未过期 ComputerAccessTicket；用户无 Run 观察/接管浏览器或保持终端/桌面页时
  不会被误停（2.2.1 修复）。
- 项目归属标识：新建 Sandbox 容器名使用 `general-agent-platform-sbx-{id}-g{gen}`，
  Sandbox 容器/卷/网络标签包含 `platform.product=general-agent-platform`；
  旧 `gap-sbx-*` 容器保留到下次重建。Registry 建议命名
  `general-agent-platform-registry` 并带同产品标签。
- P6 安全基线：Runner 注入 `sandbox_runner/seccomp.json`（保留默认允许集，
  删除默认 `clone3` ERRNO 规则并首位允许 `clone/clone3/unshare/setns`）；
  主容器 `CapDrop=["ALL"]`，浏览器模板仅 `CapAdd=["SYS_CHROOT"]`，
  `no-new-privileges:true`；Chromium 不再使用 `--no-sandbox`，zygote 处于独立
  user/PID/net namespace。

## 3. ADR 与偏离

| 决策 | 实现 | 说明 |
| --- | --- | --- |
| ADR-01 同一 Docker Computer | 是 | 浏览器、Shell、文件、项目服务共享 `/workspace` |
| ADR-02 定制镜像 + Digest | 2.4.0 已推送本地受信 Registry：`127.0.0.1:5000/general-agent-platform/computer-sandbox@sha256:cd8d37bdd8afc56e471e5c6397469f8bbedced2d53bae91dd88342154611fbee`；`COMPUTER_REQUIRE_IMAGE_DIGEST=true` | 仓库名统一为 `general-agent-platform/computer-sandbox`，Digest 不变；2.0.0 / 2.1.0 / 2.2.0 / 2.3.0 保留为回滚包 |
| ADR-03 唯一入口 | 浏览器与文件操作经 Runner Gateway；Facade 仍为控制面入口 | Shell/Files provider 仍是 workspace-agent（同容器） |
| ADR-04 浏览器 | CDP 连接 AIO Chromium；复用成熟 Playwright 逻辑 | 使用独立 BrowserContext，不与 VNC 默认窗口共用 Tab |
| ADR-05 生命周期 | Run 与 Computer 解耦；停止/换代失效运行时会话；容器重建同代失效 | Worker 重启、浏览器崩溃、generation 换代均已注入验证 |
| ADR-06 非项目任务 | 未显式选择项目的会话自动挂接用户默认项目（不是匿名临时容器）；`session_service.create_session` 对 agent 模式同样兜底绑定，Sandbox 未开放时明确失败 | 满足“临时 Computer 绑定”且仍受 ACL/配额/Volume 管理；不创建无绑定容器/无 Computer identity 的会话 |
| ADR-07 兼容 | 保留工具名与 API schema | 旧 HTTP 浏览器服务已从默认部署删除 |
| ADR-08 安全边界 | 非 root、CapDrop=ALL、仅 SYS_CHROOT、no-new-privileges、自定义 seccomp、无 Docker Socket、internal 网络 + 统一出口代理 | CDP/VNC/aiod 只在容器回环或 Runner Gateway 后；Chromium 无 --no-sandbox |
| ADR-09 桌面/终端 | noVNC/Xvnc 与 AIO 终端经票据 Gateway；Nginx 显式 Upgrade | 默认 computer-browser v2 即可用，无需单独 full 模板 |
| ADR-10 画面传输 | 中继只保留最新帧 + 前端上报绘制质量 + 服务端五档码率/分辨率自适应 | 读取不被慢客户端阻塞；弱网优先降码率，恢复正常后逐级升档；指标带滞回 |

## 4. 已知架构缺口

1. 浏览器使用 CDP 上的独立 BrowserContext（`browser.new_context()`），与 VNC 默认窗口不共享 Tab；
   UI 画面流与 Agent DOM 控制来自同一 Chromium 进程与同一 Context。
2. 浏览器 Profile 只启用临时 Context；跨会话登录态不持久化，若要启用持久 Profile
   需按用户加密隔离与审计。
3. 发布级性能状态：2 h 长稳 PASS（2.3.0/g7）、真实链路弱网 PASS（2.4.0/g8，
   2 Mbps / 50 ms），8 h 长任务 + 空闲唤醒在 2.4.0/g8 运行至 6 h 19 min
   （354 采样、0 失败）后按用户要求提前结束，未达到 8 h 门槛，不计 PASS；
   8 并发实测 6 台准入 + 2 台结构化 429，含既有 g6 共 7 台同时运行；
   2.4.0/g8 四机复测 4/4 ready、无孤儿容器
   （容量事实，不是架构回退）。
4. Docker 多租户共享宿主内核，不等价于 VM 隔离；需在部署评审中明确接受。
5. `write_file` 与验收账本的交付物登记仍可能出现“文件真实存在但未被登记为 artifact”的误判。
6. 开发库回归测试必须显式使用隔离 SQLite；继承真实 `DATABASE_URL` 会把夹具写入
   生产库并启动真实 Sandbox（本轮已清理）。
