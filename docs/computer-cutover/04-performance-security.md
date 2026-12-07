# 04 性能、资源与安全实测

## 1. 最终实测环境

- 宿主：Windows + Docker Desktop（WSL2），单节点，Docker 可见内存 23.33 GiB。
- 发布镜像：`127.0.0.1:5000/general-agent-platform/computer-sandbox@sha256:cd8d37bdd8afc56e471e5c6397469f8bbedced2d53bae91dd88342154611fbee`
  （2.4.0，AIO 1.11.0 + Playwright 1.65.2 + 平台 browser_service + 帧采集时间元数据 +
  会话 TTL 传递 + 最新帧中继/前端质量上报/五档码率分辨率自适应）。
  镜像仓库名已统一为 `general-agent-platform/computer-sandbox`，Digest 不变；
  历史证据保留采集时的 `gap/` 仓库名。
- Backend / Runner / Frontend：2.4.0 本地构建镜像（含空闲回收、会话 TTL 修复、两条浏览器
  WS 中继的最新帧单槽 + 独立发送任务）；MySQL / Redis / Qdrant / SearXNG / Checkpoint PG
  为 Compose 内服务。
- 资源档：`computer`（2 CPU / 4 GiB / 2048 PIDs / 10 GiB 卷配额）。
- 最终实测容器：`gap-sbx-164-g8`（项目 72 / Workspace 70 / Generation 8）。
- 浏览器：AIO Chromium 146（`/opt/browser/chrome --remote-debugging-port=9222`，**无 `--no-sandbox`**）。
- 本地受信 Registry `127.0.0.1:5000`；2.0.0 / 2.1.0 / 2.2.0 / 2.3.0 / 2.4.0 均以 Digest 固定。
  仓库名已统一为 `general-agent-platform/computer-sandbox`，旧 `gap/` 仓库名与 Digest 保留用于历史回滚。
- 前端：真实 `http://127.0.0.1` 工作台、真实 Canvas、Playwright Chromium 客户端。

## 2. E12 最终生产链路实测（Sandbox 164 g8 / 2.4.0，真实前端 Canvas）

探针：`backend/tests/e2e/frontend_stream_probe.py`、`terminal_stream_probe.py`；
一键汇总：`backend/tests/e2e/run_acceptance.py` → `evidence/acceptance-report.json`（全 PASS）。
原始证据：`evidence/acceptance-dynamic.json`、`acceptance-click.json`、
`acceptance-terminal.json`、`e12-stability-2h.json`（2.3.0/g7 长稳）、
`e12-g8-hd.json`、`e12-g8-disconnect.json`。

| 指标 | 实测（2.4.0 / g8，最终验收） | 初始目标 | 结论 |
| --- | --- | --- | --- |
| 首帧（会话已就绪，50 次采样） | P95 **184.79 ms**（mean 157.37，max 394） | ≤ 1000 ms | PASS |
| 动态页面帧率（60 s） | 32.37 FPS | ≥ 20 FPS | PASS |
| 帧间隔 P95 | 32.0 ms | 无持续堆积 | PASS |
| 帧龄（采集 `timestamp` → 前端 drawImage）P95 | 22 ms（mean 14.x，max < 30） | 记录 | PASS（已可观测） |
| 点击→可见绘制 P95（100 次） | 47.2 ms（mean 33.87，max 81.7，missing=0） | ≤ 250 ms | PASS |
| 滚动 20 步 × 600 px | 40 帧，帧龄 P95 35 ms | 帧数 ≥ 步数、无持续堆积 | PASS |
| 终端输入→输出 P95（100 次） | 30.8 ms（mean 14.2，max 31.5，missing=0） | ≤ 150 ms | PASS |
| 终端冷启动首条输出 | 1397.61 ms | — | 记录 |
| 断线恢复（E10 Runner 停止） | 3.8 s 恢复，同一会话 | 合理恢复 | PASS |
| 客户端 JS Heap | 17–23 MB 稳定 | 无持续增长 | PASS |
| Canvas / DPR | 面板尺寸；另测 1920×1116 → 32.45 FPS，帧龄 P95 33 ms | 1080p 可用 | PASS |

