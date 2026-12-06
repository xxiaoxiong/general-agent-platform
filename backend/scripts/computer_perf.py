#!/usr/bin/env python3
"""Computer Runtime 真实性能子集采集（任务书 §4.4）。

测量内容（全部为真实容器 + 真实 CDP/终端 WebSocket）：
1. 0/50/100ms 注入 RTT 下：CDP 点击 → 截图可见变化的 P50/P95；
2. 0/50/100ms 注入 RTT 下：终端输入 → 命令输出的 P50/P95；
3. 远端视口 / DPR 与截图实际像素尺寸核对（禁止伪高清）；
4. 可选 4/8 并发：N 个独立 CDP 页面同时点击的可见变化延迟；
5. 稳定性采样（默认 120s，可用 `--soak-seconds 7200` 执行 2 小时）：Shell /
   Browser info 周期调用、失败计数、资源。

明确不宣称完成：Browser UI 前端 canvas 渲染的端到端 FPS / 帧龄 / 丢帧；CDP
帧流、慢客户端与 2Mbps 限速由 `browser_screencast_perf.py` 单独执行。
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import math
import os
import statistics
import struct
import sys
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import parse_qs
from urllib.parse import urlsplit as poc_urlsplit

import websockets

from scripts import computer_poc as poc

HEADERS = {"X-AIO-API-Key": poc.API_KEY}

RESET_PAGE = """
document.body.style.margin = '0';
document.body.style.background = '#ffffff';
document.body.innerHTML = '<div id="perf" style="width:100vw;height:100vh;background:#ffffff"></div>';
document.getElementById('perf').onclick = () => {
  document.getElementById('perf').style.background = '#123456';
};
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


async def sleep_until(deadline: float) -> None:
    """睡眠到绝对时间点。

    Windows 默认事件循环的定时器粒度约 15.6ms：单次 ``asyncio.sleep(0.029)``
    可能只睡 ~16ms 甚至立即返回。注入 RTT / 限速必须反复续睡到 deadline，
    否则短延迟会被系统性低估。
    """
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        await asyncio.sleep(remaining)


def png_size(data: bytes) -> tuple[int, int]:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


def sha(data: str) -> str:
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def summarize(values: list[float]) -> dict:
    ordered = sorted(values)
    # 最近秩法：ceil(0.95 * n) - 1；小样本时 P95 取最大值而不是最小值。
    rank = max(0, math.ceil(len(ordered) * 0.95) - 1)
    return {
        "samples": len(values),
        "p50_ms": round(statistics.median(values), 2),
        "p95_ms": round(ordered[min(rank, len(ordered) - 1)], 2),
        "min_ms": round(min(values), 2),
        "max_ms": round(max(values), 2),
    }


class DelayProxy:
    """双向延迟 WebSocket 代理：每方向 sleep rtt/2，用于模拟网络 RTT。"""

    def __init__(self, upstream: str, rtt_ms: int) -> None:
        self.upstream = upstream
        self.delay = max(0.0, rtt_ms / 2000.0)
        self.server = None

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
                        if self.delay:
                            await sleep_until(time.monotonic() + self.delay)
                        await upstream.send(message)
                except Exception:  # noqa: BLE001
                    pass
                finally:
                    try:
                        await upstream.close()
                    except Exception:  # noqa: BLE001
                        pass

            async def upstream_to_client():
                try:
                    async for message in upstream:
                        if self.delay:
                            await sleep_until(time.monotonic() + self.delay)
                        await client.send(message)
                except Exception:  # noqa: BLE001
                    pass
                finally:
                    try:
                        await client.close()
                    except Exception:  # noqa: BLE001
                        pass

            await asyncio.gather(
                client_to_upstream(), upstream_to_client(),
                return_exceptions=True,
            )


