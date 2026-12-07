"""内置浏览器远程投屏网络性能探针（真实 WebSocket 客户端）。

与 ``browser_perf_probe.py``（服务进程内测量）互补：
- 客户端在独立容器中通过 Browser Service WebSocket 接收 JPEG、发送鼠标输入；
- 可在客户端容器用 ``tc netem`` 注入 RTT / 带宽限制，测量 input→visible 延迟；
- 可与慢客户端同时订阅，验证慢订阅者不阻塞正常订阅者。

使用真实预览会话（项目 Preview URL）或测试页面；本脚本不修改生产配置。
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import time
from pathlib import Path
from typing import Any

import httpx
import websockets


def percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * q))))
    return ordered[position]


class FrameSink:
    def __init__(self, *, slow_ms: float = 0.0) -> None:
        self.frames: list[tuple[float, str, int]] = []
        self.last_bytes = b""
        self.slow_ms = slow_ms
        self.closed = False

    async def run(self, ws) -> None:
        try:
            async for message in ws:
                if isinstance(message, str):
                    continue
                digest = hashlib.sha1(message).hexdigest()
                self.frames.append((time.perf_counter(), digest, len(message)))
                self.last_bytes = message
                if self.slow_ms:
                    await asyncio.sleep(self.slow_ms / 1000)
        except Exception:  # noqa: BLE001 连接关闭/被服务端隔离
            self.closed = True

    def count(self) -> int:
        return len(self.frames)

    def last_digest(self) -> str:
        return self.frames[-1][1] if self.frames else ""


async def wait_quiet(sink: FrameSink, quiet_ms: float = 120, limit_ms: float = 1500) -> None:
    started = time.perf_counter()
    last = sink.count()
    changed = started
    while (time.perf_counter() - started) * 1000 < limit_ms:
        await asyncio.sleep(0.01)
        current = sink.count()
        if current != last:
            last = current
            changed = time.perf_counter()
        elif (time.perf_counter() - changed) * 1000 >= quiet_ms:
            return


async def click_and_measure(ws, sink: FrameSink, x: float, y: float) -> float | None:
    before = sink.last_digest()
    started = time.perf_counter()
    payload = {"control_owner": "user", "lease_version": 1}
    await ws.send(json.dumps({"type": "mouse", "action": "down", "x": x, "y": y, **payload}))
    await ws.send(json.dumps({"type": "mouse", "action": "up", "x": x, "y": y, **payload}))
    deadline = started + 3.0
    while time.perf_counter() < deadline:
        if sink.last_digest() and sink.last_digest() != before:
            return (sink.frames[-1][0] - started) * 1000
        await asyncio.sleep(0.002)
    return None


def _find_element(snapshot: dict, name: str) -> dict | None:
    for item in snapshot.get("elements") or []:
        if name in str(item.get("name") or "") and item.get("rect"):
            return item
    return None


async def run(args) -> dict:
    headers = {"Authorization": f"Bearer {args.token}"}
    result: dict[str, Any] = {"target": args.url, "mode": args.mode}
    async with httpx.AsyncClient(base_url=args.http_base, headers=headers, timeout=60) as client:
        session_id = f"perfws_{int(time.time() * 1000)}"
        created = await client.post("/sessions", json={
            "session_id": session_id, "url": args.url, "mode": args.mode,
            "viewport": {"width": 1280, "height": 800},
        })
        if created.status_code >= 400:
            result["error"] = f"创建会话失败 {created.status_code}: {created.text[:300]}"
            return result
        result["session"] = created.json()
        await client.post(f"/sessions/{session_id}/control", json={
            "control_owner": "user", "control_lease_version": 1,
        })
        ws_url = f"{args.ws_base}/sessions/{session_id}/stream?token={args.token}"
        async with websockets.connect(ws_url, max_size=None, ping_interval=None) as ws:
            sink = FrameSink()
            reader = asyncio.create_task(sink.run(ws))
            slow_task = slow_ws = None
            if args.slow_client_ms > 0:
                slow_ws = await websockets.connect(ws_url, max_size=None, ping_interval=None)
                slow_sink = FrameSink(slow_ms=args.slow_client_ms)
                slow_task = asyncio.create_task(slow_sink.run(slow_ws))
            try:
                await asyncio.sleep(0.6)
                snapshot = await client.post(f"/sessions/{session_id}/snapshot", json={})
                if snapshot.status_code >= 400:
                    result["error"] = f"Snapshot 失败 {snapshot.status_code}"
                    return result
                data = snapshot.json()
                first = _find_element(data, "分类柱状图") or _find_element(data, "趋势折线图")
                second = _find_element(data, "趋势折线图") or _find_element(data, "分类柱状图")
                if not first or not second:
                    result["error"] = "页面缺少可切换图表按钮"
                    result["elements"] = data.get("elements")
                    return result
                result["frame_pixels"] = {"bytes": len(sink.last_bytes)}
                result["frame_samples"] = sink.count()
                rounds = []
                for round_index in range(args.rounds):
                    latencies: list[float] = []
                    failures = 0
                    for index in range(args.clicks):
                        await wait_quiet(sink)
                        target = first if index % 2 == 0 else second
                        rect = target["rect"]
                        x = rect["x"] + rect["width"] / 2
                        y = rect["y"] + rect["height"] / 2
                        latency = await click_and_measure(ws, sink, x, y)
                        if latency is None:
                            failures += 1
                        else:
                            latencies.append(latency)
                    rounds.append({
                        "samples": len(latencies), "failures": failures,
                        "p50_ms": round(percentile(latencies, 0.50), 1),
                        "p95_ms": round(percentile(latencies, 0.95), 1),
                        "p99_ms": round(percentile(latencies, 0.99), 1),
                        "max_ms": round(max(latencies), 1) if latencies else None,
                    })
                    print(f"[click] round {round_index + 1}: {rounds[-1]}")
                result["click_rounds"] = rounds
                result["slow_client"] = {
                    "enabled": bool(args.slow_client_ms),
                    "delay_ms": args.slow_client_ms,
                    "frames": (slow_sink.count() if args.slow_client_ms else 0),
                    "closed_by_server": bool(slow_sink.closed if args.slow_client_ms else False),
                }
            finally:
                if slow_ws is not None:
                    await slow_ws.close()
                await ws.close()
                await client.delete(f"/sessions/{session_id}")
                await asyncio.sleep(0.1)
                reader.cancel()
                if slow_task is not None:
                    slow_task.cancel()
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    # 在 Workspace Computer 容器内运行时为 127.0.0.1:9300；从 Runner Gateway
    # 侧测量时显式传入对应地址（旧全局 browser-service 已下线）。
    parser.add_argument("--http-base", default="http://127.0.0.1:9300")
    parser.add_argument("--ws-base", default="ws://127.0.0.1:9300")
    parser.add_argument("--token", required=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--mode", default="preview", choices=("preview", "agent"))
    parser.add_argument("--clicks", type=int, default=100)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--slow-client-ms", type=float, default=0.0)
    parser.add_argument("--out", default="/tmp/browser-perf-ws.json")
    args = parser.parse_args()
    result = asyncio.run(run(args))
    Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2),
                              encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("click_rounds") and not result.get("error") else 1


if __name__ == "__main__":
    raise SystemExit(main())
