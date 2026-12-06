"""CDP screencast 数据面性能采集（Browser UI 的上游链路，任务书 §7.3 / §12.2）。

测量内容（真实 Chromium + 真实 CDP WebSocket）：

- 首帧：`Page.startScreencast` → 第一个 `Page.screencastFrame`；
- 持续帧率：动画页面下 N 秒内收到的帧数 / 实际时长；
- 帧龄：`metadata.timestamp` 与本地接收时间的差（受宿主/容器时钟影响，仅参考）；
- 慢客户端：先正常 ack，再故意延迟 ack，比较两个阶段的收帧速率；
- 码率：按帧 base64 大小估算（不含 WebSocket/网络开销）。

明确边界：本脚本不渲染前端 canvas，不替代 `@agent-infra/browser-ui` 的端到端
FPS；它测量的是 Browser UI 必须消费的 CDP 帧流。运行前需要真实 Computer
容器（与 `computer_perf.py` 相同的 `--image/--host-port/--cdp-port` 参数）。
"""
from __future__ import annotations

import argparse
import asyncio
import js
import sys
import time

import websockets

from scripts import computer_poc as poc
from scripts.computer_perf import HEADERS, CdpClient, sleep_until


class BandwidthProxy:
    """本地 WebSocket 带宽限制代理：按消息字节数计算发送截止时间并续睡。"""

    def __init__(self, upstream: str, limit_kbps: float) -> None:
        self.upstream = upstream
        self.limit_kbps = max(1.0, float(limit_kbps))
        self.server = None
        # 代理自身计数：用于证明限速链路真实生效（不能只看客户端估算）
        self.stats = {
            "upstream_messages": 0, "upstream_bytes": 0,
            "delivered_messages": 0, "slept_seconds": 0.0,
        }

    async def start(self) -> str:
        self.server = await websockets.serve(
            self._handle, "127.0.0.1", 0, max_size=None, ping_interval=None,
        )
        port = self.server.sockets[0].getsockname()[1]
        return f"ws://127.0.0.1:{port}"

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

    async def _handle(self, client) -> None:
        async with websockets.connect(
            self.upstream, additional_headers=HEADERS,
            max_size=None, ping_interval=None,
        ) as upstream:
            async def client_to_upstream():
                try:
                    async for message in client:
                        await upstream.send(message)
                except Exception:  # noqa: BLE001
                    pass
                finally:
                    await upstream.close()

            async def upstream_to_client():
                next_at = time.monotonic()
                try:
                    async for message in upstream:
                        size = len(message) if isinstance(message, bytes) else len(message.encode())
                        self.stats["upstream_messages"] += 1
                        self.stats["upstream_bytes"] += size
                        next_at = max(next_at, time.monotonic()) + (
                            size * 8 / (self.limit_kbps * 1000)
                        )
                        self.stats["slept_seconds"] += next_at - time.monotonic()
                        # 绝对时间点续睡：Windows 定时器粒度会让单次短 sleep 提前返回
                        await sleep_until(next_at)
                        await client.send(message)
                        self.stats["delivered_messages"] += 1
                except Exception:  # noqa: BLE001
                    pass
                finally:
                    await client.close()

            await asyncio.gather(
                client_to_upstream(), upstream_to_client(),
                return_exceptions=True,
            )


ANIMATION = """
document.body.style.margin='0';
document.body.innerHTML='<div id="sc" style="position:fixed;inset:0;background:#fff"></div>';
let t=0;
function frame(){
  t=(t+7)%256;
  document.getElementById('sc').style.background=`rgb(${t},${255-t},128)`;
  requestAnimationFrame(frame);
}
requestAnimationFrame(frame);
"""


async def _open(cdp_url: str):
    ws = await websockets.connect(
        cdp_url, additional_headers=HEADERS, max_size=None, ping_interval=None,
    )
    client = CdpClient(ws)
    await client.attach_page()
    await client.call("Page.enable")
    await client.call("Runtime.evaluate", {
        "expression": ANIMATION, "returnByValue": True,
    })
    return ws, client


def _frame_bytes(frame: dict) -> int:
    data = str(frame.get("data") or "")
    return int(len(data) * 3 / 4)


