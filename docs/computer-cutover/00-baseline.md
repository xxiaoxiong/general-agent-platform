# 00 基线、调用图与迁移清单

> 基线提交：`41373628e36af0593813cdcfa0ddf9d7272bbdf1`（任务书基线），
> 本轮实施起点 `a496b605fbc7e3b62f5a39477658131bffd54eba`。
> 审计日期：2026-12-06。

## 1. 改造前实际调用链

| 入口 | Handler / Service | 实际执行位置 | 迁移前状态 |
| --- | --- | --- | --- |
| Agent `browser_open/snapshot/action/download/upload` | `services/browser/session_service.py` | `browser_client` → 全局 `browser-service` 容器（独立 Chromium） | 浏览器不在项目 Sandbox 内 |
| 浏览器画面流 | `api/browser/__init__.py` WebSocket | Backend → `BROWSER_SERVICE_URL/sessions/{id}/stream` | 同上 |
| Agent `execute_command` | `services/tools/sandbox_tools.py` → `agent_client` | 项目 Sandbox 内 workspace-agent | 与浏览器不在同一进程边界 |
| Agent `read_file/write_file/ls/edit` | `agent_runtime/sandbox_backend.py` | 项目 Sandbox 内 workspace-agent | 同上 |
| 项目服务 / 预览 | `services/sandbox/service_manager.py`、`preview_proxy` | 项目 Sandbox + Preview Proxy | Agent 浏览器经 Preview Proxy 绕出容器 |
| 浏览器下载 | `browser_service` 本地目录 → Backend 登记 | 全局 browser-service 文件系统 | 需 Backend 搬运字节到 Workspace |
| Computer 控制面 | `services/computer_runtime/*`、`computer_gateway/*` | AIO Daemon / Runner Gateway | 已存在，但 `COMPUTER_RUNTIME_ENABLED=false` |
| 生产 Compose | `docker/docker-compose.yml` | 含 `browser-service`、`browser_api`、`browser_preview` | 旧全局浏览器为生产依赖 |

关键证据：

- `backend/app/services/browser/session_service.py` 中 30+ 处 `browser_client.*` 调用；
- `backend/app/services/browser/browser_client.py` 使用 `BROWSER_SERVICE_URL`；
- `backend/app/browser_service/manager.py:2201` 自行 `chromium.launch()`；
- `docker/docker-compose.yml` 的 `browser-service` 服务与两条专用网络；
- `docs/historyFile/computer-runtime/06-acceptance-report.md` 明确记录 Shell/Files/PTY 未迁移、Browser UI 未生产接入、生产开关关闭。

## 2. 本轮迁移矩阵

| 能力 | 目标入口 | 本轮实现 | 状态 |
| --- | --- | --- | --- |
| 浏览器会话 / DOM / 动作 / Tab / Console / 下载 / 上传 | Computer 内浏览器自动化服务 | `browser_service` 打入 `gap/computer-sandbox:2.0.0`，通过 CDP 连接 AIO Chromium；Backend 经 Runner Gateway 路由 | 已实现并真实 E2E |
| 浏览器画面流 | 同一 Chromium 的 CDP screencast | Backend WS → Runner `/gateway/sandboxes/{id}/browser/...` → 容器内 9300 | 已实现，收到真实帧与 meta |
| 项目预览 | 同容器项目服务端口 | `_preview_target` 在 Computer 模式返回 `http://127.0.0.1:{service_port}` + 精确 Origin 白名单 | 已实现并真实 E2E |
| 下载落盘 | 项目 Workspace | 容器内直接写 `/workspace/browser-downloads/{session}/...`，Backend 只登记路径 | 已实现并验证 SHA-256 |
| 上传 | 项目 Workspace 原文件 | Backend 只传 `workspace_path`，容器内 `set_input_files` 直接选择 | 已实现并验证页面文件名/大小 |
| Shell / Files | 同一 Computer | 命令经 `ComputerRuntimeFacade`（绑定 + 能力校验）；文件工具仍复用容器内 workspace-agent provider | 已接入；真实文件验证 |
| 浏览器开关 | 生产默认唯一路径 | `COMPUTER_RUNTIME_ENABLED=true`、默认模板 `computer-browser` | 已切换 |
| 全局 browser-service | 下线 | 默认 Compose 删除服务/网络；Backend 删除 `BROWSER_SERVICE_URL/TOKEN` 客户端分支、独立启动入口与旧 Dockerfile | 已删除 |
| 项目服务预览浏览器 | 同一 Computer | `/api/v2/workspaces/.../browser-sessions` 改为 Runner Gateway + 容器内 Chromium | 已实现并收到帧 |
| 存量 Workspace | 迁移到 gem(1000) | Runner 一次性 root 辅助容器 `chown -R 1000:1000`（无网络、只读 rootfs、CapAdd 仅 CHOWN/DAC_OVERRIDE/FOWNER） | 已实现并实测 |
| Computer 资源档 | 浏览器/桌面可用 | 新增 `computer` 档（2 CPU / 4 GiB / 2048 PIDs / 10 GiB）并自动用于 Computer 模板 | 已实现并实测 |