补充：
- 2.2.0/g5 阶段测得 100 次点击 P95 40.6 ms、30 s 动态 32.47 FPS、
  终端 50 次 P95 30.43 ms；g4 阶段 100 次点击 P95 39.48 ms，结果一致，无回归。
- 点击测量使用静态 `clickcount.html`，避免动态页并发帧造成因果混淆；
  动态页仅测量帧率/帧间隔/帧龄。
- 帧龄元数据由 Browser Service 在二进制帧前发送
  `{"type":"frame","captured_at_ms":...,"sent_at_ms":...}`；前端旧版本忽略该消息，
  探针按“最新二进制帧 ↔ 最新元数据”配对，避免被丢弃帧的元数据累积成假延迟。
- **弱网已改用链路级实测：** CDP `Network.emulateNetworkConditions` 不能限制平台
  WebSocket 帧流，已改用真实 TCP 限速代理（2 Mbps / 50 ms RTT）重测，结果见 §2.4。
- **2 小时长稳已 PASS（2.3.0/g7）：** 120 采样、0 失败，见 §2.2；
  8 小时长任务/空闲唤醒混合长稳在 2.4.0/g8 上执行，状态见 §2.5。
  （2 h 证据里的 JS Heap 18.2→81.4 MB 是旧版探针自身在 `messages` 数组累积帧造成；
  探针已移除逐帧存储，2.4.0 一键验收 Heap 为 17–23 MB；
  6 h 19 min 长稳记录 `heap_bytes_max=47.4 MB`，见 `e12-soak-partial-6h.json`。）

### 2.1 并发与准入（真实 Docker）

探针：`backend/tests/e2e/computer_concurrency_probe.py`；
证据：`evidence/e07-concurrency-8.json`。

- 同时发起 8 个项目 Provision：
  - 6 个成功创建独立 Sandbox（157/158/159/160/161/162），均 `ready`，
    `sandbox_id` 唯一；
  - 2 个返回结构化 429 `sandbox_resource_unavailable`，
    明确提示 Runner CPU/内存/磁盘不足，不静默降级、不复用其他 Workspace；
  - 加上既有 `gap-sbx-136-g6`，实测同时运行 **7 台真实 Computer**，
    各自独立容器 / 网络 / Volume。
- 清理：8 个测试项目 `purge_volume=true` 删除后，Sandbox 容器、网络与卷全部清理，
  仅保留项目 72 的 g6。
- 2.4.0/g8 最终四机复测（`--count 4`）：4/4 Sandbox `ready`、`sandbox_id` 唯一；
  等待 Runner 异步清理后 `orphan_containers=[]`、`status=PASS`
  （`evidence/e07-concurrency-4-2.4.0.json`）。

### 2.2 长稳发现的两处长会话缺陷

**缺陷 1：空闲回收误停活动会话（2.2.1 修复）**

首轮 2 h 探针（19:35–21:35，120 个采样）发现：

- 19:59 起 Sandbox 136 被空闲回收停止，服务变为 stopped，帧率降为 0；
- 但此时存在活动 BrowserSession（用户正在观察动态页面），不应判定为空闲；
- 证据：`evidence/e12-stability-2h-idle-stop-failure.json`（status=FAIL）。

根因：`runtime.idle_reclaim()` 只检查 `workspace.last_active_at` 与活动 Agent Run，
没有考虑活动 BrowserSession / 未过期 Computer 访问票据。用户无 Run 观察、接管
浏览器或保持终端/桌面页时，仍会在 30 分钟后被回收。

修复：新增 `_workspace_has_live_computer_session()`，存在活动
BrowserSession 或未撤销/未过期 ComputerAccessTicket 时跳过回收；回归测试
`test_idle_reclaim_skips_live_browser_session` 通过。

