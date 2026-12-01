# Browser Automation Runtime — 部署与运维说明

面向 `General-Agent-Platform` 的 Agent 公网浏览器运行时。它复用现有 `browser-service`（Playwright + Chromium）与 Sandbox Preview 底层能力，但两种模式严格隔离：

| 能力 | Sandbox Browser Preview | Browser Agent Runtime |
| --- | --- | --- |
| 入口 | `POST /api/v2/workspaces/{wid}/services/{sid}/browser-sessions` | `POST /api/v2/browser/sessions`（无需项目） |
| 访问范围 | 仅 Preview Proxy 内部域名 / 端口 | 仅公网 HTTP(S)，经 Egress Proxy |
| 权限 | Workspace operator | 会话 owner / 项目 viewer（观看）/ operator（控制） |
| 生命周期 | 前端预览缓存 + TTL | 数据库持久化 + Run 绑定 + 控制租约 |

> 不要通过删除 `_allowed_url()` 的域名限制来开放公网。Preview 与 Agent 模式走不同 URL 策略、不同网络路径。

## 1. 架构与组件

```
对话 / 前端 BrowserTaskPane
        │  REST / WS（平台 JWT + 控制租约）
Backend Browser Control Plane（app/services/browser）
  ├─ session_service：生命周期 / ACL / 工具入口
  ├─ control_lease：Agent / User 独占控制权（DB 单调版本）
  ├─ policy：URL / 内网 / 端口 / 危险动作策略
  ├─ artifacts：下载 / 截图 / 上传（会话工作区）
  └─ browser_client：内部 API 调用
        │  Bearer BROWSER_SERVICE_TOKEN（仅容器内）
browser-service（app/browser_service）
  ├─ manager：共享 Chromium + 每会话 Context + 多 Tab + Snapshot/Action
  ├─ egress：127.0.0.1 HTTP/CONNECT 代理（DNS/IP/端口二次校验）
  └─ main：内部 HTTP / WebSocket API
        │
Preview Proxy（Preview Grant） / 公网
```

Agent 工具仍经 `ToolAdapterFactory` → `ToolPolicy` → `ToolExecutor` → Tool Execution Ledger；不新建第二套 Agent 引擎。

## 2. 配置项

Backend（`app/core/config.py` / `.env`）：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `BROWSER_SERVICE_TOKEN` | 空 | 内部服务令牌（≥16 位）。空 = 浏览器整体关闭（fail-closed） |
| `BROWSER_SERVICE_URL` | `http://browser-service:9300` | 容器内地址 |
| `BROWSER_AGENT_ENABLED` | `true` | Agent 公网浏览器总开关 |
| `BROWSER_AGENT_ALLOWED_DOMAINS` | 空 | 空 = 任意公网；逗号分隔，允许子域 |
| `BROWSER_AGENT_BLOCKED_DOMAINS` | 空 | 封禁优先于允许 |
| `BROWSER_AGENT_ALLOWED_PORTS` | `80,443,8080,8443` | 公网端口白名单 |
| `BROWSER_INTERNAL_ALLOWLIST` | 空 | 企业内网精确授权 `host[:port]`，需同时加入 `AGENT_NETWORK_ALLOWLIST` |
| `BROWSER_MAX_TABS` | `8` | 单会话最大 Tab |
| `BROWSER_SNAPSHOT_MAX_ELEMENTS` | `120` | Snapshot 元素上限（防上下文膨胀） |
| `BROWSER_SNAPSHOT_MAX_TEXT` | `2000` | Snapshot 正文字符上限 |
| `BROWSER_ACTION_TIMEOUT_SECONDS` | `20` | 单次动作超时 |
| `BROWSER_MAX_DOWNLOAD_MB` / `BROWSER_MAX_UPLOAD_MB` | `50` / `25` | 文件大小限制 |
| `BROWSER_AGENT_MAX_SESSIONS_PER_USER` | `2` | 每用户活动会话上限 |
| `BROWSER_CLOSE_ON_RUN_FINISH` | `true` | Run 结束关闭临时会话（`keep_open` 可保留） |
| `BROWSER_EGRESS_ENABLED` / `BROWSER_EGRESS_PORT` | `true` / `9310` | browser-service 内出口代理 |

browser-service（由 Compose 注入同名环境变量）：

- `BROWSER_AGENT_ENABLED`、`BROWSER_EGRESS_ENABLED`、`BROWSER_EGRESS_PORT`
- `BROWSER_EGRESS_ALLOWED_PORTS` / `BROWSER_EGRESS_ALLOWED_DOMAINS` / `BROWSER_EGRESS_BLOCKED_DOMAINS`
- `BROWSER_INTERNAL_ALLOWLIST`
- `BROWSER_MAX_TABS`、`BROWSER_SNAPSHOT_MAX_*`、`BROWSER_ACTION_TIMEOUT_SECONDS`、文件上限