## 2.1 并发与重建验收

- 20 并发 Provision（真实 MySQL）：只产生 1 个 Sandbox / 1 个 Job / 1 个 Reservation，
  20 个请求返回同一 Sandbox ID。
- 同 Generation 容器重建：`report_sandbox_states` 检测 `container_id` 变化并失效
  BrowserSession / 票据；新增单测 `test_container_recreation_invalidates_runtime_sessions`。
- Runner 停止：浏览器动作返回结构化 `BrowserSessionInterrupted`；Runner 恢复后同一会话继续。

## 4. P0 基线复跑与 Mock 审计

- 基线代码：任务书 `4137362`；本轮实施起点 `a496b60`。
- 基线镜像：`gap/computer-sandbox:2.0.0`，本地 Image ID
  `sha256:963f2effd8a954bb89ada1c4e8893c54e4870f49821a7c76ce31dedf7c5b1636`；
  2.1.0 / 2.2.0 / 2.3.0 / 2.4.0 均已推送本地 Registry 并固定 Digest；
  最终发布为 2.4.0 `@sha256:cd8d37bd...1fbee`。
- 环境：Windows + Docker Desktop（WSL2），单节点；MySQL 8 / Redis 7 / Qdrant 1.20 /
  SearXNG；真实模型 `agnes-3.0-flash`（model_config_id=8）。
- 既有自动化基线（SQLite 隔离库，`COMPUTER_RUNTIME_ENABLED=false` 单元测试环境）：
  - `browser integration / orchestrator / recovery / security / tools`：81 passed，1 skipped；
  - `test_browser_tools.py`：29 passed；`test_computer_runtime.py`：21 passed；
  - `test_sandbox_api.py / test_sandbox_security.py`：20 passed；
  - 真实 Chromium 集成需显式 `BROWSER_E2E=1`，默认跳过。
- Mock 审计：`tests/conftest.py` 默认关闭 `COMPUTER_RUNTIME_ENABLED` 与
  `BROWSER_AGENT_ENABLED`，多数单元测试 patch `browser_client` / `agent_client`；
  因此单元测试绿色不代表真实 Computer 链路。本轮生产验收全部使用
  `backend/tests/e2e/*` 探针 + 真实 Docker / Chromium / 前端，不以 Mock 结果替代。
- 测试隔离教训：测试进程必须显式设置隔离 SQLite `DATABASE_URL`，否则
  `conftest.py` 的 `setdefault` 会继承真实 MySQL，把夹具写入开发库并启动真实
  Sandbox；本轮已清理该误写入并复跑。

## 5. 最终覆盖与剩余边界

- 非项目会话：采用**用户默认项目**惰性绑定（ADR-06 偏离并记录），
  仍受项目 ACL / 配额 / Workspace Volume / 审计管理；不创建匿名临时容器，
  也不回退旧浏览器。该方案牺牲“每会话独立私有 Workspace”，换取可恢复的持久上下文。
- 统一 Computer 工作台已完成：浏览器 / 电脑 / 终端 / 桌面 / 服务 / 文件同一
  workspace/computer/generation 上下文（E12/E03 真实前端验证）。
- per-user Browser Profile 物理隔离：当前使用临时 BrowserContext，Cookie 按会话隔离，
  不持久化登录态；若启用持久 Profile 需新增加密隔离与审计。
- Team 并发配额与成员隔离、Project Verifier 与生产 Computer 的差异已在 E07/E11
  验收中记录。
- E05/E06/E07/E09/E10/E11/E12 已完成真实 Docker / Chromium / 前端 / 模型验收；
  E05 在最终 g8 环境复测通过。
- 清洁容器 CI 等价全量回归：**1573 passed / 2 failed（顺序型 20 s 超时，隔离复跑
  2 passed）/ 13 skipped**；新增 5 个生产配置拒绝用例与 Egress 别名恢复用例均通过。
  新增用例之前的同一代码为 1570 passed / 13 skipped / 0 failed
  （逐文件辅助 120 文件 119 PASS / 1 SKIP / 0 FAIL）。
- 2 h 长稳 PASS（2.3.0/g7），真实链路弱网 PASS（2.4.0/g8，2 Mbps / 50 ms）；
  8 h 长任务 + 空闲唤醒在 2.4.0/g8 运行至 6 h 19 min（354 采样、0 失败）后
  按用户要求提前结束采样，未达到 8 h 门槛，不计为 PASS
  （`evidence/e12-soak-partial-6h.json`）。
