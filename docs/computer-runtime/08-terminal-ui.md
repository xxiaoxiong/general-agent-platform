# 项目 Computer Terminal UI 验证

> 日期：2026-12-04；对象：`gap/computer-sandbox:1.0.0`（AIO 1.11.0）。
>
> **结论：AIO 终端页可经 Computer Gateway 的受控路径正常渲染并执行命令；
> 平台后端接口与前端入口已落地。**

## 1. AIO 终端接口事实

| 项 | 实测 |
|---|---|
| 会话创建 | `GET /v1/shell/terminal-url` → `http://<internal>/terminal?session_id=<uuid>` |
| 页面 | `/terminal`（`/opt/terminal/index.html`），资源为相对路径 `static/sandbox/xterm@5.3.0/...` |
| WebSocket | 相对路径 `v1/shell/ws?session_id=<uuid>`，由页面按当前路径推导 base |
| 消息协议 | 客户端 `{type:"input", data:"..."}`、`{type:"resize", data:{cols,rows}}`、`ping/pong`；服务端 `output` / `restore_output` / `session_id` |
| 鉴权 | 页面与 WebSocket 均需要 AIO API Key；未携带时分别返回 HTTP 401 / WebSocket 401 |

页面脚本会执行 `currentPath.replace(/\/terminal[^\/]*$/, '')` 得到 base，因此只要
页面通过 `.../gateway/terminal/terminal` 访问，静态资源与 WebSocket 会自动落在
`.../gateway/terminal/static/...` 与 `.../gateway/terminal/v1/shell/ws`，与平台
Computer Gateway 的通用路径代理完全兼容，无需改写 HTML。

## 2. 平台实现

- `aio_client.shell_terminal_url()`：经 Runner Gateway 调用 AIO，API Key 由
  Runner 注入；
- `workspace_adapter.terminal_session()`：只解析 `/terminal?session_id=...`，
  拒绝其他路径；返回 `session_id + terminal_path`，**不返回容器地址**；
- `ComputerRuntimeFacade.terminal_session()`：要求 Sandbox ready 且 `shell` 能力；
- `GET /api/v2/computer/workspaces/{id}/terminal`：`operator` ACL；
- `POST /access-tickets`（`purpose=terminal`）签发短时票据；
- 前端 `ComputerStatusPanel` 新增“打开终端”：创建会话 → 签发票据 → 新窗口打开
  `gateway_path + terminal_path + &ticket=...`；
- Gateway HTTP 命中后会写入 `computer_gateway_ticket` Cookie，终端的相对静态资源
  与 WebSocket 握手都带该 Cookie，无需把票据拼进 WS URL。

## 3. 真实页面验证（通过）

用等价于平台 Gateway 的本地 aiohttp 反向代理（前缀 `/gw`，注入 AIO Key）做端到端
验证：

1. `GET /gw/terminal?session_id=...` 返回 200，xterm 资源 200；
2. 浏览器打开后显示 shell 提示符 `gem@288e154d5555:/workspace$`；
3. 在终端输入 `echo TERM_POC` 并回车，页面输出 `TERM_POC` 与新提示符；
4. 同一会话分别经直连 AIO 与经 `/gw` 代理的 WebSocket 验证收发成功；
5. 不带 API Key 直连 WebSocket 返回 401，确认鉴权边界。

截图证据（临时文件，未纳入仓库）：
`page-2026-12-04T07-23-59-150Z.jpg`（初始提示符）、
`page-2026-12-04T07-25-23-013Z.jpg`（`TERM_POC` 输出）。

## 4. 未验证 / 后续

- 未启动完整 Backend + Runner + Computer Gateway 做端到端联调（本机缺少完整
  Runner 环境）；路径结构与鉴权顺序已按现有 Gateway 代码实现并单测覆盖；
- xterm 自适应尺寸（resize 消息）、多标签页/多会话、断线重连未做自动化测试；
- 终端会话在 Daemon 重启后不保留（与 Shell Session 结论一致），前端需提示重建；
- 生产必须保持无宿主端口映射，只经 Computer Gateway 访问。
