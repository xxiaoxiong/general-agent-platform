# @agent-infra/browser-ui 兼容性 PoC

> 日期：2026-12-04；包版本：`@agent-infra/browser-ui@0.2.2`；
> 被测浏览器：`gap/computer-sandbox:1.0.0` 内 Chromium `146.0.7680.31`。
>
> **结论：渲染链路兼容性通过；License 已核实为 Apache-2.0（npm 包元数据缺失）；
> 但依赖含高危 advisory，且平台内端到端接入未执行，因此暂不进入生产依赖树。**

## 1. 包形态与许可

| 项 | 实测值 |
|---|---|
| npm 包 | `@agent-infra/browser-ui@0.2.2` |
| 入口 | `dist/index.mjs`（ESM）、`dist/index.js`（CJS）、`dist/bundle/index.js`（可直接 `<script>` 引入） |
| Bundle 体积 | 422,962 bytes |
| 技术栈 | Lit 3.3.1 Web Component（非 React），无 `peerDependencies` |
| API | `BrowserUI.create({ root, browserOptions })`、`browser`、`container`、`destroy()` |
| 运行时依赖 | `puppeteer-core@24.23.0`、`@agent-infra/browser@0.2.2`、`rxjs`、`eventemitter3`、`lit` |
| License | npm `package.json` 未声明 `license`、包内无 LICENSE 文件；上游仓库 `agent-infra/browser` 与 `web-infra-dev/agent-browser-sdk` 的 `LICENSE` 均为 **Apache-2.0**（2026-12-04 从 `raw.githubusercontent.com` 实际获取）。生产使用仍需保留 License/NOTICE 并完成法务确认 |
| 依赖安全 | `npm audit` 报告经 `puppeteer-core` 链路引入多项 high advisory（`extract-zip`、`basic-ftp`、`brace-expansion`、`chromium-bidi`、`proxy-agent` 等）；浏览器 bundle 虽可能不执行 Node 侧代码，但仍需安全评审 |

因此本仓库**未把该包加入 `frontend/package.json`**；本轮只做独立 PoC 验证。

## 2. 真实兼容性测试（通过）

测试拓扑（全部为真实进程，无 Mock）：

```text
临时静态页 (127.0.0.1:19093)
  └─ <script src="bundle.js">（官方 dist/bundle/index.js）
       └─ BrowserUI.create({ browserOptions.connect.browserWSEndpoint })
            └─ ws://127.0.0.1:19092（本地 WebSocket 代理，注入 X-AIO-API-Key）
                 └─ AIO 8080 /cdp/devtools/browser/<guid>
                      └─ 容器内 Chromium 146（hardened：非 root / CapDrop / NNP / 默认 seccomp）
```

结果：

- 远程页面先通过 AIO `POST /v1/browser/page/navigate` 导航到 `https://example.com`；
- 页面标题变为 `BROWSER_UI_READY`，正文记录 `size=1284x904 dpr=1.5 canvas=0`；
- 截图可见远程 **Example Domain** 页面的真实像素内容（标题、URL、正文段落），
  无 `BROWSER_UI_ERROR`；
- 说明 BrowserUI 的 CDP 渲染链路与 AIO/Chromium 146 兼容。

注意：

1. 容器内 CDP 实际监听 loopback，宿主不能直连容器 `9222`；PoC 与生产都经
   AIO 8080（nginx）/ Computer Gateway 访问 CDP。
2. `canvas=0` 说明该版本使用非 canvas 节点渲染；不影响本轮渲染判定。
3. 输入事件、多 Tab、DPR 与远端实际分辨率一致性、断线重连未在本轮验证。

## 3. 平台接入设计（已准备，未启用）

- 后端 `browser_adapter.info()` 新增 `cdp_path`（仅 `/cdp/...` 路径，不含 host/port）
  与 `viewport` / `page_viewport`；`cdp_url` 仍为脱敏占位符，容器 IP 不返回前端。
- 前端接入时应使用 `purpose=browser` 的短时票据，组成：

```text
ws(s)://<平台域名>/api/v2/computer/workspaces/{workspace_id}/gateway/browser/<cdp_path>?ticket=<ticket>
```

- Computer Gateway 校验票据后，经 Runner Gateway 连接 AIO 并注入
  `X-AIO-API-Key`；与本次 PoC 的本地代理职责相同。
- 前端建议动态加载**自托管** bundle（固定 sha256），Vue 组件在挂载时
  `BrowserUI.create`、卸载时 `destroy()`；票据只影响握手，不影响已建立连接。

## 4. 启用前置条件

1. 上游仓库 License 为 Apache-2.0，但 npm 包未声明；自托管 bundle 必须随附
   License/NOTICE，并完成法务确认；
2. 解决或书面接受 `puppeteer-core` 链路的高危 advisory；
3. bundle 自托管、固定版本与 sha256，禁止直接依赖 CDN；
4. 完成平台 Gateway + 票据 + Vue 组件的端到端测试；
5. 补做输入延迟、DPR、多 Tab、断线重连与慢客户端丢帧测试。

在以上完成前，验收报告中 Browser UI 项保持“部分（PoC 通过）”，不得标记为生产通过。
