"""E12 前端生产链路画面流实测探针（真实浏览器 + 真实前端 Canvas）。

用法（宿主直接运行，需要 Playwright Chromium）：
    python backend/tests/e2e/frontend_stream_probe.py \
        --base http://127.0.0.1 --api http://127.0.0.1:8000 \
        --conversation 506 --dynamic-seconds 60 --click-samples 100 \
        --output docs/computer-cutover/evidence/e12-frontend.json

要求后端已存在会话内的活动 BrowserSession（动态页/点击页由调用方准备）。
"""
from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

HOOK = r"""
(() => {
  const state = {
    frames: [], ages: [], sizes: [], last_meta: 0, pending_captured: 0, t0: 0,
    sockets: [], sends: [], messages: [], errors: [], opens: 0,
  };
  window.__e12 = state;
  window.__e12.reset = () => {
    state.frames.length = 0; state.ages.length = 0; state.sizes.length = 0;
    state.last_meta = 0; state.pending_captured = 0;
    state.t0 = performance.now();
  };
  state.reset = window.__e12.reset;
  const orig = CanvasRenderingContext2D.prototype.drawImage;
  CanvasRenderingContext2D.prototype.drawImage = function (...args) {
    try {
      state.frames.push(performance.now());
      // 前端 queueFrame 只保留最新待绘制帧，因此按“最新二进制帧”配对
      // 最近一条 frame 元数据；FIFO 会把被丢弃帧的元数据累积成假帧龄。
      const captured = state.pending_captured || state.last_meta;
      state.pending_captured = 0;
      if (captured) state.ages.push(Date.now() - captured);
    } catch (e) {}
    return orig.apply(this, args);
  };
  const NativeWS = window.WebSocket;
  function WrappedWS(...args) {
    const ws = new NativeWS(...args);
    try {
      state.sockets.push(String(args[0] || ''));
      ws.addEventListener('open', () => { state.opens += 1; });
      ws.addEventListener('message', (event) => {
        const data = event.data;
        const text = typeof data === 'string' ? data : '';
        if (text) {
          try {
            const meta = JSON.parse(text);
            if (meta && meta.type === 'frame' && meta.captured_at_ms) {
              state.last_meta = Number(meta.captured_at_ms);
            }
          } catch (e) {}
        } else {
          state.pending_captured = state.last_meta;
          state.sizes.push(Number(data && data.byteLength || 0));
        }
      });
      const send = ws.send.bind(ws);
      ws.send = (data) => {
        try { state.sends.push([performance.now(), typeof data === 'string' ? data : 'bin']); } catch (e) {}
        return send(data);
      };
    } catch (e) { state.errors.push(String(e)); }
    return ws;
  }
  WrappedWS.prototype = NativeWS.prototype;
  for (const key of ['CONNECTING', 'OPEN', 'CLOSING', 'CLOSED']) WrappedWS[key] = NativeWS[key];
  window.WebSocket = WrappedWS;
})();
"""


def http_json(url: str, method: str = "GET", token: str = "", payload: Any = None) -> Any:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"{method} {url} -> {exc.code}: {body[:400]}") from exc