**缺陷 2：Browser Service 30 分钟默认 TTL 提前回收会话（2.3.0 修复）**

修复空闲回收后重跑（22:36–23:08 片段）：

- 22:36–23:05 稳定 32.9 FPS、帧龄 P95 23 ms，Sandbox 始终 ready；
- 23:06 起 0 FPS，但 Sandbox 仍 ready、服务 healthy；
- Browser Service `/health` 显示 `sessions=0`，DB 会话 `interrupted`；
- 会话创建于 22:35:59，恰好在 30 分钟后被容器内 `_reap_loop` 按
  `BROWSER_SESSION_TTL=1800` 回收；DB TTL=86400 未传入容器。
- 证据：`evidence/e12-stability-2h-browser-ttl-failure.json`（status=FAIL）。

修复：`BrowserSession` 增加会话级 `ttl_seconds`，由 `session_service` 把 DB TTL
传给 `browser_client.create_session` → Browser Service `/sessions`；`_should_reap`
使用会话级 TTL，恢复会话时按剩余 TTL 重建。回归测试
`test_should_reap_respects_session_ttl_override` 通过。
Computer 镜像 2.3.0（Digest `b4c39038...0fe1`）与 backend/runner 2.3.0 已部署，
g7 重新执行 2 h 长稳 **PASS**：120 个采样、0 失败，FPS min 32.4 / mean 32.97，
帧龄 P95 max 23 ms（`evidence/e12-stability-2h.json`）。

### 2.3 P4 画面流有界队列与码率/分辨率自适应（2.4.0）

**原问题：** Backend 两条浏览器 WS 中继都按上游顺序 `await send_bytes`；慢链路
会阻塞读循环并向上游施加背压，旧帧在客户端/中继排队，表现为帧龄持续增大；
多观看端时一个慢客户端还会拖慢整个投屏泵。

**实现：**
- Agent 浏览器与项目预览两条中继都改为“最新帧单槽 + 独立发送任务”：
  上游读取永不等待慢客户端，新帧覆盖旧帧，旧元数据一并丢弃；单帧发送 5 s
  超时后主动断开，由前端重连；所有下行文本与帧共用发送锁。
- 前端每 2 s 上报真实绘制 `fps` 与平均帧龄（`stream_stats`，不触发接管、
  不要求控制租约）；BrowserService 按最差观看端调整：
  - 5 档：默认 → 质量×0.85/分辨率×0.8 → ×0.7/0.6 → ×0.55/0.4 → ×0.4/0.27；
  - 帧龄 > 450 ms，或 fps < 12 且帧龄 > 120 ms 时降级；
  - fps > 24 且帧龄 < 150 ms 持续 10 s 才升一档；静态页面低帧率不降级；
  - JPEG 质量下限 25，分辨率比例下限 0.3。
- 回归：`test_stream_profile_degrades_quality_and_resolution`、
  `test_stream_stats_degrades_to_slowest_client`。

**验证：** 真实 TCP 代理 2 Mbps / 50 ms RTT 的前端帧率、帧龄与点击延迟见
`03-acceptance.md` 与 `evidence/acceptance-weak-net-*.json`（2.4.0 / g8）。

### 2.4 真实弱网实测（2.4.0 / g8，TCP 限速代理 2 Mbps + 50 ms RTT）

链路：本机 TCP 代理 `127.0.0.1:8088 → 127.0.0.1:80`，单向带宽 2 Mbps、RTT 50 ms；
前端、API、WebSocket、帧流全部经过该代理。证据
`evidence/acceptance-weak-net-dynamic.json`、`acceptance-weak-net-click.json`。