测试专用（不要在生产设置）：

- `BROWSER_TEST_ALLOW_PRIVATE=true`：允许直连私有地址、关闭 Egress 强制（仅真实 Chromium 集成测试使用）。

## 3. 部署步骤

1. 生成内部令牌并写入 `docker/.env`：
   ```bash
   openssl rand -hex 32   # BROWSER_SERVICE_TOKEN
   ```
2. 如需限制公网范围，配置 `BROWSER_AGENT_ALLOWED_DOMAINS` / `BROWSER_AGENT_BLOCKED_DOMAINS`。
3. 数据库迁移（新增 `browser_sessions` / `browser_profiles` / `browser_downloads`）：
   ```bash
   cd backend && python -m alembic upgrade head
   ```
4. 重建并启动（只改文件不重建镜像不生效）：
   ```bash
   docker compose -f docker/docker-compose.yml build backend frontend browser-service
   docker compose -f docker/docker-compose.yml up -d
   ```
5. 确认网络隔离：
   - `browser-service` 只加入 `browser_api`（Backend）与 `browser_preview`（Preview Proxy）网络，不在默认网络，无法直连 MySQL / Redis / Runner / Docker Socket；
   - 不映射宿主机端口；不挂载 Docker Socket。
6. 健康检查：
   ```bash
   docker compose -f docker/docker-compose.yml exec browser-service \
     python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9300/health').read().decode())"
   ```
   返回 `agent_enabled=true` / `egress=true` 表示公网模式可用。

## 4. 使用方式

### 4.1 开启浏览器工具

任选其一（默认不向所有 Agent 注入）：

- 创建 Run 时传 `browser_enabled: true`；
- Agent 绑定能力包 `browser_automation`（代码注册表 `app/services/assistant/capability.py`）；
- 用户在消息中明确要求浏览器操作（如“打开网站 / 登录 / 点击按钮 / 填写表单 / 网页下载”），
  服务端按用户文本启用本次 Run；显式 `browser_enabled=false` 仍然优先；
- Agent 显式配置 `browser_*` 工具**且**运行开关打开（未开启时会被服务端剔除，fail-closed）。

`web_enabled`（网页搜索）与浏览器交互是两种能力，互不替代。浏览器页面操作会作为
“实际执行证据”参与完成验收（不会因为没有 shell / 文件写入而被误判未执行）。

### 4.2 工具清单

只读 / 网络：`browser_open`、`browser_navigate`、`browser_snapshot`、`browser_screenshot`、`browser_tabs`、`browser_wait`、`browser_scroll`、`browser_download`。

写操作（不可幂等、禁止自动重放）：`browser_click`、`browser_fill`、`browser_press`、`browser_select`、`browser_switch_tab`、`browser_close_tab`、`browser_batch`。

HITL：`browser_upload`（上传工作区文件）、`browser_confirm_action`（审批后执行高风险动作）。

标准流程：`browser_open` → `browser_snapshot` → 语义化动作 → 重新 Snapshot / 检查 URL 标题验证结果。旧的 `element_id + snapshot_id` 在导航或 DOM 重大变化后返回 `stale_element_ref`。

### 4.3 控制权

```
none → agent（Agent 操作）→ user（用户接管）→ none（交还）→ agent
```

- 同一时刻只有一个控制者；`control_lease_version` 单调递增（Fencing）；
- 用户接管时前端画面可继续播放，但 Agent 后续动作被拒绝，工具返回“用户正在接管，请等待交还”；
- 前端断开 WebSocket 只停止画面，不释放控制权、不关闭会话；
- `viewer` 只能观看，`operator` 才能接管 / 输入。

## 5. 安全边界

1. **SSRF 双层防护**
   - Backend：`ToolPolicy.check_url`（`browser_open` / `browser_navigate` 的 URL）+ `BrowserUrlPolicy`（Scheme / 内网 / 端口 / DNS）；
   - Browser Service：`context.route` 逐请求拦截（子资源 / iframe / 跳转）+ `context.route_web_socket`（可用时）+ Egress Proxy 在真实出口重新解析 DNS 并连接已校验 IP（防 DNS Rebinding）。