class CdpClient:
    def __init__(self, ws) -> None:
        self.ws = ws
        self._id = 0
        self.session_id = ""
        self.target_id = ""

    async def call(self, method: str, params: dict | None = None, timeout: float = 30.0) -> dict:
        self._id += 1
        request_id = self._id
        payload = {
            "id": request_id, "method": method, "params": params or {},
        }
        if self.session_id:
            payload["sessionId"] = self.session_id
        await self.ws.send(json.dumps(payload))
        while True:
            reply = json.loads(await asyncio.wait_for(self.ws.recv(), timeout))
            if reply.get("id") != request_id:
                continue
            if "error" in reply:
                raise RuntimeError(f"CDP {method} 失败：{reply['error']}")
            return reply.get("result") or {}

    async def attach_page(self) -> str:
        target = await self.call("Target.createTarget", {"url": "about:blank"})
        self.target_id = str(target["targetId"])
        attached = await self.call("Target.attachToTarget", {
            "targetId": self.target_id, "flatten": True,
        })
        self.session_id = str(attached["sessionId"])
        return self.target_id

    async def call_until_event(
        self, method: str, params: dict, event: str, timeout: float = 15.0,
    ) -> tuple[dict, float]:
        """发送命令并等待指定事件（首帧可能在命令响应前到达，不能先读完响应）。"""
        self._id += 1
        request_id = self._id
        payload = {"id": request_id, "method": method, "params": params}
        if self.session_id:
            payload["sessionId"] = self.session_id
        started = time.monotonic()
        await self.ws.send(json.dumps(payload))
        while True:
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                raise asyncio.TimeoutError(f"等待 CDP 事件 {event} 超时")
            reply = json.loads(await asyncio.wait_for(
                self.ws.recv(), max(0.1, remaining)))
            if reply.get("id") == request_id and "error" in reply:
                raise RuntimeError(f"CDP {method} 失败：{reply['error']}")
            if reply.get("method") == event:
                return reply.get("params") or {}, time.monotonic() - started

    async def close(self) -> None:
        # 关闭本次测量创建的 page target，避免长稳/多次采样累积大量渲染进程
        session_id = self.session_id
        try:
            if self.target_id:
                self.session_id = ""  # Target.closeTarget 是 browser 级命令
                await self.call(
                    "Target.closeTarget", {"targetId": self.target_id}, timeout=10)
        except Exception:  # noqa: BLE001 target 已关闭或连接中断
            pass
        finally:
            self.session_id = session_id
        await self.ws.close()


async def _click_once(
    client: CdpClient, width: int, height: int, *, clip: dict | None = None,
) -> tuple[float, tuple[int, int] | None]:
    """点击页面中心并通过截图变化确认可见生效；返回 (延迟 ms, 截图像素)。

    ``clip`` 用于并发测量：只截取点击区域（如 160×160），避免 8 路全屏
    PNG 编码把 CDP 连接拖到超时。
    """
    shot_params = {"format": "png"}
    if clip:
        shot_params["clip"] = clip
    await client.call("Runtime.evaluate", {
        "expression": (
            "document.getElementById('perf').style.background='#ffffff';"
            "document.getElementById('perf').onclick=()=>{"
            "document.getElementById('perf').style.background='#123456';};"
        ),
        "returnByValue": True,
    })
    await asyncio.sleep(0.05)
    before = (await client.call("Page.captureScreenshot", shot_params))["data"]
    baseline = sha(before)
    started = time.monotonic()
    for event_type in ("mousePressed", "mouseReleased"):
        await client.call("Input.dispatchMouseEvent", {
            "type": event_type, "x": width // 2, "y": height // 2,
            "button": "left", "clickCount": 1,
        })
    screenshot_pixels = None
    deadline = started + 6.0
    while time.monotonic() < deadline:
        shot = (await client.call("Page.captureScreenshot", shot_params))["data"]
        if sha(shot) != baseline:
            screenshot_pixels = png_size(base64.b64decode(shot))
            return (time.monotonic() - started) * 1000, screenshot_pixels
        await asyncio.sleep(0.01)
    raise RuntimeError("点击后 6s 内未见可见变化")