| 指标 | 实测 | 目标 | 结论 |
| --- | --- | --- | --- |
| 首帧（含代理建链） | 1155.5 ms | ≤ 3000 ms（弱网） | PASS |
| 动态帧率（60 s，1876 帧） | 31.27 FPS | ≥ 10 FPS | PASS |
| 帧间隔 P95 / max | 61.93 ms / 365.9 ms（单次抖动） | 无持续堆积 | PASS |
| 帧龄 P95 / mean / max | 106 ms / 77.02 ms / 281 ms | ≤ 450 ms（不触发降级线） | PASS |
| 单帧大小 mean | 5,327.71 B | 自适应后不膨胀 | PASS |
| 点击→可见绘制 P95（100 次） | 216.5 ms（mean 163.89，max 243.8，missing=0） | ≤ 450 ms | PASS |
| 客户端 JS Heap | 19.3 → 20.5 MB | 无持续增长 | PASS |

说明：该链路的帧龄 P95（106 ms）与 fps（31.27）均未达到降级阈值
（帧龄 > 450 ms 或 fps < 12 且帧龄 > 120 ms），说明 2 Mbps / 50 ms 下无需牺牲画质；
自适应用于更差链路或慢客户端，其阈值/五档行为由单元测试覆盖（§2.3）。

### 2.5 8 小时长任务 + 空闲唤醒混合长稳（2.4.0 / g8）

探针：`computer_stability_probe.py --minutes 480 --idle-every-minutes 30 --idle-seconds 180 --heartbeat`；
证据：`evidence/e12-soak-partial-6h.json`（每 60 s 采样一次；每次空闲暂停 180 s
不采样；本次运行 6 h 19 min，354 个采样）。

- 混合负载：动态页面持续投屏 + 每分钟一次 Computer 内后台心跳（验证页面 JS
  长任务不受影响）+ 每 30 分钟关闭/重开浏览器面板（触发 180 s 空闲，验证 Sandbox
  不被回收、Session 可唤醒）。
- 运行时一致性：长稳使用的 backend/runner 2.4.0 与最终发布镜像的差异仅为数据库
  迁移 `9f8e7d6c5b4a`（启动时数据修复）与 ADR-06 默认项目绑定（只影响新会话创建）；
  浏览器中继、五档自适应、Computer/Runner 数据面代码相同。最终镜像由随后的一键
  验收再次覆盖首帧/帧率/点击/滚动/终端/弱网。
- 验收口径：FPS ≥ 20、帧龄 P95 ≤ 450 ms、Sandbox 全程 `ready`、心跳行数持续增长、
  idle 后 `wake_ms` 有值、结束后 `docker ps -a` 无孤儿容器、`failures=[]`。
- **结果：用户要求于 2026-12-07 07:59 提前结束采样（运行 6 h 19 min、354 采样），
  未达到 8 h 门槛，不计为 8 h PASS。** 实测 `fps` min 32.2 / mean 32.85，
  帧龄 P95 max 26.7 ms；12 次空闲 180 s 后唤醒为
  **116 / 128 / 104 / 123.9 / 115.2 / 109.7 / 145.9 / 219.0 / 128.0 / 221.8 /
  117.9 / 124.9 ms**；心跳 760 行；0 低帧率、0 采样错误、failures=[]。
  证据：`evidence/e12-soak-partial-6h.json`。2 h 长稳 PASS 仍以
  `evidence/e12-stability-2h.json` 为准；8 h 长稳列为发布限制。

## 3. 安全控制（最终发布）