async def _measure_phase(
    ws, session_id: str, seconds: float, ack_delay_ms: float,
) -> dict:
    started = time.monotonic()
    frames = 0
    first_at = None
    ages: list[float] = []
    sizes: list[int] = []
    intervals: list[float] = []
    last_at = None
    while time.monotonic() - started < seconds:
        remaining = seconds - (time.monotonic() - started)
        try:
            raw = await asyncio.wait_for(ws.recv(), max(0.1, remaining))
        except asyncio.TimeoutError:
            break
        message = json.loads(raw)
        if message.get("method") != "Page.screencastFrame":
            continue
        frame = message.get("params") or {}
        now = time.monotonic()
        if first_at is None:
            first_at = now
        if last_at is not None:
            intervals.append((now - last_at) * 1000)
        last_at = now
        frames += 1
        sizes.append(_frame_bytes(frame))
        timestamp = (frame.get("metadata") or {}).get("timestamp")
        if timestamp:
            age = (time.time() - float(timestamp)) * 1000
            if 0 <= age < 60000:
                ages.append(age)
        if ack_delay_ms > 0:
            await asyncio.sleep(ack_delay_ms / 1000.0)
        await ws.send(json.dumps({
            "id": 900000 + frames,
            "method": "Page.screencastFrameAck",
            "params": {"sessionId": frame.get("sessionId")},
            "sessionId": session_id,
        }))
    elapsed = max(0.001, time.monotonic() - started)
    total_bytes = sum(sizes)
    return {
        "seconds": round(elapsed, 2),
        "frames": frames,
        "fps": round(frames / elapsed, 2),
        "first_frame_ms": (
            round((first_at - started) * 1000, 2) if first_at is not None else None
        ),
        "ack_delay_ms": ack_delay_ms,
        "bitrate_kbps": round(total_bytes * 8 / elapsed / 1000, 1),
        "frame_bytes_p50": round(sorted(sizes)[len(sizes) // 2], 1) if sizes else 0,
        "frame_bytes_max": max(sizes) if sizes else 0,
        "frame_interval_p50_ms": (
            round(sorted(intervals)[len(intervals) // 2], 1) if intervals else None
        ),
        "frame_age_p50_ms": (
            round(sorted(ages)[len(ages) // 2], 1) if ages else None
        ),
    }


async def measure(
    cdp_url: str, seconds: float, slow_seconds: float, ack_delay_ms: float,
    limit_kbps: float = 0.0,
) -> dict:
    proxy = None
    measured_url = cdp_url
    if limit_kbps > 0:
        proxy = BandwidthProxy(cdp_url, limit_kbps)
        measured_url = await proxy.start()
    ws = None
    client = None
    try:
        ws, client = await _open(measured_url)
        # 首帧单独测量，避免被后续阶段平均掉
        first, first_seconds = await client.call_until_event(
            "Page.startScreencast",
            {"format": "jpeg", "quality": 60, "maxWidth": 1280, "maxHeight": 800},
            "Page.screencastFrame", timeout=20,
        )
        await client.call("Page.stopScreencast", timeout=10)
        first_frame = {
            "first_frame_ms": round(first_seconds * 1000, 2),
            "frame_bytes": _frame_bytes(first),
        }

        # 正常阶段
        await client.call("Page.startScreencast", {
            "format": "jpeg", "quality": 60, "maxWidth": 1280, "maxHeight": 800,
        }, timeout=10)
        normal = await _measure_phase(ws, client.session_id, seconds, 0)
        await client.call("Page.stopScreencast", timeout=10)

        # 慢客户端阶段：延迟 ack，比较收帧速率
        slow = None
        if slow_seconds > 0:
            await client.call("Page.startScreencast", {
                "format": "jpeg", "quality": 60, "maxWidth": 1280, "maxHeight": 800,
            }, timeout=10)
            slow = await _measure_phase(
                ws, client.session_id, slow_seconds, ack_delay_ms)
            await client.call("Page.stopScreencast", timeout=10)
        return {
            "first_frame": first_frame, "normal": normal, "slow_client": slow,
            "limit_kbps": limit_kbps,
            "proxy_stats": proxy.stats if proxy is not None else None,
        }
    finally:
        if client is not None:
            await client.close()  # 同时关闭本次测量创建的 page target
        elif ws is not None:
            await ws.close()
        if proxy is not None:
            await proxy.stop()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", default="gap/computer-sandbox:1.0.1")
    parser.add_argument("--volume", default="gap-screencast-workspace")
    parser.add_argument("--browser-no-sandbox", action="store_true")
    parser.add_argument("--seconds", type=float, default=30.0)
    parser.add_argument("--slow-seconds", type=float, default=15.0)
    parser.add_argument("--ack-delay-ms", type=float, default=300.0)
    parser.add_argument("--limit-kbps", type=float, default=0.0,
                        help="可选：本地 WebSocket 带宽上限（如 2000 表示 2Mbps）")
    parser.add_argument("--host-port", type=int, default=18088)
    parser.add_argument("--cdp-port", type=int, default=19228)
    parser.add_argument("--json-out", default="")
    parser.add_argument("--report-out", default="")
    args = parser.parse_args()

    poc.docker("volume", "create", args.volume)
    container = f"gap-screencast-{int(time.time())}"
    started = poc.start_container(
        args.image, container, args.volume, readonly=False,
        seccomp_unconfined=False, shm="2g", cpus="2", memory="4g",
        cap_drop=True, no_new_privileges=True,
        host_port=args.host_port, cdp_port=args.cdp_port,
        browser_no_sandbox=args.browser_no_sandbox,
    )
    if not started.get("ok"):
        print(json.dumps({"error": started.get("error")}, ensure_ascii=False))
        return 1
    base = started["api_base"]
    ready, _seconds, detail = poc.wait_api(base, timeout=180, container=container)
    if not ready:
        print(json.dumps({"error": f"未就绪：{detail}"}, ensure_ascii=False))
        poc.docker("rm", "-f", container, timeout=60)
        return 1
    try:
        info = poc._api(base, "GET", "v1/browser/info", timeout=30)
        cdp_url = str((poc._unwrap(info.json()) or {}).get("cdp_url") or "")
        if not cdp_url:
            raise RuntimeError("CDP 地址不可用")
        result = asyncio.run(measure(
            cdp_url, args.seconds, args.slow_seconds,
            args.ack_delay_ms, args.limit_kbps,
        ))
        resources = poc.sample_resources(container)
    finally:
        poc.docker("rm", "-f", container, timeout=60)

    payload = {
        "generated_at": poc.now_iso(),
        "image": poc.image_info(args.image),
        "container": started,
        "result": result,
        "resources": resources,
    }
    if args.json_out:
        import os

        os.makedirs(os.path.dirname(os.path.abspath(args.json_out)), exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
    if args.report_out:
        _write_report(args.report_out, payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _write_report(path: str, payload: dict) -> None:
    import os

    result = payload["result"]
    lines = [
        "# CDP screencast 数据面性能（Browser UI 上游链路）",
        "",
        f"> 生成时间：{payload['generated_at']}  ",
        f"> 镜像：`{payload['image']['image']}`（{payload['image']['id'][:19]}…）  ",
        "> 本报告测量 CDP 帧流，不包含前端 canvas 渲染；不得替代 Browser UI 端到端 FPS。",
        "",
        "## 1. 首帧",
        "",
        f"- `Page.startScreencast` → 第一个 `Page.screencastFrame`："
        f"`{result['first_frame']['first_frame_ms']}` ms；"
        f"首帧 {result['first_frame']['frame_bytes']} bytes。",
        "",
        "## 2. 正常客户端",
        "",
        f"- 采样时长：`{result['normal']['seconds']}` s；帧数：`{result['normal']['frames']}`；"
        f"FPS：`{result['normal']['fps']}`；"
        + (f"带宽上限：`{result['limit_kbps']}` kbps；"
           if result.get("limit_kbps") else ""),
        f"- 估算码率：`{result['normal']['bitrate_kbps']}` kbps；"
        f"帧大小 P50：`{result['normal']['frame_bytes_p50']}` bytes；"
        f"最大：`{result['normal']['frame_bytes_max']}` bytes；",
        f"- 帧间隔 P50：`{result['normal']['frame_interval_p50_ms']}` ms；"
        f"帧龄 P50：`{result['normal']['frame_age_p50_ms']}` ms（参考值）。",
        "",
    ]
    stats = result.get("proxy_stats")
    if stats:
        lines += [
            "### 限速代理计数",
            "",
            f"- 上游消息：`{stats['upstream_messages']}` 条 / "
            f"`{stats['upstream_bytes']}` bytes；"
            f"已投递：`{stats['delivered_messages']}` 条；"
            f"累计 sleep：`{round(stats['slept_seconds'], 2)}` s。",
            "",
        ]
    slow = result.get("slow_client")
    if slow:
        lines += [
            "## 3. 慢客户端（延迟 ack）",
            "",
            f"- ack 延迟：`{slow['ack_delay_ms']}` ms；时长：`{slow['seconds']}` s；"
            f"帧数：`{slow['frames']}`；FPS：`{slow['fps']}`；",
            f"- 估算码率：`{slow['bitrate_kbps']}` kbps。",
            "",
            "> 收帧速率下降说明 CDP 在等待 ack 时产生背压；是否丢帧/积压需结合"
            " `everyNthFrame` 与浏览器实现判定。",
            "",
        ]
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    sys.exit(main())
