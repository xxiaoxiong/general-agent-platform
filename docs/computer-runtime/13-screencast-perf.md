# CDP screencast 数据面性能（Browser UI 上游链路）

> 生成时间：2026-12-04T09:11:48+00:00  
> 镜像：`gap/computer-sandbox:1.0.1`（sha256:2a52fd028e7b…）  
> 本报告测量 CDP 帧流，不包含前端 canvas 渲染；不得替代 Browser UI 端到端 FPS。

## 1. 首帧

- `Page.startScreencast` → 第一个 `Page.screencastFrame`：`78.0` ms；首帧 5463 bytes。

## 2. 正常客户端

- 采样时长：`30.0` s；帧数：`1799`；FPS：`59.97`；
- 估算码率：`2620.7` kbps；帧大小 P50：`5463` bytes；最大：`5463` bytes；
- 帧间隔 P50：`16.0` ms；帧龄 P50：`4.1` ms（参考值）。

## 3. 慢客户端（延迟 ack）

- ack 延迟：`300.0` ms；时长：`15.08` s；帧数：`49`；FPS：`3.25`；
- 估算码率：`142.0` kbps。

> 收帧速率下降说明 CDP 在等待 ack 时产生背压；是否丢帧/积压需结合 `everyNthFrame` 与浏览器实现判定。

## 4. 结论

- 无限速链路下 CDP 可稳定输出 60 FPS、约 2.6 Mbps（1280×800 JPEG q60 纯色动画，
  帧大小恒定 5463 B，属于偏低码率场景）；
- 慢客户端把 ack 延迟到 300ms 后，收帧降到 3.25 FPS / 142 kbps，帧间隔 312ms，
  说明 CDP screencast 是 ack 驱动的背压链路，Browser UI 前端必须及时 ack；
- 本数据是 Browser UI 的上游下界，不含前端 canvas 渲染与网络 RTT；
  2Mbps 受限链路结果见 `13b-screencast-2mbps.md`。