| 控制 | 实现与实测 |
| --- | --- |
| 容器非 root | 镜像 `USER 1000:1000`（gem） |
| Capabilities | 主容器 `CapDrop=["ALL"]`；浏览器模板仅补 `CapAdd=["SYS_CHROOT"]`；无 privileged |
| no-new-privileges | `SecurityOpt` 固定 `no-new-privileges:true` |
| seccomp | Runner 注入 `backend/app/sandbox_runner/seccomp.json`：保留 Docker 默认允许集，**删除默认 `clone3` ERRNO 规则**并在首位放行 `clone/clone3/unshare/setns`；非 unconfined |
| Chromium 沙箱 | Chrome 启动参数无 `--no-sandbox`；zygote 处于独立 user/PID/net namespace；`Seccomp: 2`、`NoNewPrivs: 1` |
| 镜像可信 | 2.4.0 已推送本地 Registry，`COMPUTER_REQUIRE_IMAGE_DIGEST=true`，模板与部署均使用 `@sha256:` |
| Docker Socket | 仅 Runner 挂载；Computer / Backend / Frontend 不挂载 |
| 浏览器数据面 | 容器内 9300 仅监听容器网络；Runner Gateway 固定端口转发 |
| 浏览器令牌 | `sha256(SANDBOX_RUNNER_TOKEN:browser:sandbox:generation)`，只注入容器与 Runner |
| AIO API Key | 按 Sandbox + Generation 派生，仅 Runner Gateway 注入 |
| CDP / aiod / VNC | 不映射宿主端口；前端只经票据 + Gateway |
| local 模式 | 只允许 `127.0.0.1/localhost` + Backend 精确 Origin；阻断 8080/9222/9300/9310/8100/19999 等控制端口 |
| 网络边界 | Sandbox 网络 `internal`；唯一公网出口为 Runner 内 Egress Proxy（`gap-egress-proxy:9310`）；Shell/浏览器/子进程无直连宿主或公网路由 |
| 浏览器出口 | Agent 模式 Playwright 直接使用统一 Egress Proxy；代理重新解析 DNS、校验 IP 后连接已校验 IP |
| 文件边界 | 下载/上传只在 `/workspace`；路径规范化，拒绝 `..` 与绝对逃逸 |
| 存量卷迁移 | 一次性 root 辅助容器，无网络、只读 rootfs、CapDrop=ALL + 仅 CHOWN/DAC_OVERRIDE/FOWNER |
| 票据 | 访问票据带 Sandbox + Generation + 用途前缀；容器重建时按 Generation 撤销 |
| Browser Profile | 临时 BrowserContext，按会话隔离 Cookie；不持久化登录态 |
| 敏感内容 | 审计捕获复用 `redact_secrets`；浏览器动作值只记录长度；CDP URL `_mask_cdp`；Snapshot 不回传已填值 |
| 控制权 | 用户接管后 Agent 动作返回 `BrowserConfirmationRequired`；交还按数据库当前 lease 幂等释放，不覆盖他人新接管 |

### 3.1 最终安全复核命令与结果

```text
docker inspect gap-sbx-164-g8
→ CapAdd=["SYS_CHROOT"] CapDrop=["ALL"]
→ SecurityOpt=[no-new-privileges:true, seccomp={... "clone","clone3","unshare","setns" ALLOW ...}]
docker exec gap-sbx-164-g8 ps -eo args | grep chrome
→ 无 --no-sandbox；--remote-debugging-port=9222
docker exec gap-sbx-164-g8 curl :9222/json/version
→ 200 Chrome/146.0.7680.31
zygote 命名空间：user:[4026533357] pid:[4026533360] net:[4026533361]
init 命名空间：  user:[4026531837] pid:[4026532960] net:[4026532962]
```

> Generation 8 换代时已复核：模板 Digest 指向 2.4.0，旧支架容器已删除，
> Workspace Volume 保留（`/workspace` 文件哈希与 g7 一致）。
> 机器可读基线：`evidence/security-baseline-g8.json`（非 root、privileged=false、
> CapDrop=ALL + 仅 SYS_CHROOT、no-new-privileges、自定义 seccomp、无宿主端口映射、
> internal 网络 + `gap-egress-proxy`、cgroup pids/memory 限额、Chrome 无 --no-sandbox）。
> Runner 重建后 `attach_managed_networks()` 会校验并恢复 `gap-egress-proxy` 别名
> （缺失时断开重连；回归 `test_runner_reattach_restores_egress_proxy_alias`），
> 最终一键验收 `network` 8/8 PASS 且 E10 停/启 Runner 前后别名均存在。

