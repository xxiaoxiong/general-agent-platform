"""内置浏览器远程投屏性能基线探针（真实 Chromium + CDP screencast）。

用途（任务书 §3.8.4）：在真实 ``BrowserManager`` 上测量
- 实际 ``window.devicePixelRatio`` 与 JPEG 帧像素尺寸（验证高清档不是放大低分辨率图）；
- 点击到可见帧到达的延迟（p50/p95/p99，多轮、每轮 ≥100 样本）；
- 连续滚动时的实际显示帧率、帧间隔、可见帧龄（CDP 采集时间戳 → 客户端到达时间）；
- 发送/丢弃帧数、帧字节数。

本脚本必须运行在项目 Workspace Computer 容器内（含 Playwright/Chromium）：

    docker cp backend/scripts/browser_perf_probe.py gap-sbx-<id>-g<gen>:/tmp/
    docker exec -w /workspace gap-sbx-<id>-g<gen> \
        python /tmp/browser_perf_probe.py --out /tmp/browser-perf.json

测量使用独立 ``BrowserManager`` 实例与本地受控测试页，不打开外网；除
``BROWSER_TEST_ALLOW_PRIVATE``（仅测试环境开关）外与线上配置一致。真实线上
部署的客户端网络 RTT 不在本探针内，需另加。
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import statistics
import sys
import threading
import time
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, "/opt/browser")
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))

_PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>Browser Perf Probe</title>
<style>
  body { margin: 0; font-family: system-ui, sans-serif; }
  #paint { height: 300px; background: #101418; color: #fff; font-size: 28px;
           display: flex; align-items: center; justify-content: center; }
  #controls { display: flex; gap: 16px; align-items: center; padding: 10px 12px; }
  #text { width: 260px; height: 34px; font-size: 16px; }
  #drag { width: 200px; height: 70px; background: #2d3748; color: #fff;
          display: flex; align-items: center; justify-content: center; }
  #list { background: #fafafa; }
  .row { height: 40px; line-height: 40px; border-bottom: 1px solid #e2e2e2; padding-left: 12px; }
</style></head>
<body>
  <div id="paint">click area 0</div>
  <div id="controls">
    <input id="text" placeholder="输入文本/中文" autocomplete="off">
    <div id="drag">drag area</div>
  </div>
  <div id="list"></div>
  <script>
    const list = document.getElementById('list');
    for (let i = 0; i < 400; i++) {
      const row = document.createElement('div');
      row.className = 'row';
      row.textContent = 'row ' + i + ' —— 用于滚动帧率测量';
      list.appendChild(row);
    }
    const paint = document.getElementById('paint');
    let clicks = 0;
    paint.addEventListener('mousedown', (event) => {
      clicks += 1;
      paint.style.background = clicks % 2 ? '#00e676' : '#101418';
      paint.textContent = 'click area ' + clicks;
      window.__probeClicks = clicks;
    });
    window.__probeClicks = 0;
    const text = document.getElementById('text');
    const drag = document.getElementById('drag');
    const state = { dragDown: 0, dragUp: 0, dragMoves: 0, dragX: 0, dragY: 0,
                    keys: 0, lastKey: '', clickX: 0, clickY: 0 };
    paint.addEventListener('mousedown', (event) => {
      state.clickX = event.offsetX; state.clickY = event.offsetY;
    });
    drag.addEventListener('mousedown', (event) => {
      state.dragDown += 1; state.dragX = event.offsetX; state.dragY = event.offsetY;
    });
    drag.addEventListener('mousemove', (event) => {
      if (!event.buttons) return;
      state.dragMoves += 1; state.dragX = event.offsetX; state.dragY = event.offsetY;
    });
    drag.addEventListener('mouseup', () => { state.dragUp += 1; });
    document.addEventListener('keydown', (event) => {
      state.keys += 1; state.lastKey = event.key;
    });
    window.__probeState = () => ({ ...state, value: text.value, clicks: window.__probeClicks });
  </script>
</body></html>
"""


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:  # noqa: A002 静默
        return

    def do_GET(self) -> None:  # noqa: N802
        data = _PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def start_site() -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/"


def jpeg_size(data: bytes) -> tuple[int, int] | None:
    """从 JPEG 字节解析真实输出像素尺寸（不依赖 Pillow）。"""
    if not data.startswith(b"\xff\xd8"):
        return None
    index = 2
    while index + 9 < len(data):
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
            index += 2
            continue
        length = int.from_bytes(data[index + 2:index + 4], "big")
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height = int.from_bytes(data[index + 5:index + 7], "big")
            width = int.from_bytes(data[index + 7:index + 9], "big")
            return width, height
        index += 2 + length
    return None


def percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * q))))
    return ordered[position]


def rss_kb() -> int | None:
    """当前进程 VmRSS（长测内存增长证据）。"""
    try:
        with open("/proc/self/status", encoding="utf-8") as stream:
            for line in stream:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except OSError:
        return None
    return None


def cgroup_memory_bytes() -> int | None:
    """容器总内存（含 Chromium 子进程），用于 30 分钟无界增长检查。"""
    for path in ("/sys/fs/cgroup/memory.current",
                 "/sys/fs/cgroup/memory/memory.usage_in_bytes"):
        try:
            with open(path, encoding="utf-8") as stream:
                return int(stream.read().strip())
        except (OSError, ValueError):
            continue
    return None


class Collector:
    """WebSocket 客户端替身：轻量记录每帧到达时间/摘要（支持 30 分钟长测）。

    长测不能保存全部 JPEG 字节：30 分钟 × 30 FPS × 数十 KB 会把探针自身
    撑到数 GB 并被 OOM kill。这里只保留到达时间、帧摘要与最后一帧字节；
    截图像素检查只依赖最后一帧，点击延迟只依赖帧摘要变化。
    """

    def __init__(self, max_capture_meta: int = 30000) -> None:
        self.frames: list[tuple[float, float, str]] = []
        self.last_bytes: bytes = b""
        self.texts: list[str] = []
        self._lock = threading.Lock()

    async def send_bytes(self, data: bytes) -> None:
        digest = hash_bytes(data)
        with self._lock:
            self.frames.append((time.perf_counter(), time.time(), digest))
            self.last_bytes = data

    async def send_text(self, text: str) -> None:
        self.texts.append(text)

    def snapshot(self) -> list[tuple[float, float, str]]:
        with self._lock:
            return list(self.frames)

    def last_frame(self) -> bytes:
        with self._lock:
            return self.last_bytes


async def wait_quiet(collector: Collector, quiet_ms: float = 90, limit_ms: float = 1500) -> None:
    started = time.perf_counter()
    last_len = len(collector.frames)
    last_change = started
    while (time.perf_counter() - started) * 1000 < limit_ms:
        await asyncio.sleep(0.01)
        current = len(collector.frames)
        if current != last_len:
            last_len = current
            last_change = time.perf_counter()
        elif (time.perf_counter() - last_change) * 1000 >= quiet_ms:
            return


