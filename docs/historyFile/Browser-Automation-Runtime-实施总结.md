# Browser Automation Runtime — 实施总结

对应任务书：`docs/General-Agent-Platform-Browser-Automation-Runtime-Architecture-Implementation-Taskbook.md`
实施基线：`main`（任务书审查基线 `4839e24`，实施时 HEAD `a0dc647`）
完成日期：2026-11-30

## 1. 交付范围

在不破坏现有 Sandbox Browser Preview 的前提下，新增 Agent 公网浏览器运行时：

- 普通 Agent 对话无需 Project / Workspace 即可打开公网网站；
- Snapshot → Action → Verify 协议：元素引用、受控动作、每次操作后的页面验证；
- 多 Tab / Popup、截图、真实下载、授权上传；
- Agent / User 独占控制租约（Fencing），用户可接管登录 / MFA / CAPTCHA 后交还；
- 高风险动作服务端拦截 + HITL（`browser_confirm_action`）；
- SSRF 双层防护（ToolPolicy + Browser URL Policy + Egress Proxy + 逐请求拦截）；
- Tool Execution Ledger 接入（稳定 `action_id`、结果未知禁止重放）；
- Browser Session / Profile / Download 数据模型与 Alembic 迁移；
- Browser Workspace 前端面板（画面 / Tab / 控制权 / 时间线 / 下载）；
- Work Orchestrator `browser_automation` 执行域；Team 只读消费 Snapshot、写操作独占；
- 真实 Chromium 集成测试、Egress 真实网络测试、前端 E2E 脚本、运维文档。

## 2. 架构落地

```
前端 BrowserTaskPane ── REST/WS（平台 JWT + 控制租约）
Backend Control Plane（app/services/browser）
  contracts / policy / control_lease / session_repository
  session_service / browser_client / artifacts / profile_store / tokens
        │ Bearer BROWSER_SERVICE_TOKEN（仅 browser_api 网络）
browser-service（app/browser_service）
  manager：共享 Chromium、每会话 Context、多 Tab、Snapshot/Action、下载/上传
  egress：127.0.0.1 HTTP/CONNECT 代理（DNS/IP/端口二次校验，防 DNS Rebinding）
  main：内部 HTTP/WS API
        │
Preview Proxy（Preview Grant） / 公网
```

- `browser-service` 不再加入 Docker 默认网络，只接入 `browser_api`（Backend）与
  `browser_preview`（Preview Proxy）；无法直连 MySQL / Redis / Runner / Docker Socket。
- Preview 与 Agent 模式使用不同 URL 策略：Preview 只允许 `*.preview.internal`；
  Agent 只允许公网 HTTP(S)，预览项目必须走 Grant 的 Preview 模式。

## 3. 核心协议

### 3.1 Snapshot / Action / Verify

- Snapshot 由服务端自有 JS 构建：可见、可交互元素（含 label/aria 名称、role、
  placeholder、input_type、checked/filled、select options），限制元素数与正文长度；
- `element_id` 绑定 `tab_id + snapshot_id`；导航或 DOM 重大变化后返回
  `stale_element_ref`；
- Action 只接受受控动作：click / fill / press / select / scroll / wait / navigate /
  tab 操作 / upload；禁止任意 JS、CDP、Locator 表达式；
- 每次 Action 返回执行状态、耗时、URL/Title 变化、是否导航、目标元素状态、
  是否需要重新 Snapshot；调用成功不宣告业务成功。

### 3.2 控制租约

- `browser_sessions.control_owner` + `control_lease_version`（单调递增）；
- Agent 写动作与用户键鼠输入都携带版本；旧版本 / 旧控制者 / 已关闭会话一律拒绝；
- 用户接管可在安全边界迁移控制权，Agent 后续动作返回“用户正在接管，请等待交还”；
- 前端 WebSocket 断开不释放租约、不关闭会话。

### 3.3 HITL

- 服务端根据真实 DOM 判断：submit/image 按钮、表单提交、按钮文本语义、Enter 提交；
- 被拦截动作返回 `confirmation_required` 并持久化 pending action；
- 只能通过 `browser_confirm_action`（HITL 审批后）执行；`browser_upload` 同样需要审批。