### 3.2 E09 实测结果

- 无代理访问 `host.docker.internal:8000` / `172.17.0.1:8000` / 公网：
  DNS 失败或无路由；经 Egress Proxy 访问宿主/私网返回 403，公网 200。
- `127.0.0.1.nip.io:8080` → Shell 403；Browser `解析到回环地址，已拒绝`。
- `169.254.169.254.nip.io` → Shell 403；Browser `解析到 Link-local 地址，已拒绝`。
- local 浏览器：跳转 8080 `ERR_BLOCKED_BY_CLIENT`；`fetch` 8080 失败；
  WebSocket 6080 被关闭；iframe 8080 未到达 AIO nginx。
- 过期票据 / 跨 Workspace 票据 / 路径 `..`、`%2e%2e` / 旧 Generation 票据全部拒绝。
- 同一 Computer 两名成员 Cookie 隔离：A `e07=secretA`，B `cookie:none`。

## 4. 回滚演练（P7，发布级）

准备包：
- backend / runner：`general-agent-platform-backend:2.1.0`、
  `general-agent-platform-sandbox-runner:2.1.0`；旧包
  `:rollback-2.0.0`（对应 2.0.0 发布）。
- Computer 镜像：`2.0.0@sha256:8774769894117edab60e4b1b73dcfb82ca9a1f8dd2c5ed1306642841bf850aa2`。
- 数据库：`docker/backups/gap-rollback-20261206.sql`，
  238,022,365 字节，SHA-256
  `DAB72868CA41C73C8BFC7710201DFE9ED41AC338D0E0AAC4B493BB37BAFA0D2D`。
- 工作区清单：`/workspace` 25 个文件 SHA-256（含
  `goal-e11-report.md = ade02c20...397639`、`e06-once.txt` 1 行）。
- 迁移版本：最终 head `9f8e7d6c5b4a`；本轮新增 `b1c2d3e4f5a6`（Computer Runtime
  结构）与 `9f8e7d6c5b4a`（仅数据修复：退役未绑定 Computer 或 Sandbox
  非 ready/代际不一致的旧活动会话）。
- 回滚链路实测（真实 MySQL 8）：`test_migration_mysql.py` 3 passed，
  head → d7e8f9a0b1c2 → head 往返通过；期间修复 4 处历史/本轮迁移在 MySQL
  下的 downgrade 顺序缺陷（删除外键依赖索引报 1553），见
  `03-acceptance.md` §6 与 `evidence/migration-mysql-real.json`。

演练结果（2026-12-06 18:59:25 → 19:01:21，115.9 s）：
1. 确认无活动 Run，冻结写入。
2. 切回 2.0.0 `COMPUTER_IMAGE` + `COMPUTER_BROWSER_NO_SANDBOX=true`，
   使用 `:rollback-2.0.0` 镜像重建 backend / runner；
3. `/api/health` 200、admin 登录成功、既有 g5 仍 `ready`；
4. 在 Workspace 104 创建 2.0.0 Sandbox 135 g2，Chrome `--no-sandbox`、CDP 200，
   经 Egress 打开 `https://example.com`（标题 `Example Domain`）；
5. 恢复 2.1.0 发布镜像与 `COMPUTER_BROWSER_NO_SANDBOX=false`，重建后
   `/api/health` 200，耗时 69.1 s；随后前向升级 2.2.0/2.3.0（g6→g7）。
6. 未回灌数据库备份：schema head 未变化，新产物（g5/g6）与文件卷保留；
   备份仅用于灾难恢复。回滚期只创建演练用 2.0.0 Sandbox 135，未创建其他业务
   Sandbox；135 已删除。

## 5. 安全未验证项 / 发布限制

