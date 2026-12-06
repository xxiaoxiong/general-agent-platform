# Phase 0 PoC 采集器使用说明

`backend/scripts/computer_poc.py` 是 Phase 0 的真实容器采集器，不使用 Mock。

## 1. 运行

```bash
cd backend
python -m scripts.computer_poc \
  --image ghcr.io/agent-infra/sandbox:1.11.0 \
  --json-out ../docs/computer-runtime/poc-results.json \
  --report-out ../docs/computer-runtime/02-aio-poc-report.md
```

可选参数：

| 参数 | 说明 |
|---|---|
| `--image` | 被测镜像（默认 `ghcr.io/agent-infra/sandbox:1.11.0`） |
| `--volume` | Workspace Volume 名（默认 `gap-poc-workspace`；定制镜像复验用独立 Volume，避免 root-only 旧文件） |
| `--browser-no-sandbox` | 向容器注入 `BROWSER_NO_SANDBOX=--no-sandbox`；仅在宿主禁用非特权 user namespace 时使用，报告中必须记录为浏览器沙箱降级 |
| `--json-out` | 原始结果 JSON（镜像 Digest、检查项、延迟、资源） |
| `--report-out` | Markdown 报告 |
| `--keep` | 保留容器与 Volume 以便人工复核 |
| `--timeout` | Daemon 就绪等待秒数 |

定制镜像复验示例：

```bash
cd backend
python -m scripts.computer_poc \
  --image general-agent-platform/computer-sandbox:1.0.0 \
  --browser-no-sandbox \
  --volume gap-poc-workspace-custom \
  --json-out ../docs/computer-runtime/poc-results-hardened.json \
  --report-out ../docs/computer-runtime/02b-custom-image-hardened-poc.md
```

## 2. 安全档位逐级尝试

脚本按以下顺序尝试，第一个真正启动且 `api_ready=true` 的档位即为结果：

1. `hardened_readonly`：`--read-only` + `CapDrop=ALL` + `no-new-privileges` +
   `ShmSize=2g` + tmpfs；
2. `hardened`：同上但不加 `--read-only`（定制镜像实测通过）；
3. `official_seccomp_unconfined`：仅在官方镜像无法启动时尝试
   `seccomp=unconfined`，并在报告中标注为**安全差距**；
4. `official_nonroot`：官方镜像 UID 1000（gem）启动；
5. `official_docker_default`：官方 README 的 root 启动方式，作为最后兜底并标注差距。

脚本不会为了“跑通”自动接受 `privileged`；也不会无条件放宽安全配置。
`/run` 以 `mode=1777` 挂载，因为 AIO 非 root 需要创建 `/run/user/<uid>`。

## 3. 采集项

- 镜像：ID、RepoDigests、架构、大小、User、Entrypoint/CMD、Ports、Labels；
- Daemon：`/v1/sandbox` 健康、`/openapi.json`、启动耗时；
- 安全：`id`、`CapEff/Seccomp/NoNewPrivs`、RootFS 写入行为、`/dev/shm`；
- 镜像 `HEALTHCHECK`：等待 Docker health 变为 `healthy`（`none` 记 partial，
  `unhealthy` 记 fail）；`1.0.0` 因脚本 CRLF 曾失败，修复版必须在 PoC 中复验；
- 一体化：Shell 写文件 / Files API 读 / Shell 再读、容器内项目服务 + Browser 访问、
  公网访问、CDP 信息、noVNC、桌面进程、浏览器下载落至 `/workspace`；
- 生命周期：Daemon 重启、容器重建、Workspace 持久化；
- 性能：Shell / File / Browser Info 的 P50/P95；`docker stats` 资源；
- 未执行项：RTT/带宽/并发/长稳等单列，不填假数据。

## 4. 结果判读

- 只有容器真实启动且 `api_ready=true`，后续检查才有意义；
- 任一检查为 `fail/partial` 都必须保留原始输出，不允许改写为“通过”；
- 报告中的 `not_executed` 列表是采用决策的硬约束：未完成网络/长稳测试前，
  不得把 `computer-*` 模板用于生产；
- 下载用例通过容器内 HTTP 服务 + CDP `Browser.setDownloadBehavior` 触发；
  由于 `/tmp` 是 tmpfs，`docker cp` 写入会被挂载层遮蔽，脚本改为 base64 经
  `docker exec` 写入容器（该问题曾导致一次 `actual_download_dir=unknown`，已修复）。

## 5. 性能子集采集

除功能 PoC 外，`backend/scripts/computer_perf.py` 提供可重复的性能子集：