def pct(values: list[float], ratio: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * ratio
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return round(ordered[lower] * (1 - weight) + ordered[upper] * weight, 2)


def summarize(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0}
    return {
        "count": len(values),
        "min": round(min(values), 2),
        "mean": round(statistics.fmean(values), 2),
        "p50": pct(values, 0.50),
        "p95": pct(values, 0.95),
        "max": round(max(values), 2),
    }


def frame_stats(page, seconds: float) -> dict[str, Any]:
    page.evaluate("() => window.__e12.reset()")
    time.sleep(seconds)
    frames = page.evaluate("() => window.__e12.frames")
    ages = page.evaluate("() => window.__e12.ages")
    sizes = page.evaluate("() => window.__e12.sizes")
    diffs = [b - a for a, b in zip(frames, frames[1:])]
    return {
        "duration_s": seconds,
        "frames": len(frames),
        "fps": round(len(frames) / seconds, 2),
        "interval_ms": summarize(diffs),
        "frame_age_ms": summarize(ages),
        "frame_bytes": summarize([float(item) for item in (sizes or []) if item]),
    }


def resource_sample(page) -> dict[str, Any]:
    return page.evaluate(
        """() => {
            const canvas = document.querySelector('canvas.sbv-canvas');
            const memory = performance.memory || {};
            return {
                heap_bytes: memory.usedJSHeapSize || null,
                heap_limit: memory.jsHeapSizeLimit || null,
                canvas: canvas ? [canvas.width, canvas.height] : null,
                css: canvas ? [Math.round(canvas.getBoundingClientRect().width),
                               Math.round(canvas.getBoundingClientRect().height)] : null,
                dpr: window.devicePixelRatio,
            };
        }"""
    )


def click_latencies(page, samples: int) -> dict[str, Any]:
    canvas = page.locator("canvas.sbv-canvas")
    box = canvas.bounding_box()
    if not box:
        raise RuntimeError("canvas 不可见")
    x = box["x"] + box["width"] * 0.5
    y = box["y"] + box["height"] * 0.35
    latencies: list[float] = []
    missing = 0
    for _ in range(samples):
        page.evaluate("() => window.__e12.reset()")
        page.mouse.move(x, y)
        started = page.evaluate("() => performance.now()")
        page.mouse.down()
        page.mouse.up()
        try:
            page.wait_for_function("() => window.__e12.frames.length > 0", timeout=4000)
            finished = page.evaluate("() => window.__e12.frames[0]")
            latencies.append(finished - started)
        except Exception:
            missing += 1
        time.sleep(0.08)
    return {"samples": len(latencies), "missing": missing, "ms": summarize(latencies)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1")
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--username", default="admin")
    parser.add_argument("--password", default="123456")
    parser.add_argument("--conversation", type=int, required=True)
    parser.add_argument("--dynamic-seconds", type=float, default=60)
    parser.add_argument("--click-samples", type=int, default=100)
    parser.add_argument("--weak-seconds", type=float, default=30)
    parser.add_argument("--skip-dynamic", action="store_true")
    parser.add_argument("--skip-weak", action="store_true")
    parser.add_argument("--viewport-width", type=int, default=1600)
    parser.add_argument("--viewport-height", type=int, default=1000)
    parser.add_argument("--widen-pane", action="store_true")
    parser.add_argument("--first-frame-samples", type=int, default=1,
                        help="首帧采样次数（按关闭/重开面板计一次，≥2 时给出 P95）")
    parser.add_argument("--scroll-steps", type=int, default=0,
                        help="滚轮步数（需要可滚动页面；>0 时测量滚动期间画面流）")
    parser.add_argument("--scroll-delta", type=int, default=600,
                        help="单步滚轮像素")
    parser.add_argument("--disconnect-seconds", type=float, default=0)
    parser.add_argument("--runner-container", default="ai_plat_sandbox_runner")
    parser.add_argument("--output", default="")
    parser.add_argument("--headless", action="store_true", default=True)
    args = parser.parse_args()

    login = http_json(
        f"{args.api}/api/v1/auth/login", "POST",
        payload={"username": args.username, "password": args.password},
    )
    access, refresh = login["access_token"], login["refresh_token"]
    result: dict[str, Any] = {"base": args.base, "conversation": args.conversation}

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": args.viewport_width, "height": args.viewport_height},
        )
        context.add_init_script(HOOK)
        context.add_init_script(
            "try {"
            "localStorage.setItem('access_token', %s);"
            "localStorage.setItem('refresh_token', %s);"
            "} catch (e) {}" % (json.dumps(access), json.dumps(refresh))
        )
        page = context.new_page()
        page.goto(f"{args.base}/login", wait_until="domcontentloaded")
        page.wait_for_timeout(500)
        page.goto(f"{args.base}/workspace?conversation={args.conversation}",
                  wait_until="domcontentloaded")
        page.wait_for_selector("button[aria-label='Agent 浏览器']", timeout=60000)
        page.evaluate("() => window.__e12.reset()")
        page.click("button[aria-label='Agent 浏览器']")
        page.wait_for_selector("canvas.sbv-canvas", timeout=60000)
        if args.widen_pane:
            handle = page.locator("[aria-label='调整浏览器面板宽度']")
            box = handle.bounding_box()
            if box:
                page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                page.mouse.down()
                page.mouse.move(280, box["y"] + box["height"] / 2, steps=12)
                page.mouse.up()
                page.wait_for_timeout(1200)
        page.wait_for_function("() => window.__e12.frames.length > 0", timeout=60000)
        first_samples: list[float] = [
            page.evaluate("() => window.__e12.frames[0] - window.__e12.t0")
        ]
        for _ in range(max(0, args.first_frame_samples - 1)):
            # 关闭面板即断开 WS；重开后面板重新取流，测量“会话已就绪时的首帧”。
            page.click("button[aria-label='Agent 浏览器']")
            page.wait_for_selector("canvas.sbv-canvas", state="detached", timeout=30000)
            page.wait_for_timeout(300)
            page.evaluate("() => window.__e12.reset()")
            page.click("button[aria-label='Agent 浏览器']")
            page.wait_for_selector("canvas.sbv-canvas", timeout=60000)
            page.wait_for_function("() => window.__e12.frames.length > 0", timeout=60000)
            first_samples.append(
                page.evaluate("() => window.__e12.frames[0] - window.__e12.t0")
            )
        result["first_frame_ms"] = round(first_samples[0], 2)
        result["first_frame_samples_ms"] = summarize(first_samples)
        result["resource_before"] = resource_sample(page)

        if not args.skip_dynamic:
            result["dynamic"] = frame_stats(page, args.dynamic_seconds)
            result["resource_after_dynamic"] = resource_sample(page)

        if args.click_samples > 0:
            result["click_to_paint"] = click_latencies(page, args.click_samples)

        if args.scroll_steps > 0:
            canvas = page.locator("canvas.sbv-canvas")
            box = canvas.bounding_box()
            if not box:
                raise RuntimeError("canvas 不可见")
            x = box["x"] + box["width"] * 0.5
            y = box["y"] + box["height"] * 0.5
            page.evaluate("() => window.__e12.reset()")
            started = time.time()
            for _ in range(args.scroll_steps):
                page.mouse.move(x, y)
                page.mouse.wheel(0, args.scroll_delta)
                page.wait_for_timeout(80)
            elapsed = max(0.001, time.time() - started)
            frames = page.evaluate("() => window.__e12.frames")
            ages = page.evaluate("() => window.__e12.ages")
            sizes = page.evaluate("() => window.__e12.sizes")
            result["scroll"] = {
                "steps": args.scroll_steps,
                "delta_px": args.scroll_delta,
                "duration_s": round(elapsed, 2),
                "frames": len(frames),
                "fps": round(len(frames) / elapsed, 2),
                "frame_age_ms": summarize(ages),
                "frame_bytes": summarize([float(item) for item in (sizes or []) if item]),
            }

        if args.weak_seconds > 0 and not args.skip_weak:
            cdp = context.new_cdp_session(page)
            cdp.send("Network.enable")
            cdp.send("Network.emulateNetworkConditions", {
                "offline": False,
                "latency": 50,
                "downloadThroughput": 2 * 1024 * 1024 / 8,
                "uploadThroughput": 2 * 1024 * 1024 / 8,
            })
            result["weak_network"] = frame_stats(page, args.weak_seconds)
            result["weak_network"]["conditions"] = {"latency_ms": 50, "bandwidth_mbps": 2}
            cdp.send("Network.emulateNetworkConditions", {
                "offline": False, "latency": 0,
                "downloadThroughput": -1, "uploadThroughput": -1,
            })

        if args.disconnect_seconds > 0:
            page.evaluate("() => window.__e12.reset()")
            time.sleep(1.0)
            before = page.evaluate("() => window.__e12.frames.length")
            started = time.time()
            subprocess.run(["docker", "stop", args.runner_container],
                           check=True, capture_output=True, timeout=120)
            time.sleep(args.disconnect_seconds)
            subprocess.run(["docker", "start", args.runner_container],
                           check=True, capture_output=True, timeout=120)
            resumed = None
            deadline = time.time() + 90
            while time.time() < deadline:
                count = page.evaluate("() => window.__e12.frames.length")
                if count >= before + 3:
                    resumed = round(time.time() - started, 2)
                    break
                time.sleep(0.5)
            result["disconnect"] = {
                "runner_stopped_seconds": args.disconnect_seconds,
                "frames_before": before,
                "frames_after": page.evaluate("() => window.__e12.frames.length"),
                "recovery_seconds": resumed,
                "ui_error": page.locator(".sbv-overlay.sbv-error").all_inner_texts(),
            }

        result["resource_final"] = resource_sample(page)
        result["ws_open_count"] = page.evaluate("() => window.__e12.opens")
        result["console_errors"] = page.evaluate(
            "() => window.__e12.errors.slice(0, 10)"
        )
        browser.close()

    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.output:
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
