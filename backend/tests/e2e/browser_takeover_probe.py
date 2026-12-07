"""E03 用户接管 / 交还前端实测：真实工作台点击画面 → 控制租约 → 交还。"""
from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path
from typing import Any


def http_json(url: str, method: str = "GET", token: str = "", payload: Any = None) -> Any:
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode() or "{}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1")
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--conversation", type=int, required=True)
    parser.add_argument("--output", default="")
    args = parser.parse_args()

    auth = http_json(f"{args.api}/api/v1/auth/login", "POST",
                     payload={"username": "admin", "password": "123456"})
    access, refresh = auth["access_token"], auth["refresh_token"]
    sessions = http_json(
        f"{args.api}/api/v2/browser/sessions?conversation_id={args.conversation}", token=access,
    )["sessions"]
    active = [row for row in sessions if row["status"] not in ("closed", "expired", "failed")]
    if not active:
        raise RuntimeError("会话没有活动 BrowserSession")
    session_id = active[0]["id"]
    result: dict[str, Any] = {"conversation": args.conversation, "session_id": session_id}

    def session_row() -> dict[str, Any]:
        return http_json(f"{args.api}/api/v2/browser/sessions/{session_id}", token=access)

    # 前置步骤（点击画面）可能已自动接管；先交还，保证从 none 开始验证接管语义。
    current = session_row()
    if str(current.get("control_owner") or "none") == "user":
        http_json(
            f"{args.api}/api/v2/browser/sessions/{session_id}/control", "POST", access,
            {"action": "release",
             "lease_version": int(current.get("control_lease_version") or 0)},
        )

    def session_owner() -> str:
        return str(session_row().get("control_owner") or "none")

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
        page.wait_for_function(
            "() => { const c = document.querySelector('canvas.sbv-canvas');"
            "return c && c.width > 0; }", timeout=60000,
        )
        result["owner_before_ui"] = session_owner()
        page.get_by_role("button", name="接管浏览器", exact=True).wait_for(timeout=15000)
        canvas = page.locator("canvas.sbv-canvas")
        box = canvas.bounding_box()
        page.mouse.click(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.5)
        page.get_by_role("button", name="交还 Agent", exact=True).wait_for(timeout=20000)
        result["owner_after_click"] = session_owner()
        result["lock_overlay_visible_after_takeover"] = page.locator(".bvp-lock").is_visible()
        page.get_by_role("button", name="交还 Agent", exact=True).click()
        page.get_by_role("button", name="接管浏览器", exact=True).wait_for(timeout=20000)
        result["owner_after_release"] = session_owner()
        result["status"] = "ok"
        browser.close()

    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
