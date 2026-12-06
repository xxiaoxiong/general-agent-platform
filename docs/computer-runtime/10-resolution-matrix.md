# Computer Runtime 分辨率矩阵（性能子集）

> 日期：2026-12-04；镜像：`gap/computer-sandbox:1.0.1`（AIO 1.11.0）；
> 安全档位：`hardened`（非 root / CapDrop=ALL / no-new-privileges / 默认 seccomp）。
>
> 本轮测分辨率对 CDP 点击、终端往返、视口/DPR、4/8 并发与资源的影响。
> 1920/2560 为修复 RTT 注入定时器精度后的重跑值（Windows 默认事件循环粒度
> 约 15.6ms，旧的单次 `asyncio.sleep(25ms)` 会提前返回，RTT 被低估）；
> CDP 帧流 FPS/帧龄/慢客户端与 2Mbps 限速见 `13-screencast-perf.md` /
> `13b-screencast-2mbps.md`，前端 canvas 端到端渲染仍未执行。

## 1. 视口 / DPR / 截图核对

| 请求分辨率 | 远端 inner | DPR | 截图实际像素 | 一致 |
|---|---|---|---|---|
| 1280×1024（默认） | 1280×937 | 1 | 1280×937 | 是 |
| 1920×1080 | 1920×993 | 1 | 1920×993 | 是 |
| 2560×1440 | 2560×1353 | 1 | 2560×1353 | 是 |

说明：宽度与请求一致；高度比请求少 87px，来自 X11 窗口装饰/浏览器顶部区域。
截图尺寸 = inner × DPR，未发现低分辨率放大冒充高清。

## 2. CDP 点击 → 截图可见变化 P95

| 分辨率 | 0ms | 50ms RTT | 100ms RTT |
|---|---|---|---|
| 1280×937 | 79ms | 250ms | 438ms |
| 1920×993 | 62ms | 265ms | 438ms |
| 2560×1353 | 110ms | 281ms | 469ms |

> 该延迟包含全屏截图轮询，不等价 Browser UI 首帧/帧龄；RTT 由本地
> WebSocket 双向延迟代理注入（修复后的绝对截止时间续睡，保证注入值不被
> Windows 定时器粒度截短）。P95 使用最近秩法（小样本取最大值）。

## 3. 终端输入 → 输出 P95

| 分辨率 | 0ms | 50ms RTT | 100ms RTT |
|---|---|---|---|
| 1280×937 | 15ms | 94ms | 203ms |
| 1920×993 | 16ms | 79ms | 203ms |
| 2560×1353 | 16ms | 93ms | 187ms |

> 0ms 往返 P50 通常低于 5ms；P95 的 15–16ms 为宿主调度抖动，与分辨率无关。

## 4. 4/8 并发点击（独立 CDP 页面）

| 分辨率 | 4 并发 P95 | 8 并发 P95 | 失败 worker |
|---|---|---|---|
| 1280×937 | 94ms | 63ms | 0 |
| 1920×993 | 79ms | 78ms | 0 |
| 2560×1353 | 94ms | 63ms | 0 |

> 并发测量用 160×160 裁剪截图判定点击生效，避免 8 路全屏 PNG 编码成为
> 瓶颈；不等价 Browser UI 全帧渲染并发。1280 档由 2h 长稳轮次采集，见
> `09-performance-matrix.md`。

## 5. 资源（每轮采样）

| 分辨率 | CPU | 内存 | PIDs |
|---|---|---|---|
| 1280×937（2h 长稳后） | 1.91% | 728.9MiB / 4GiB | 199 |
| 1920×993（矩阵轮次） | 9.00% | 635.0MiB / 4GiB | 189 |
| 2560×1353（矩阵轮次） | 6.74% | 657.0MiB / 4GiB | 197 |

> CPU 为瞬时 `docker stats` 采样，受启动/渲染阶段影响；不作为容量承诺。
> Basic / Browser / Full 模板对照见 `12-resource-profiles.md`。

## 6. 证据与未执行项

- 原始 JSON：`perf-results.json`（1280）、`perf-1920x1080.json`、
  `perf-2560x1440.json`；
- 方法与限制见 `09-performance-matrix.md` 与 `03-poc-harness.md`；
- 未执行：Browser UI 前端 canvas 端到端 FPS/帧龄/丢帧、真实公网 RTT 与
  2Mbps 组合、noVNC 画面输入延迟；CDP 帧流与本地 2Mbps 限速见
  `13-screencast-perf.md` / `13b-screencast-2mbps.md`。