### 3.4 Ledger / 恢复

- Adapter 将 `run_id + tool_call_id` 注入为稳定 `action_id`；
- 浏览器写操作按 non_idempotent 处理：结果未知时 Ledger 标记 unknown，
  禁止自动重放；先 Snapshot 核对；
- Browser Service 重启后 Backend 标记 `interrupted`；`browser_open` 可重建 Context
  并导航到最近 URL，只恢复地址，不宣称 Cookie / 表单 / 登录态恢复；
- Run 结束默认关闭临时会话（`keep_open` 可保留），后台 `close_run_sessions` 执行。

## 4. 数据模型与迁移

新增 `browser_sessions` / `browser_profiles` / `browser_downloads`：

- Session：run / thread / chat_session / user / agent / project / workspace、mode、
  status、generation、active_tab、current_url/title、控制租约、keep_open、
  checkpoint_json、storage_state_ref、TTL；
- Profile：仅保存加密状态引用，未配置独立密钥时 fail-closed（第一阶段使用临时 Context）；
- Download：文件名 / MIME / 大小 / SHA256 / 受控存储路径。

迁移：`backend/alembic/versions/b9c0d1e2f3a4_add_browser_runtime.py`（head）。

## 5. API 与工具

内部 Browser Service API：`POST /sessions`、`GET/DELETE /sessions/{id}`、
`POST /snapshot`、`POST /actions`、`GET/POST /tabs`、`POST /screenshot`、
`POST /upload`、`GET /downloads`、`GET /downloads/{id}`、`WS /stream`。

平台 API（`/api/v2/browser`）：创建 / 列表 / 查询 / 关闭会话、控制权接管与交还、
WebSocket 令牌、Tab 激活、下载列表与文件下载。

Agent Tools（17 个）：`browser_open/navigate/snapshot/screenshot/click/fill/press/
select/scroll/wait/tabs/switch_tab/close_tab/batch/upload/download/confirm_action`。
全部显式登记风险；未开启浏览器能力时从工具面剔除（fail-closed）。

## 6. 前端

新增 `frontend/src/features/browser/`：`BrowserTaskPane`、`BrowserViewport`、
`BrowserToolbar`、`BrowserTabs`、`BrowserSessionStatus`、`BrowserActionTimeline`、
`browserState.ts`，以及 `api/browser.ts`。工作台头部新增“Agent 浏览器”按钮，
右侧面板与文件 / 文档预览互斥；画面复用 `SandboxBrowserView` 的 Canvas/WS 能力，
但会话、权限与控制权完全独立于 Preview。组件卸载只断开画面，不关闭服务端会话。

## 7. 验证结果（实际执行）

### 7.1 后端全量回归

```text
cd backend && python -m pytest -q
1340 passed, 14 skipped, 64 warnings in 139.18s
```

新增浏览器测试覆盖：

- `test_browser_session.py`：创建 / 持久化 / 配额 / 过期 / 跨用户隔离 / keep_open /
  重启标记 interrupted / 恢复语义；
- `test_browser_control_lease.py`：获取 / 续期 / 接管 / 旧版本拒绝 / 过期重取 /
  交还恢复 / 关闭会话；
- `test_browser_tools.py`：稳定 action_id、HITL 阻止与确认执行、unknown 不当成功、
  批量高风险拒绝、上传路径限制、下载落盘、截图；
- `test_browser_policy.py` / `test_browser_security.py`：Scheme、userinfo、私网 /
  回环 / IPv6 / 元数据 / Docker 服务名、端口白名单、内网精确授权、DNS Rebinding、
  Preview 域名与端口、风险文本、工具风险登记与注入收敛；
- `test_browser_recovery.py`：服务重启不伪造成功、`browser_open` 恢复、旧引用失效；
- `test_browser_api.py`：创建 / 列表 / 查询 / 接管 / 交还 / 令牌 / 关闭 / 跨用户 404；
- `test_browser_egress_proxy.py`：真实 HTTP 转发、CONNECT 隧道、内网 403；
- `test_browser_orchestrator.py`：`browser_automation` profile、别名、工具依赖、
  复合任务识别。