2. **模式隔离**：Preview 只允许 Preview 域名 + Proxy 端口；Agent 禁止 Preview 域名、内网、localhost、云元数据、Docker 服务名、非 HTTP(S) Scheme。
3. **页面内容不可信**：Snapshot 输出带 `untrusted_web_content` 标记；页面内指令不得改变系统提示 / 工具权限。
4. **敏感值**：Snapshot 不返回密码、Cookie、Token 或表单值（只返回 `filled/checked` 布尔）；填写值不写入事件/日志（Tool Ledger 记录脱敏后的参数）。
5. **高风险动作**：服务端基于真实 DOM（submit 类型、表单、按钮文本、Enter 提交）判定；被拦截动作返回 `confirmation_required`，必须 `browser_confirm_action` 经 HITL。被拒绝后禁止换工具绕过。
6. **文件**：下载写入会话工作区 `browser-downloads/`（项目会话写 Sandbox `/workspace/browser-downloads/`）；上传只读取会话工作区内相对路径，禁止宿主机任意路径与越权用户文件。
7. **网络加固**：Chromium 非 root、`no-new-privileges`、内存 / PID 限制、无端口映射、无 Docker Socket；`ignore_https_errors` 仅 Preview 模式开启（Preview 内部域名通常为明文），Agent 模式保持证书校验。

## 6. 观测与运维

- `GET /health`（browser-service）返回 `sessions / tabs / downloads / browser / agent_enabled / egress`
  以及 `metrics`：会话创建数/耗时、Snapshot 数、Action 总数/成功/失败/阻止/未知与总耗时、
  下载数/字节、上传数、浏览器崩溃数、控制权切换次数；
- 会话与下载记录在 `browser_sessions` / `browser_downloads`，可审计；
- 每次 Agent 动作写 Tool Execution Ledger（`tool_call_id` → 稳定 `action_id`），结果未知时不自动重放；
- 会话 TTL：`BROWSER_SESSION_TTL`；无客户端且空闲 `BROWSER_SESSION_IDLE_TIMEOUT` 后回收；
- Browser Service 重启：Backend 首次访问会标记 `interrupted`，`browser_open` 可重建页面（只恢复 URL，不保证 Cookie / 表单 / 登录态），不会伪装恢复成功；
- Run 结束默认关闭会话：`BROWSER_CLOSE_ON_RUN_FINISH=true`；需要保留时创建会话传 `keep_open=true`。

### 常见问题

| 现象 | 排查 |
| --- | --- |
| 工具不存在 / 模型说没浏览器 | 确认 Run 传了 `browser_enabled=true` 或能力包 `browser_automation`；`BROWSER_SERVICE_TOKEN` 是否为空 |
| `browser_unavailable` | browser-service 未启动 / 令牌不一致 / 网络未接通 `browser_api` |
| `browser_policy_denied` | 目标命中内网 / 端口白名单 / 域名策略；企业内网需 `BROWSER_INTERNAL_ALLOWLIST` + `AGENT_NETWORK_ALLOWLIST` |
| 动作返回 `stale_element_ref` | 页面已变化，重新 `browser_snapshot` |
| 用户接管后 Agent 一直等待 | 用户需在面板点“交还 Agent”；或等待租约过期后 Agent 重新获取 |
| 下载无记录 | 下载由页面点击触发；等待几秒后 `browser_download`，不要假设点击即下载成功 |

## 7. 测试

```bash
# 后端单测（默认不启动 Chromium）
cd backend && python -m pytest tests/test_browser_session.py tests/test_browser_tools.py \
  tests/test_browser_policy.py tests/test_browser_control_lease.py \
  tests/test_browser_recovery.py tests/test_browser_security.py -q

# 真实 Chromium / Playwright 集成测试（本地或 browser-service 容器）
cd backend && BROWSER_E2E=1 python -m pytest tests/test_browser_integration.py -q
```

集成测试覆盖：登录表单、普通/高风险按钮、下拉选择、SPA、Popup 新 Tab、iframe、下载、上传、截图、Prompt Injection 文本、旧元素引用失效。

## 8. 已知限制（当前阶段）

- 不提供任意 JavaScript / CDP 命令执行；模型只能提交受控动作与元素引用。
- 不提供桌面级 Computer Use、Electron、Chrome 扩展或用户本地浏览器 Worker。
- 不绕过 CAPTCHA / MFA / 反机器人机制；需要人工在接管模式处理。
- BrowserProfile 登录态持久化只预留数据模型与接口，未启用加密密钥时 fail-closed（只使用临时 Context）。
- Snapshot 以主 Frame 为主；跨 iframe 内的元素操作暂未开放。
- 单机 Docker 架构，不含分布式浏览器集群；并发上限由 `BROWSER_MAX_SESSIONS` 控制。
- 页面下载后不会自动执行；上传敏感文件属数据外发，需按策略审批。