```bash
cd backend
python -m scripts.computer_perf \
  --image general-agent-platform/computer-sandbox:1.0.1 \
  --browser-no-sandbox --volume gap-perf-workspace --soak-seconds 120 \
  --json-out ../docs/computer-runtime/perf-results.json \
  --report-out ../docs/computer-runtime/09-performance-matrix.md
```

- 0/50/100ms RTT 由本地 WebSocket 延迟代理注入（每方向 rtt/2）；
- 点击延迟 = CDP 点击 → 截图哈希变化（含截图轮询，不等价 Browser UI 首帧）；
- 终端延迟 = WebSocket 输入 → 命令输出；
- 核对 innerWidth/Height × DPR 与截图实际像素；
- CDP `Page.startScreencast` 首帧延迟（Browser UI 首帧下界参考，不含前端渲染）；
- `--width/--height` 可切换 `DISPLAY_WIDTH/DISPLAY_HEIGHT` 做分辨率矩阵；
- `--concurrency 4,8` 启动 N 个独立 CDP 页面并发点击（用 160×160 裁剪截图，
  避免全屏 PNG 编码自身成为瓶颈）；
- 稳定性默认 120s；`--soak-seconds 7200` 执行 2h 长稳并自动切换报告标题；
- 明确不在本脚本内：Browser UI 画面链路的端到端 FPS / 帧龄 / 丢帧（CDP 帧流
  由第 7 节单独采集）、前端 canvas 渲染与 2Mbps 端到端限速。

## 6. 模板资源占用采集

`backend/scripts/computer_resource_profiles.py` 分别启动三档真实容器：

```bash
cd backend
python -m scripts.computer_resource_profiles \
  --computer-image gap/computer-sandbox:1.0.0 --browser-no-sandbox \
  --json-out ../docs/computer-runtime/12-resource-profiles.json \
  --report-out ../docs/computer-runtime/12-resource-profiles.md
```

- Basic：`workspace-sandbox` 镜像；
- Browser：`computer-sandbox` + `DISABLE_VNC=true`（实测无 Xvnc 进程）；
- Full：`computer-sandbox` 默认（Xvnc / XFCE / noVNC）；
- 每档在就绪稳定 30s 后采空闲值，再执行标准负载并采负载后值；
- `docker stats --no-stream` 为瞬时采样，只用于模板相对成本对照。

长稳期间可另起旁路采样（每 5 分钟写入 JSONL），用于检查内存/进程数是否持续增长：

```bash
cd backend
python -m scripts.computer_resource_sampler \
  --container <运行中的容器名> --interval-seconds 300 \
  --duration-seconds 7200 \
  --out ../docs/computer-runtime/perf-2h-resources.jsonl
```

## 7. Browser UI 上游链路（CDP screencast）性能

`backend/scripts/browser_screencast_perf.py` 直接消费 CDP 帧流，测量 Browser UI
必须处理的首帧、持续 FPS、码率、帧间隔/帧龄与慢客户端 ack 背压：

```bash
cd backend
python -m scripts.browser_screencast_perf \
  --image gap/computer-sandbox:1.0.1 --browser-no-sandbox \
  --seconds 30 --slow-seconds 15 --ack-delay-ms 300 \
  --json-out ../docs/computer-runtime/screencast-results.json \
  --report-out ../docs/computer-runtime/13-screencast-perf.md

# 2Mbps 限速（本地 WebSocket 带宽代理）
python -m scripts.browser_screencast_perf \
  --image gap/computer-sandbox:1.0.1 --browser-no-sandbox \
  --seconds 30 --slow-seconds 0 --limit-kbps 2000 \
  --json-out ../docs/computer-runtime/screencast-2mbps.json \
  --report-out ../docs/computer-runtime/13b-screencast-2mbps.md
```

> 该结果不包含前端 canvas 渲染，不得替代 Browser UI 端到端 FPS；它证明 CDP
> 数据面能提供多少帧、多少码率，以及慢客户端是否产生背压。限速代理按消息
> 字节数计算发送截止时间并反复续睡（Windows 默认事件循环定时器粒度约 15.6ms，
> 单次 `asyncio.sleep(29ms)` 可能只睡约 16ms，会让 2Mbps 限速失效）；报告中
> 的 `proxy_stats` 给出代理收到的字节数与累计 sleep，用于证明限速链路真实生效。
> 2Mbps 结论以 30s 采样为准，并与无限制基线对照。

## 8. 与自动化测试的关系

- `backend/tests/test_computer_runtime.py` 覆盖控制面单元逻辑；
- `test_agent_runtime_durable.py::test_alembic_migration_upgrade_downgrade` 覆盖迁移
  升级/回滚；
- 真实 AIO 容器的功能/安全/性能证据只来自本脚本；两者不能互相替代。