### 7.2 真实 Chromium 集成

```text
cd backend && BROWSER_E2E=1 python -m pytest tests/test_browser_integration.py -q
1 passed
```

本地受控测试站点覆盖：登录表单、普通 / 高风险按钮、下拉选择、SPA、Popup 新 Tab、
iframe、下载、上传、截图、Prompt Injection 文本、旧元素引用失效、密码值不回传。

### 7.3 部署栈真实回归（Docker）

- 迁移：`alembic current` → `b9c0d1e2f3a4 (head)`；
- Browser API 冒烟：创建 `https://example.com` 会话 → `status=ready`、
  `title=Example Domain`、Tab=1、用户接管 → 交还 → 关闭；
- Sandbox Preview 兼容：真实 Sandbox + Service 启动后，旧预览入口创建会话成功，
  WebSocket 收到真实 JPEG 帧与 `meta`（`*.preview.internal:8081`），关闭成功；
- 真实模型验收（kimi-k3.1-pro）：普通聊天消息“打开 https://example.com 读取标题和
  首段内容”，`browser_enabled=true`；工具账本 `browser_open` / `browser_snapshot`
  均 succeeded，Run `completed`，最终回答包含正确标题与首段内容；Run 结束后
  服务端会话自动关闭（Browser Service sessions=0）。

### 7.4 前端

```text
cd frontend && npm run build
vue-tsc + vite build 通过

E2E_ACCESS_TOKEN=<短期平台令牌> E2E_BASE_URL=http://localhost \
  npx playwright test -c playwright.browser.config.ts
1 passed
```

前端 E2E 覆盖：Agent 浏览器会话创建 → 面板画面（真实帧）→ 用户接管 →
交还 Agent → 页面刷新后恢复会话 → 关闭会话；Sandbox Preview 由
`sandbox-preview.spec.ts` 单独覆盖。为支持无密码环境，E2E 支持
`E2E_ACCESS_TOKEN`（短期平台登录令牌）。

## 8. 实施中发现并修复的问题

1. **迁移修订号冲突**：初版 `b7c8d9e0f1a2` 与历史 `add_agent_runs.py` 重复，
   改为 `b9c0d1e2f3a4`；
2. **MySQL TEXT 默认值限制**：`browser_sessions.current_url` 为 TEXT，
   MySQL 拒绝 `DEFAULT ''`；迁移改为无默认值（Python 侧默认）；
3. **浏览器任务被 action_evidence 误判**：真实模型已打开网页并回答，但验收只认
   shell / 文件写入，触发返工并 `no_progress` 暂停；已将浏览器页面操作纳入
   `_ACTION_TOOLS`，并把“已打开 / 已访问 / 已点击 / 已填写 / 已登录”纳入操作声明核对；
4. **Snapshot 元素命名**：补充 `<label for>` / 包裹 label 解析，文件输入等元素
   可获得可读名称；
5. **Snapshot 上下文预算**：`browser_open` / `browser_snapshot` 的上下文输出上限
   放宽到 20k（仍受元素数 / 正文长度限制），避免结构化快照被整体卸载导致模型
   看不到元素；
6. **Nginx 未转发 Agent 浏览器 WebSocket**：前端 E2E 首次运行时
   `/api/v2/browser/sessions/.../stream` 返回 404；在 `frontend/nginx.conf` 增加
   与 Preview 同口径的 Upgrade 转发规则后 E2E 通过（Vite dev 代理原本已 `ws: true`）。

## 9. 已知限制（与任务书边界一致）

- 不提供任意 JavaScript / CDP 命令、桌面级 Computer Use、Electron / 扩展 / 本地 Worker；
- 不绕过 CAPTCHA / MFA / 反机器人；需用户在接管模式处理；
- BrowserProfile 登录态持久化仅预留模型与接口（未配置独立加密密钥时 fail-closed）；
- Snapshot 以主 Frame 为主，跨 iframe 元素操作未开放；
- 单机 Docker 架构，不含分布式浏览器集群；
- 用户接管期间 Agent 以“工具失败 + 等待交还”收敛，不新建独立暂停机制；
  交还后由模型重新获取 Snapshot 继续。