async def click_visible_latency(
    cdp_url: str, rtt_ms: int, samples: int,
) -> tuple[dict, dict]:
    proxy = None
    url = cdp_url
    if rtt_ms > 0:
        proxy = DelayProxy(cdp_url, rtt_ms)
        url = await proxy.start()
    try:
        ws = await websockets.connect(
            url, additional_headers=HEADERS, max_size=None, ping_interval=None,
        )
        client = CdpClient(ws)
        await client.attach_page()
        await client.call("Runtime.evaluate", {
            "expression": RESET_PAGE, "returnByValue": True,
        })
        metrics = json.loads((await client.call("Runtime.evaluate", {
            "expression": (
                "JSON.stringify({w:innerWidth,h:innerHeight,dpr:devicePixelRatio})"
            ),
            "returnByValue": True,
        }))["result"]["value"])
        width = int(metrics["w"]) or 1280
        height = int(metrics["h"]) or 800
        latencies: list[float] = []
        screenshot_pixels = None
        for _ in range(samples):
            latency, pixels = await _click_once(client, width, height)
            latencies.append(latency)
            if screenshot_pixels is None:
                screenshot_pixels = pixels
        await client.close()
        result = summarize(latencies)
        result.update({
            "rtt_ms": rtt_ms,
            "viewport": {"width": width, "height": height},
            "dpr": metrics.get("dpr"),
            "screenshot_pixels": (
                {"width": screenshot_pixels[0], "height": screenshot_pixels[1]}
                if screenshot_pixels else None
            ),
        })
        return result, metrics
    finally:
        if proxy is not None:
            await proxy.stop()


async def first_frame_latency(cdp_url: str) -> dict:
    """CDP screencast 首帧延迟（Browser UI 首帧的下界参考，不含前端渲染）。"""
    ws = await websockets.connect(
        cdp_url, additional_headers=HEADERS, max_size=None, ping_interval=None,
    )
    client = CdpClient(ws)
    try:
        await client.attach_page()
        await client.call("Runtime.evaluate", {
            "expression": RESET_PAGE, "returnByValue": True,
        })
        frame, seconds = await client.call_until_event(
            "Page.startScreencast",
            {"format": "jpeg", "quality": 50, "maxWidth": 1280, "maxHeight": 800},
            "Page.screencastFrame",
        )
        try:
            await client.call("Page.stopScreencast", timeout=10)
        except Exception:  # noqa: BLE001 页面关闭不影响已采样值
            pass
        return {
            "first_frame_ms": round(seconds * 1000, 2),
            "frame_bytes": len(str(frame.get("data") or "")),
            "note": "CDP screencast 首帧，不含 Browser UI/前端 canvas 渲染",
        }
    finally:
        await client.close()