1. **长稳：** 2 h 已 PASS（2.3.0/g7，120 采样、0 失败，见 §2.2）；
   8 h 长任务 + 空闲唤醒在 2.4.0/g8 运行至 6 h 19 min（354 采样、0 失败）后
   按用户要求提前结束采样，未达到 8 h 门槛，不计为 PASS（§2.5、
   `e12-soak-partial-6h.json`）。
2. **弱网：** 已完成真实 TCP 2 Mbps / 50 ms 实测（§2.4、`acceptance-weak-net-*.json`），
   动态 31.27 FPS、点击 P95 216.5 ms；更差链路（< 2 Mbps 或 > 200 ms RTT）未实测。
3. **8 台同时运行未达成**：当前宿主仅准入 7 台（当时含既有 g6），第 8/9 台按
   资源不足结构化拒绝；这是容量事实，不是架构回退。
4. Docker 多租户共享宿主内核，不等价于 VM 隔离；需在部署评审中明确接受。
5. Browser Profile 为临时 Context，跨会话登录态不持久化。
6. 开发库回归测试若继承真实 `DATABASE_URL` 会写入生产库；验收必须显式使用
   隔离 SQLite（本轮已清理误写入的测试项目 / 容器 / 卷）。
7. 画面流已在 2.4.0 加入最新帧中继、前端质量上报和五档码率/分辨率自适应
   （§2.3）；真实弱网 SLO 以 §2.4 为准。

## 6. 新旧架构同宿主对照

旧记录来自同宿主上一轮 Computer Runtime PoC（`gap/computer-sandbox:1.0.1`，
`docs/historyFile/computer-runtime/09-performance-matrix.md`、`13b-screencast-2mbps.md`）
和本轮 g4/g5/g6 前端链路；旧全局 browser-service 没有前端 canvas 端到端数据，
因此 CDP 数据只作下界参考，不与前端帧龄混用。

| 维度 | 旧架构 / PoC 记录 | 新架构（2.2.0/g6 → 2.3.0/g7 → 2.4.0/g8） |
| --- | --- | --- |
| 任务完成 | PoC 工具级；Browser UI 未接生产 | E01–E11 真实 Agent/前端闭环（见 `03-acceptance.md`） |
| 浏览器进程位置 | 独立全局 browser-service 容器 | 项目 Computer 内 Chromium，与 Shell/文件/服务同容器 |
| 首帧 | PoC CDP 首帧 31–63 ms（不含前端） | 前端 Canvas 首帧 P95 184.79 ms（g8，LAN，50 次）；弱网 1155.5 ms |
| 动态帧率 | CDP 无限速 60 FPS；2 Mbps 18.99 FPS | 前端 LAN 32.37 FPS（g8）；2 Mbps 31.27 FPS（g8） |
| 点击延迟 | CDP 截图 P95 79 ms @0 RTT / 250 ms @50 ms RTT | 前端点击→绘制 P95 47.2 ms（LAN，g8）/ 216.5 ms（2 Mbps） |
| 终端 | 控制通道 P95 15 ms @0 / 94 ms @50 ms RTT | 前端终端 P95 30.8 ms（LAN，g8，100 次） |
| 2 h 内存 | 容器 695.9 → 729.2 MiB（+4.8%，未趋平） | g7 2 h 与 g8 6 h 19 min 曲线见 §2.2/§2.5 |
| 长稳失败 | 2 h 1438 轮 0 失败（PoC 周期调用） | 2.3.0 首两轮长稳发现并修复两处会话回收缺陷；最终结果见 §2.2/§2.5 |
| 失败语义 | 全局服务不可达时存在宿主回退风险 | 结构化错误；无宿主 Chromium / 旧服务回退 |
| 安全 | PoC hardened；默认仍为旧架构 | Digest 固定、CapDrop=ALL + 仅 SYS_CHROOT、无 --no-sandbox、internal 网络 + Egress |

> 新旧数据口径不同（CDP vs 前端 Canvas、不同测试页面/视口），只用于识别重大回归；
> 不能把旧 CDP 指标当作新前端 SLO 的直接基线。