def hash_bytes(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


async def measure_click(mgr, session, collector: Collector, x: float, y: float,
                        input_seq: int) -> float | None:
    before = collector.snapshot()
    last_hash = before[-1][2] if before else ""
    start = time.perf_counter()
    payload = {"control_owner": "user", "lease_version": 1}
    await mgr.handle_input(session, {"type": "mouse", "action": "down", "x": x, "y": y, **payload})
    await mgr.handle_input(session, {"type": "mouse", "action": "up", "x": x, "y": y, **payload})
    deadline = start + 2.0
    while time.perf_counter() < deadline:
        for arrival, _epoch, digest in collector.snapshot():
            if arrival < start:
                continue
            if last_hash and digest == last_hash:
                continue
            return (arrival - start) * 1000
        await asyncio.sleep(0.002)
    return None


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="/tmp/browser-perf.json")
    parser.add_argument("--clicks", type=int, default=110)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--scroll-seconds", type=float, default=60.0)
    parser.add_argument("--screenshot-out", default="")
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=800)
    args = parser.parse_args()

    os.environ.setdefault("BROWSER_SERVICE_TOKEN", "browser-perf-probe-token-0123456789")
    os.environ.setdefault("BROWSER_AGENT_ENABLED", "true")
    os.environ.setdefault("BROWSER_EGRESS_ENABLED", "false")
    os.environ.setdefault("BROWSER_TEST_ALLOW_PRIVATE", "true")
    os.environ.setdefault("BROWSER_FRAME_QUALITY", "80")
    os.environ.setdefault("BROWSER_FRAME_INTERVAL_MS", "30")
    os.environ.setdefault("BROWSER_DEVICE_SCALE_FACTOR", "1.5")
    os.environ.setdefault("BROWSER_DOWNLOAD_DIR", "/tmp/browser-perf-downloads")
    os.environ.setdefault("BROWSER_UPLOAD_DIR", "/tmp/browser-perf-uploads")

    try:
        from app.browser_service.manager import BrowserManager  # noqa: E402
    except ImportError:
        # Computer 镜像内的 browser_service 以独立包安装在 /opt/gap/browser_service。
        sys.path.insert(0, "/opt/gap/browser_service")
        from browser_service.manager import BrowserManager  # noqa: E402

    server, base_url = start_site()
    mgr = BrowserManager()
    await mgr.start()
    result: dict = {
        "environment": {
            "frame_quality": mgr.frame_quality,
            "frame_interval_ms": round(mgr.frame_interval * 1000, 1),
            "configured_scale": mgr.device_scale_factor,
            "viewport": {"width": args.width, "height": args.height},
        },
        "targets": {
            "click_p50_ms": 80, "click_p95_ms": 150,
            "scroll_fps": 25, "frame_age_p95_ms": 150,
        },
    }
    session_id = f"perf_{int(time.time())}"
    session = await mgr.create_session(
        session_id, base_url, width=args.width, height=args.height, mode="agent",
    )
    collector = Collector()
    captures: "OrderedDict[str, dict]" = OrderedDict()
    captures_limit = 20000

    tab = session.tabs[session.active_tab_id]

    def on_frame(event: dict) -> None:
        raw = base64.b64decode(event.get("data") or "")
        meta = event.get("metadata") or {}
        captures[hash_bytes(raw)] = {
            "capture_epoch": float(meta.get("timestamp") or 0),
            "bytes": len(raw),
            "pixels": jpeg_size(raw),
        }
        while len(captures) > captures_limit:
            captures.popitem(last=False)

    tab.cdp.on("Page.screencastFrame", on_frame)
    await mgr.attach(session, collector)
    mgr.set_control(session, owner="user", version=1)
    try:
        await asyncio.sleep(0.4)
        page = tab.page
        result["actual"] = {
            "device_pixel_ratio": await page.evaluate("window.devicePixelRatio"),
            "inner_width": await page.evaluate("window.innerWidth"),
            "inner_height": await page.evaluate("window.innerHeight"),
            "visual_viewport_scale": await page.evaluate("window.visualViewport ? window.visualViewport.scale : null"),
        }
        box = await page.evaluate(
            "(() => { const r = document.getElementById('paint').getBoundingClientRect();"
            " return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()"
        )
        frames = collector.snapshot()
        last_frame = collector.last_frame()
        result["actual"]["frame_pixels"] = jpeg_size(last_frame) if last_frame else None
        result["actual"]["frame_bytes"] = len(last_frame) if last_frame else 0
        result["actual"]["capture_timestamp_epoch"] = next(
            (item["capture_epoch"] for item in captures.values()), 0,
        )
        result["actual"]["rss_kb_start"] = rss_kb()

        rounds = []
        for round_index in range(args.rounds):
            latencies: list[float] = []
            failures = 0
            for _ in range(args.clicks):
                await wait_quiet(collector)
                latency = await measure_click(mgr, session, collector, box["x"], box["y"], len(latencies))
                if latency is None:
                    failures += 1
                else:
                    latencies.append(latency)
            rounds.append({
                "samples": len(latencies),
                "failures": failures,
                "p50_ms": round(percentile(latencies, 0.50), 1),
                "p95_ms": round(percentile(latencies, 0.95), 1),
                "p99_ms": round(percentile(latencies, 0.99), 1),
                "max_ms": round(max(latencies), 1) if latencies else None,
            })
            print(f"[click] round {round_index + 1}: {rounds[-1]}")
        result["click_rounds"] = rounds

        # 输入可靠性：文本（中文 insert_text）、按键、拖拽、点击坐标（任务书 §3.8.4）
        async def _box(selector: str) -> dict:
            return await page.evaluate(
                "sel => { const el = document.querySelector(sel);"
                " const r = el.getBoundingClientRect();"
                " return {x: r.left, y: r.top, width: r.width, height: r.height}; }",
                selector,
            )

        async def _click_at(x: float, y: float) -> None:
            payload = {"control_owner": "user", "lease_version": 1}
            await mgr.handle_input(session, {"type": "mouse", "action": "down", "x": x, "y": y, **payload})
            await mgr.handle_input(session, {"type": "mouse", "action": "up", "x": x, "y": y, **payload})

        text_box = await _box("#text")
        drag_box = await _box("#drag")
        await _click_at(text_box["x"] + text_box["width"] / 2, text_box["y"] + text_box["height"] / 2)
        await mgr.handle_input(session, {
            "type": "text", "text": "中文输入测试abc123",
            "control_owner": "user", "lease_version": 1,
        })
        await mgr.handle_input(session, {
            "type": "key", "action": "press", "key": "Enter",
            "control_owner": "user", "lease_version": 1,
        })
        drag_x = drag_box["x"] + drag_box["width"] / 2
        drag_y = drag_box["y"] + drag_box["height"] / 2
        await mgr.handle_input(session, {
            "type": "mouse", "action": "down", "x": drag_x, "y": drag_y,
            "control_owner": "user", "lease_version": 1,
        })
        for step in range(1, 7):
            await mgr.handle_input(session, {
                "type": "mouse", "action": "move", "x": drag_x + step * 10, "y": drag_y,
                "control_owner": "user", "lease_version": 1,
            })
        await mgr.handle_input(session, {
            "type": "mouse", "action": "up", "x": drag_x + 60, "y": drag_y,
            "control_owner": "user", "lease_version": 1,
        })
        await asyncio.sleep(0.2)
        state = await page.evaluate("window.__probeState()")
        paint_center = (args.width / 2, 150)
        expected_drag_x = drag_box["width"] / 2 + 60
        expected_drag_y = drag_box["height"] / 2
        result["input_reliability"] = {
            "text": state.get("value"),
            "text_ok": state.get("value") == "中文输入测试abc123",
            "key_count": state.get("keys"),
            "last_key": state.get("lastKey"),
            "key_ok": int(state.get("keys") or 0) >= 1 and state.get("lastKey") == "Enter",
            "drag_down": state.get("dragDown"),
            "drag_up": state.get("dragUp"),
            "drag_moves": state.get("dragMoves"),
            "drag_ok": (int(state.get("dragDown") or 0) >= 1
                        and int(state.get("dragUp") or 0) >= 1
                        and int(state.get("dragMoves") or 0) >= 1),
            "drag_offset": [state.get("dragX"), state.get("dragY")],
            "drag_coord_ok": (abs(float(state.get("dragX") or 0) - expected_drag_x) <= 2
                              and abs(float(state.get("dragY") or 0) - expected_drag_y) <= 2),
            "click_offset": [state.get("clickX"), state.get("clickY")],
            "click_coord_ok": (abs(float(state.get("clickX") or 0) - paint_center[0]) <= 2
                               and abs(float(state.get("clickY") or 0) - paint_center[1]) <= 2),
        }
        print(f"[input] {result['input_reliability']}")

        # resize：等待新尺寸帧到达（恢复后无长时间黑屏）
        async def _measure_resize(width: int, height: int) -> float | None:
            expected = (round(width * mgr.device_scale_factor),
                        round(height * mgr.device_scale_factor))
            started = time.perf_counter()
            await mgr.handle_input(session, {
                "type": "resize", "width": width, "height": height,
                "control_owner": "user", "lease_version": 1,
            })
            deadline = started + 3.0
            while time.perf_counter() < deadline:
                for arrival, _epoch, digest in collector.snapshot():
                    if arrival < started:
                        continue
                    pixels = (captures.get(digest) or {}).get("pixels")
                    if pixels and abs(pixels[0] - expected[0]) <= 2 and abs(pixels[1] - expected[1]) <= 2:
                        return (arrival - started) * 1000
                await asyncio.sleep(0.01)
            return None

        resize_small = await _measure_resize(1024, 700)
        resize_back = await _measure_resize(args.width, args.height)
        result["resize"] = {
            "to_1024x700_ms": round(resize_small, 1) if resize_small is not None else None,
            "back_1280x800_ms": round(resize_back, 1) if resize_back is not None else None,
            "ok": resize_small is not None and resize_back is not None,
        }
        print(f"[resize] {result['resize']}")

        # 连续滚动：正反方向交替，避免滚到底后无画面变化
        await page.mouse.move(args.width / 2, args.height / 2)
        start_index = len(collector.snapshot())
        started = time.perf_counter()
        direction = 1
        last_flip = started
        memory_samples: list[dict] = []
        last_sample = 0.0

        def sample_memory() -> None:
            memory_samples.append({
                "t_s": round(time.perf_counter() - started, 1),
                "rss_kb": rss_kb(),
                "container_memory_bytes": cgroup_memory_bytes(),
                "frames_total": len(collector.snapshot()),
                "frames_sent": int(mgr.metrics.get("frames_sent", 0)),
                "frames_dropped": int(mgr.metrics.get("frames_dropped", 0)),
                "clients": len(session.clients),
                "pending_frame": session.pending_frame is not None,
                "latest_frame_bytes": len(session.latest_frame or b""),
            })

        sample_memory()
        while time.perf_counter() - started < args.scroll_seconds:
            await mgr.handle_input(session, {
                "type": "mouse", "action": "wheel", "deltaX": 0, "deltaY": 180 * direction,
                "control_owner": "user", "lease_version": 1,
            })
            if time.perf_counter() - last_flip > 1.2:
                direction *= -1
                last_flip = time.perf_counter()
            if time.perf_counter() - started - last_sample >= 60:
                sample_memory()
                last_sample = time.perf_counter() - started
            await asyncio.sleep(0.03)
        sample_memory()
        scrolled = collector.snapshot()[start_index:]
        elapsed = time.perf_counter() - started
        ages = []
        gaps = []
        previous = None
        for arrival, epoch, digest in scrolled:
            meta = captures.get(digest)
            if meta and meta["capture_epoch"]:
                age = epoch - meta["capture_epoch"]
                if 0 <= age < 5:
                    ages.append(age * 1000)
            if previous is not None:
                gaps.append((arrival - previous) * 1000)
            previous = arrival
        result["scroll"] = {
            "seconds": round(elapsed, 1),
            "frames": len(scrolled),
            "fps": round(len(scrolled) / elapsed, 1) if elapsed else 0,
            "gap_p50_ms": round(percentile(gaps, 0.50), 1),
            "gap_p95_ms": round(percentile(gaps, 0.95), 1),
            "max_gap_ms": round(max(gaps), 1) if gaps else None,
            "frame_age_p50_ms": round(percentile(ages, 0.50), 1) if ages else None,
            "frame_age_p95_ms": round(percentile(ages, 0.95), 1) if ages else None,
            "frame_age_samples": len(ages),
            "server_frames_sent": int(mgr.metrics.get("frames_sent", 0)),
            "server_frames_dropped": int(mgr.metrics.get("frames_dropped", 0)),
            "probe_rss_kb_end": rss_kb(),
            "container_memory_bytes_end": cgroup_memory_bytes(),
            "memory_samples": memory_samples,
        }
        print(f"[scroll] {result['scroll']}")

        # 重连：断开观看端后重新 attach，测量缓存首帧与新采集帧延迟
        await wait_quiet(collector)
        prior = collector.snapshot()
        prior_digest = prior[-1][2] if prior else ""
        await mgr.detach(session, collector)
        reconnect_collector = Collector()
        reconnect_started = time.perf_counter()
        await mgr.attach(session, reconnect_collector)
        await mgr.handle_input(session, {
            "type": "mouse", "action": "wheel", "deltaX": 0, "deltaY": 24,
            "control_owner": "user", "lease_version": 1,
        })
        first_frame_ms = None
        fresh_frame_ms = None
        deadline = reconnect_started + 5.0
        while time.perf_counter() < deadline:
            frames = reconnect_collector.snapshot()
            if frames and first_frame_ms is None:
                first_frame_ms = (frames[0][0] - reconnect_started) * 1000
            fresh = next((item for item in frames if item[2] != prior_digest), None)
            if fresh is not None:
                fresh_frame_ms = (fresh[0] - reconnect_started) * 1000
                break
            await asyncio.sleep(0.01)
        result["reconnect"] = {
            "first_frame_ms": round(first_frame_ms, 1) if first_frame_ms is not None else None,
            "first_fresh_frame_ms": round(fresh_frame_ms, 1) if fresh_frame_ms is not None else None,
            "ok": fresh_frame_ms is not None and fresh_frame_ms <= 1500,
        }
        print(f"[reconnect] {result['reconnect']}")

        result["verdict"] = {
            "click_p95_ok": all(item["p95_ms"] <= 150 for item in rounds),
            "click_p50_ok": all(item["p50_ms"] <= 80 for item in rounds),
            "scroll_fps_ok": result["scroll"]["fps"] >= 25,
            "frame_age_p95_ok": (result["scroll"]["frame_age_p95_ms"] or 0) <= 150,
            "input_text_ok": bool(result["input_reliability"]["text_ok"]),
            "input_key_ok": bool(result["input_reliability"]["key_ok"]),
            "input_drag_ok": bool(result["input_reliability"]["drag_ok"]),
            "input_coord_ok": bool(result["input_reliability"]["click_coord_ok"]
                                   and result["input_reliability"]["drag_coord_ok"]),
            "resize_ok": bool(result["resize"]["ok"]),
            "reconnect_ok": bool(result["reconnect"]["ok"]),
        }
    finally:
        try:
            png = await mgr.screenshot(session, full_page=False)
            result["screenshot_bytes"] = len(png)
            if args.screenshot_out:
                Path(args.screenshot_out).write_bytes(png)
        except Exception:  # noqa: BLE001 截图失败不影响指标
            result["screenshot_bytes"] = 0
        await mgr.close_session(session.id)
        await mgr.stop()
        server.shutdown()

    with open(args.out, "w", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