async def concurrent_click_latency(
    cdp_url: str, concurrency: int, samples: int,
) -> dict:
    """N 个独立 CDP 页面同时点击，测量并发下的可见变化延迟。"""

    async def worker(index: int) -> dict:
        try:
            ws = await websockets.connect(
                cdp_url, additional_headers=HEADERS,
                max_size=None, ping_interval=None,
            )
            client = CdpClient(ws)
            await client.attach_page()
            await client.call("Runtime.evaluate", {
                "expression": RESET_PAGE, "returnByValue": True,
            })
            metrics = json.loads((await client.call("Runtime.evaluate", {
                "expression": "JSON.stringify({w:innerWidth,h:innerHeight})",
                "returnByValue": True,
            }))["result"]["value"])
            width = int(metrics["w"]) or 1280
            height = int(metrics["h"]) or 800
            clip = {
                "x": max(0, width // 2 - 80), "y": max(0, height // 2 - 80),
                "width": 160, "height": 160, "scale": 1,
            }
            latencies = []
            for _ in range(samples):
                latency, _pixels = await _click_once(
                    client, width, height, clip=clip)
                latencies.append(latency)
            await client.close()
            return {
                "worker": index, "latencies": latencies,
                "latency": summarize(latencies),
            }
        except Exception as exc:  # noqa: BLE001
            return {"worker": index, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}

    started = time.monotonic()
    workers = await asyncio.gather(*(worker(i) for i in range(concurrency)))
    wall = time.monotonic() - started
    all_latencies = [
        value for item in workers for value in item.get("latencies", [])
    ]
    return {
        "concurrency": concurrency,
        "samples_per_worker": samples,
        "failed_workers": [w for w in workers if w.get("error")],
        "workers": workers,
        "aggregate": summarize(all_latencies) if all_latencies else {},
        "wall_seconds": round(wall, 2),
    }


async def terminal_latency(
    upstream: str, rtt_ms: int, samples: int,
) -> dict:
    proxy = None
    url = upstream
    if rtt_ms > 0:
        proxy = DelayProxy(upstream, rtt_ms)
        url = await proxy.start()
    try:
        async with websockets.connect(
            url, additional_headers=HEADERS, max_size=None, ping_interval=None,
        ) as ws:
            await asyncio.sleep(0.8)
            try:
                while True:
                    await asyncio.wait_for(ws.recv(), timeout=0.2)
            except asyncio.TimeoutError:
                pass
            latencies: list[float] = []
            for _ in range(samples):
                token = f"PMARK{uuid.uuid4().hex[:8]}"
                started = time.monotonic()
                await ws.send(json.dumps({
                    "type": "input", "data": f"echo {token}\n",
                }))
                seen = 0
                deadline = started + 8.0
                while time.monotonic() < deadline:
                    try:
                        message = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
                    except asyncio.TimeoutError:
                        break
                    if message.get("type") != "output":
                        continue
                    seen += str(message.get("data") or "").count(token)
                    if seen >= 2:
                        break
                if seen < 2:
                    raise RuntimeError(f"终端 {rtt_ms}ms RTT 下未看到命令输出")
                latencies.append((time.monotonic() - started) * 1000)
        result = summarize(latencies)
        result["rtt_ms"] = rtt_ms
        return result
    finally:
        if proxy is not None:
            await proxy.stop()


async def soak_test(base: str, seconds: float, interval: float = 5.0) -> dict:
    started = time.monotonic()
    samples = 0
    failures: list[str] = []
    latencies: list[float] = []
    while time.monotonic() - started < seconds:
        round_started = time.monotonic()
        samples += 1
        try:
            response = await asyncio.to_thread(
                poc._api, base, "POST", "v1/bash/exec",
                json_body={
                    "command": "echo soak", "exec_dir": "/workspace",
                    "async_mode": False, "timeout": 20,
                },
                timeout=30,
            )
            if response.status_code >= 400:
                failures.append(f"shell HTTP {response.status_code}")
            info = await asyncio.to_thread(
                poc._api, base, "GET", "v1/browser/info", timeout=30,
            )
            if info.status_code >= 400:
                failures.append(f"browser HTTP {info.status_code}")
            latencies.append((time.monotonic() - round_started) * 1000)
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{type(exc).__name__}: {str(exc)[:120]}")
        elapsed = time.monotonic() - round_started
        await asyncio.sleep(max(0.0, interval - elapsed))
    return {
        "requested_seconds": seconds,
        "samples": samples,
        "failures": failures[:10],
        "failure_count": len(failures),
        "latency": summarize(latencies) if latencies else {},
    }


def write_report(path: str, payload: dict) -> None:
    matrix = payload["matrix"]
    run_mode = payload["run_mode"]
    hardened = (
        run_mode.get("cap_drop") and run_mode.get("no_new_privileges")
        and not run_mode.get("readonly")
        and not run_mode.get("seccomp_unconfined")
    )
    lines = [
        "# Computer Runtime 性能子集实测（任务书 §4.4 子集）",
        "",
        f"> 生成时间：{payload['generated_at']}  ",
        f"> 镜像：`{payload['image']['image']}`（{payload['image']['id'][:19]}…）  ",
        f"> 请求分辨率：`{payload.get('requested_display') or '镜像默认'}`  ",
        f"> 安全档位：`{'hardened' if hardened else 'custom'}`，容器用户 "
        f"`{run_mode.get('container_user') or payload['image'].get('user')}`  ",
        "> 说明：本报告只声明实际执行的子集；未执行项见文末，不得用推断替代。",
        "",
        "## 1. 点击 → 可见变化（CDP，注入 RTT）",
        "",
        "| 注入 RTT | 样本 | P50 (ms) | P95 (ms) | min | max |",
        "|---|---|---|---|---|---|",
    ]
    for item in matrix["click"]:
        lines.append(
            f"| {item['rtt_ms']}ms | {item['samples']} | {item['p50_ms']} | "
            f"{item['p95_ms']} | {item['min_ms']} | {item['max_ms']} |"
        )
    dpr = matrix["viewport"]
    lines += [
        "",
        "## 2. 视口 / DPR 核对",
        "",
        f"- 远端 innerWidth×innerHeight：`{dpr['viewport']['width']}×"
        f"{dpr['viewport']['height']}`",
        f"- devicePixelRatio：`{dpr['dpr']}`",
        f"- 截图实际像素：`{dpr['screenshot_pixels']}`",
        f"- 判定：`{'一致' if dpr['pixels_match'] else '不一致'}`"
        "（截图尺寸应等于 inner 尺寸 × DPR）",
        f"- CDP screencast 首帧：`{json.dumps(dpr.get('first_frame'), ensure_ascii=False)}`",
        "  （不含 Browser UI/前端 canvas 渲染，只作为下界参考）",
        "",
        "## 3. 终端输入 → 输出（注入 RTT）",
        "",
        "| 注入 RTT | 样本 | P50 (ms) | P95 (ms) | min | max |",
        "|---|---|---|---|---|---|",
    ]
    for item in matrix["terminal"]:
        lines.append(
            f"| {item['rtt_ms']}ms | {item['samples']} | {item['p50_ms']} | "
            f"{item['p95_ms']} | {item['min_ms']} | {item['max_ms']} |"
        )
    lines += [
        "",
        "> 0ms RTT 下终端往返低于 5ms，按两位小数显示为 0.0；原始值见 JSON。",
        "> 终端延迟是控制通道输入→输出，不包含 noVNC 画面编码/解码。",
        "",
    ]
    concurrency = matrix.get("concurrency") or []
    lines += ["", "## 4. 并发点击（独立 CDP 页面）", ""]
    if not concurrency:
        lines.append("- 本次未启用（`--concurrency 4,8` 可执行）。")
    else:
        lines += [
            "| 并发 | 每 worker 样本 | 失败 worker | 聚合 P50 (ms) | 聚合 P95 (ms) | wall (s) |",
            "|---|---|---|---|---|---|",
        ]
        for item in concurrency:
            aggregate = item.get("aggregate") or {}
            lines.append(
                f"| {item['concurrency']} | {item['samples_per_worker']} | "
                f"{len(item.get('failed_workers') or [])} | "
                f"{aggregate.get('p50_ms', '-')} | {aggregate.get('p95_ms', '-')} | "
                f"{item['wall_seconds']} |"
            )
        lines.append(
            "> 并发测量使用 160×160 裁剪截图判定点击生效，避免 8 路全屏 PNG "
            "编码自身成为瓶颈；不等价于 Browser UI 全帧渲染并发。"
        )
    soak = payload["soak"]
    soak_title = "长时间稳定性" if soak["requested_seconds"] >= 3600 else "短时稳定性"
    lines += [
        "",
        f"## 5. {soak_title}",
        "",
        f"- 时长：`{soak['requested_seconds']}` s；采样轮次：`{soak['samples']}`；"
        f"失败：`{soak['failure_count']}`",
        f"- 周期调用往返：`{json.dumps(soak['latency'], ensure_ascii=False)}`",
        f"- 资源（结束前）：`{json.dumps(payload['resources'], ensure_ascii=False)}`",
        "",
        "## 6. 未执行项（不得用推断替代）",
        "",
    ]
    if soak["requested_seconds"] < 7200:
        lines.append("- ≥2 小时长稳、内存泄漏曲线；")
    lines += [
        "- Browser UI 端到端画面渲染 FPS / 帧龄 / 丢帧率 / 慢客户端积压"
        "（CDP 帧流见 13/13b）；",
        "- 2Mbps 端到端限速（CDP 帧流限速见 13b）；",
        "- noVNC 桌面画面的输入延迟（本轮只测 CDP 与终端控制通道）。",
        "",
        "> 点击延迟包含截图轮询与注入 RTT，不等价于 Browser UI 首帧/帧龄指标；",
        "> 终端延迟包含 RTT 与 shell 执行；阈值需在目标网络与前端链路就绪后重新测量。",
    ]
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", default="gap/computer-sandbox:1.0.0")
    parser.add_argument("--volume", default="gap-perf-workspace")
    parser.add_argument("--browser-no-sandbox", action="store_true")
    parser.add_argument("--samples", type=int, default=6)
    parser.add_argument("--concurrency", default="", help="逗号分隔的并发级别，如 4,8")
    parser.add_argument("--concurrency-samples", type=int, default=3)
    parser.add_argument("--soak-seconds", type=float, default=120.0)
    parser.add_argument("--width", type=int, default=0)
    parser.add_argument("--height", type=int, default=0)
    parser.add_argument("--host-port", type=int, default=18087)
    parser.add_argument("--cdp-port", type=int, default=19227)
    parser.add_argument("--json-out", default="")
    parser.add_argument("--report-out", default="")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()
    concurrency_levels = [
        int(item) for item in args.concurrency.split(",") if item.strip()
    ]

    poc.docker("volume", "create", args.volume)
    container = f"gap-perf-{int(time.time())}"
    extra_env = {}
    if args.width > 0 and args.height > 0:
        extra_env = {
            "DISPLAY_WIDTH": str(args.width),
            "DISPLAY_HEIGHT": str(args.height),
        }
    started = poc.start_container(
        args.image, container, args.volume, readonly=False,
        seccomp_unconfined=False, shm="2g", cpus="2", memory="4g",
        cap_drop=True, no_new_privileges=True,
        host_port=args.host_port, cdp_port=args.cdp_port,
        browser_no_sandbox=args.browser_no_sandbox,
        extra_env=extra_env,
    )
    if not started["ok"]:
        print(json.dumps({"error": started["error"]}, ensure_ascii=False))
        return 1
    base = started["api_base"]
    ready, seconds, detail = poc.wait_api(base, timeout=180, container=container)
    if not ready:
        print(json.dumps({"error": f"未就绪 {detail}"}, ensure_ascii=False))
        return 1

    image = poc.image_info(args.image)
    try:
        info = poc._api(base, "GET", "v1/browser/info", timeout=30)
        data = poc._unwrap(info.json()) or {}
        cdp_url = str(data.get("cdp_url") or "")
        terminal_url = (
            poc._unwrap(poc._api(base, "GET", "v1/shell/terminal-url", timeout=30).json())
            or ""
        )
        if not cdp_url or not terminal_url:
            raise RuntimeError("CDP 或终端地址不可用")
        parsed_terminal = poc_urlsplit(str(terminal_url))
        session_id = (parse_qs(parsed_terminal.query).get("session_id") or [""])[0]
        if not session_id:
            raise RuntimeError("终端 URL 缺少 session_id")
        terminal_upstream = (
            f"ws://{parsed_terminal.netloc}/v1/shell/ws?session_id={session_id}"
        )

        async def run_matrix():
            click = []
            terminal = []
            viewport = {}
            concurrency_results = []
            for rtt in (0, 50, 100):
                click_item, metrics = await click_visible_latency(
                    cdp_url, rtt, args.samples,
                )
                if rtt == 0:
                    pixels = click_item.get("screenshot_pixels") or {"width": 0, "height": 0}
                    expected_w = round(metrics["w"] * metrics["dpr"])
                    expected_h = round(metrics["h"] * metrics["dpr"])
                    viewport = {
                        **click_item,
                        "pixels_match": (
                            pixels["width"] == expected_w
                            and pixels["height"] == expected_h
                        ),
                        "expected_pixels": {
                            "width": expected_w, "height": expected_h,
                        },
                    }
                click.append(click_item)
                terminal.append(await terminal_latency(
                    terminal_upstream, rtt, args.samples,
                ))
            try:
                viewport["first_frame"] = await first_frame_latency(cdp_url)
            except Exception as exc:  # noqa: BLE001 首帧失败不阻断其他指标
                viewport["first_frame"] = {"error": f"{type(exc).__name__}: {exc}"}
            for level in concurrency_levels:
                concurrency_results.append(
                    await concurrent_click_latency(
                        cdp_url, level, args.concurrency_samples,
                    )
                )
            return click, terminal, viewport, concurrency_results

        click, terminal, viewport, concurrency_results = asyncio.run(run_matrix())
        if args.soak_seconds > 0:
            soak = asyncio.run(soak_test(base, args.soak_seconds))
        else:
            soak = {
                "requested_seconds": 0, "samples": 0, "failures": [],
                "failure_count": 0, "latency": {},
            }
        resources = poc.sample_resources(container)
    finally:
        if not args.keep:
            poc.docker("rm", "-f", container, timeout=60)

    payload = {
        "generated_at": now_iso(),
        "image": image,
        "run_mode": started,
        "requested_display": (
            f"{args.width}x{args.height}" if args.width and args.height else ""
        ),
        "matrix": {
            "click": click,
            "terminal": terminal,
            "viewport": viewport,
            "concurrency": concurrency_results,
        },
        "soak": soak,
        "resources": resources,
    }
    if args.json_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_out)), exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
    if args.report_out:
        write_report(args.report_out, payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
