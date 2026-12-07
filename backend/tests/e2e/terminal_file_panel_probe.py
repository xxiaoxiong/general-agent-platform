"""P4：终端写入文件 → 同一 /workspace 文件面板立即可见。

用法：
    python backend/tests/e2e/terminal_file_panel_probe.py --conversation 506 \
        --project 72 --output docs/computer-cutover/evidence/e04-terminal-file-panel.json
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


def http_json(url: str, method: str = "GET", token: str = "", payload: Any = None) -> Any:
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode() or "{}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1")
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--conversation", type=int, required=True)
    parser.add_argument("--project", type=int, required=True)
    parser.add_argument("--output", default="")
    args = parser.parse_args()

    auth = http_json(
        f"{args.api}/api/v1/auth/login", "POST",
        payload={"username": "admin", "password": "123456"},
    )
    access, refresh = auth["access_token"], auth["refresh_token"]
    token = f"PANEL_OK_{int(time.time())}"
    result: dict[str, Any] = {"conversation": args.conversation, "token": token}

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1600, "height": 1000})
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
        terminal.locator("body").click(position={"x": 80, "y": 80})
        page.wait_for_timeout(1200)
        terminal.locator("body").click(position={"x": 80, "y": 80})
        page.keyboard.type(f"echo {token} > /workspace/panel-check.txt\n", delay=8)
        time.sleep(2.0)
        result["terminal_write"] = "sent"

        # UI：切到同一 Computer 工作台的文件页签，再打开共享 /workspace 的文件面板
        page.locator(".btp-tabs button", has_text="文件").click()
        page.get_by_role("button", name="打开文件面板").click()
        try:
            page.get_by_text("panel-check.txt").first.wait_for(timeout=20000)
            result["ui_file_visible"] = True
        except Exception as exc:  # noqa: BLE001
            result["ui_file_visible"] = False
            result["ui_error"] = str(exc)[:300]
        browser.close()

    listing = http_json(
        f"{args.api}/api/v2/projects/{args.project}/workspace/files?path="
        f"{urllib.parse.quote('/workspace')}", token=access,
    )
    entries = listing.get("entries") or []
    names = [str(item.get("name") or "") for item in entries]
    result["api_file_visible"] = "panel-check.txt" in names

    raw = http_json(
        f"{args.api}/api/v2/projects/{args.project}/workspace/files/content?path="
        f"{urllib.parse.quote('/workspace/panel-check.txt')}", token=access,
    )
    content = str(raw.get("content") or "")
    result["api_content_contains_token"] = token in content
    result["status"] = (
        "PASS"
        if result.get("ui_file_visible") and result.get("api_file_visible")
        and result.get("api_content_contains_token")
        else "FAIL"
    )
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.output:
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    raise SystemExit(0 if result["status"] == "PASS" else 1)


if __name__ == "__main__":
    main()
