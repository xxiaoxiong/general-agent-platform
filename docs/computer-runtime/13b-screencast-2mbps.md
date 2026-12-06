# CDP screencast 数据面性能（Browser UI 上游链路）

> 生成时间：2026-12-04T09:12:29+00:00  
> 镜像：`gap/computer-sandbox:1.0.1`（sha256:2a52fd028e7b…）  
> 本报告测量 CDP 帧流，不包含前端 canvas 渲染；不得替代 Browser UI 端到端 FPS。

## 1. 首帧

- `Page.startScreencast` → 第一个 `Page.screencastFrame`：`63.0` ms；首帧 5463 bytes。

## 2. 正常客户端

- 采样时长：`30.02` s；帧数：`570`；FPS：`18.99`；带宽上限：`2000.0` kbps；
- 估算码率：`829.9` kbps；帧大小 P50：`5463` bytes；最大：`5463` bytes；
- 帧间隔 P50：`47.0` ms；帧龄 P50：`148.0` ms（参考值）。

### 限速代理计数

- 上游消息：`1156` 条 / `4383240` bytes；已投递：`1156` 条；累计 sleep：`17.53` s。

## 3. 结论与限制

- 2 Mbps 限速链路下 CDP screencast 为 18.99 FPS / 829.9 kbps，帧间隔 47ms，
  帧龄 148ms；链路未被跑满（低于 2000 kbps 上限），也未出现连接失败或无限积压；
- 与无限速基线（60 FPS / 2621 kbps）相比，受限链路帧率下降到约 1/3；
- 代理计数显示 30s 内累计 sleep 17.53s，证明限速器真实生效（早期版本在
  Windows 上因 15.6ms 定时器粒度导致 29ms 单次 sleep 提前返回、限速失效，
  已改为绝对截止时间续睡）；
- FPS 低于理论上限（2000 kbps ÷ 5463 B ≈ 45 FPS）的原因：CDP screencast
  在收到 `Page.screencastFrameAck` 后才产生下一帧，帧传输（29ms）+ 浏览器
  下一次采样 tick 串行叠加，形成 ack 往返节拍；
- 本结果不代表真实公网 2 Mbps + RTT 的 Browser UI 端到端表现，前端 canvas
  渲染与真实网络仍需单独验收。

