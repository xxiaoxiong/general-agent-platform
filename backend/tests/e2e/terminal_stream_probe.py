"""E12 终端前端生产链路实测：真实前端 iframe + xterm → Computer Gateway → PTY。

前置：目标会话存在活动 BrowserSession，浏览器面板可打开；Computer 终端可用。
"""
from __future__ import annotations

import argparse
import json
import statistics
import time
import urllib.request
from pathlib import Path
from typing import Any

HOOK = r"""
(() => {
  const state = { sends: [], messages: [], errors: [] };
  window.__e12_term = state;
  state.reset = () => { state.sends.length = 0; state.messages.length = 0; };
  const NativeWS = window.WebSocket;
  function WrappedWS(...args) {
    const ws = new NativeWS(...args);
    try {
      ws.addEventListener('message', (event) => {
        const data = event.data;
        state.messages.push([performance.now(), typeof data === 'string' ? data : 'bin']);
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


def login(api: str, username: str, password: str) -> dict[str, Any]:
    req = urllib.request.Request(
        f"{api}/api/v1/auth/login",
        data=json.dumps({"username": username, "password": password}).encode(),
        method="POST", headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode())


def pct(values: list[float], ratio: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    pos = (len(ordered) - 1) * ratio
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    weight = pos - lo
    return round(ordered[lo] * (1 - weight) + ordered[hi] * weight, 2)


def summary(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0}
    return {
        "count": len(values), "min": round(min(values), 2),
        "mean": round(statistics.fmean(values), 2),
        "p50": pct(values, 0.5), "p95": pct(values, 0.95), "max": round(max(values), 2),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1")
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--conversation", type=int, required=True)
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--output", default="")
    args = parser.parse_args()

    auth = login(args.api, "admin", "123456")
    access, refresh = auth["access_token"], auth["refresh_token"]

    from playwright.sync_api import sync_playwright

    latencies: list[float] = []
    missing = 0
    cold_start_ms: float | None = None
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1600, "height": 1000})
        context.add_init_script(HOOK)
        context.add_init_script(
            "try { localStorage.setItem('access_token', %s);"
            "localStorage.setItem('refresh_token', %s); } catch (e) {}"
            % (json.dumps(access), json.dumps(refresh))
        )
        page = context.new_page()
        page.goto(f"{args.base}/workspace?conversation={args.conversation}",
                  wait_until="domcontentloaded")
        page.wait_for_selector("button[aria-label='Agent 浏览器']", timeout=60000)
        page.click("button[aria-label='Agent 浏览器']")
        page.wait_for_selector("canvas.sbv-canvas", timeout=60000)
        page.wait_for_function(
            "() => { const c = document.querySelector('canvas.sbv-canvas');"
            "return c && c.width > 0; }", timeout=60000,
        )
        opened = time.time()
        page.locator(".btp-tabs button", has_text="终端").click()
        iframe_el = page.wait_for_selector("iframe[title='Computer 终端']", timeout=60000)
        terminal = None
        for _ in range(120):
            terminal = iframe_el.content_frame()
            if terminal is not None:
                break
            time.sleep(0.5)
        if terminal is None:
            raise RuntimeError("终端 iframe 未加载")
        terminal.wait_for_selector("body", timeout=30000)
        for _ in range(120):
            ready = terminal.evaluate(
                "() => (window.__e12_term?.messages || []).some(m => "
                "typeof m[1] === 'string' && (m[1].includes('ready') || m[1].includes('Terminal')))"
            )
            if ready:
                cold_start_ms = round((time.time() - opened) * 1000, 2)
                break
            time.sleep(0.5)
        terminal.locator("body").click(position={"x": 80, "y": 80})
        page.wait_for_timeout(800)
        for index in range(args.samples):
            token = f"E12_TERM_{index}"
            terminal.evaluate("() => window.__e12_term.reset()")
            terminal.locator("body").click(position={"x": 80, "y": 80})
            page.keyboard.type(f"echo {token}\n", delay=8)
            try:
                terminal.wait_for_function(
                    "([token]) => (window.__e12_term?.messages || []).some(m => "
                    "typeof m[1] === 'string' && m[1].includes(token))",
                    arg=[token], timeout=8000,
                )
            except Exception:
                missing += 1
                continue
            state = terminal.evaluate("() => ({sends: window.__e12_term.sends, "
                                      "messages: window.__e12_term.messages})")
            enter = [t for t, data in state["sends"] if isinstance(data, str) and "\r" in data]
            start = enter[-1] if enter else (state["sends"][-1][0] if state["sends"] else None)
            if start is None:
                missing += 1
                continue
            after = [t for t, data in state["messages"]
                     if t >= start and isinstance(data, str) and token in data]
            if not after:
                missing += 1
                continue
            latencies.append(after[0] - start)
        browser.close()

    result = {
        "conversation": args.conversation,
        "cold_start_ms": cold_start_ms,
        "samples": len(latencies),
        "missing": missing,
        "input_to_output_ms": summary(latencies),
    }
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.output:
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
