"""E05 视觉 GUI 与 DOM 交替实测（在 backend 容器内运行，真实 Computer/Chromium）。

流程：
1. 创建 local BrowserSession 打开项目 fixture 页；
2. DOM 快照（URL/标题）；
3. `ComputerRuntimeFacade.desktop_screenshot` 截取桌面并落盘（base64 解码后校验哈希）；
4. 桌面键盘 `ctrl+l` → 输入 URL → `Return`，再次 DOM 快照验证同一 Chromium 的 URL 变化；
5. 桌面坐标点击下载链接，读取浏览器下载记录，并对同一 `/workspace` 文件执行
   `sha256sum` / `stat`，断言哈希与大小一致；
6. 输出机器可读 JSON；结束后关闭探针会话。

用法（宿主）：
    docker cp backend/tests/e2e/desktop_dom_probe.py ai_plat_backend:/tmp/desktop_dom_probe.py
    docker exec -w /app -e PYTHONPATH=/app ai_plat_backend python /tmp/desktop_dom_probe.py \
        --conversation 506 --workspace 70 --project 72 --port 18081 \
        --output /tmp/e05-desktop-dom.json --png-dir /tmp
    docker cp ai_plat_backend:/tmp/e05-desktop-dom.json docs/computer-cutover/evidence/
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import time
from pathlib import Path

from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.browser import BrowserSession
from app.models.user import User
from app.services.browser import browser_client, session_service
from app.services.computer_runtime.facade import get_computer_facade


def short(value: object, limit: int = 600) -> str:
    return json.dumps(value, ensure_ascii=False)[:limit]


async def desktop_action(workspace_id: int, action: str, **params) -> dict:
    async with AsyncSessionLocal() as db:
        return await get_computer_facade().desktop_action(
            db, workspace_id, action, **params,
        )


async def desktop_screenshot(workspace_id: int) -> dict:
    async with AsyncSessionLocal() as db:
        return await get_computer_facade().desktop_screenshot(db, workspace_id)


async def shell(workspace_id: int, command: str) -> dict:
    async with AsyncSessionLocal() as db:
        result = await get_computer_facade().run_command(
            db, workspace_id, command, working_directory="/workspace",
        )
    return {
        "status": result.status, "exit_code": result.exit_code,
        "stdout": result.stdout.strip()[-1000:],
        "stderr": result.stderr.strip()[-500:],
    }


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--username", default="admin")
    parser.add_argument("--conversation", type=int, required=True)
    parser.add_argument("--workspace", type=int, default=70)
    parser.add_argument("--project", type=int, default=72)
    parser.add_argument("--port", type=int, default=18081)
    parser.add_argument("--output", default="/tmp/e05-desktop-dom.json")
    parser.add_argument("--png-dir", default="/tmp")
    args = parser.parse_args()

    base = f"http://127.0.0.1:{args.port}"
    run_id = f"e2e-e05-{int(time.time())}"
    result: dict = {
        "run_id": run_id, "base": base,
        "workspace_id": args.workspace, "project_id": args.project,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    async with AsyncSessionLocal() as db:
        user = (await db.execute(
            select(User).where(User.username == args.username)
        )).scalar_one_or_none()
        if user is None:
            raise SystemExit(f"用户不存在：{args.username}")
        row = await session_service.create_session(
            db,
            user_id=user.id, agent_id=1, run_id=run_id,
            thread_id="e2e-e05-thread", chat_session_id=args.conversation,
            project_id=args.project, workspace_id=args.workspace,
            mode="local", url=f"{base}/index.html",
            viewport={"width": 1280, "height": 800},
            ttl_seconds=86400, keep_open=True, url_checked=True,
            check_quota=False,
            allowed_origins=[base],
        )
        result.update({
            "session_id": row.id, "sandbox_id": row.sandbox_id,
            "sandbox_generation": row.sandbox_generation, "mode": row.mode,
        })
    try:
        before = await browser_client.snapshot(row.id)
        result["dom_before"] = {
            "url": before.get("url"), "title": before.get("title"),
            "elements": before.get("element_count"),
        }

        shot_before = await desktop_screenshot(args.workspace)
        raw_before = base64.b64decode(shot_before["image_base64"])
        path_before = Path(args.png_dir) / "e05-desktop-before.png"
        path_before.write_bytes(raw_before)
        result["screenshot_before"] = {
            "path": str(path_before), "bytes": len(raw_before),
            "sha256": hashlib.sha256(raw_before).hexdigest(),
        }

        actions = []
        for action, params in (
            ("key", {"key": "ctrl+l"}),
            ("type", {"text": f"{base}/?e05=desktop"}),
            ("key", {"key": "Return"}),
        ):
            response = await desktop_action(args.workspace, action, **params)
            actions.append({
                "action": action,
                "status": response.get("status"),
                "exit_code": response.get("exit_code"),
            })
        await asyncio.sleep(2)
        after = await browser_client.snapshot(row.id)
        result["dom_after"] = {
            "url": after.get("url"), "title": after.get("title"),
            "elements": after.get("element_count"),
        }

        shot_after = await desktop_screenshot(args.workspace)
        raw_after = base64.b64decode(shot_after["image_base64"])
        path_after = Path(args.png_dir) / "e05-desktop-after.png"
        path_after.write_bytes(raw_after)
        result["screenshot_after"] = {
            "path": str(path_after), "bytes": len(raw_after),
            "sha256": hashlib.sha256(raw_after).hexdigest(),
        }

        downloads_before = {
            str(item.get("download_id"))
            for item in (await browser_client.downloads(row.id)).get("downloads") or []
        }
        chosen = None
        click_points = [(60, 205), (60, 190), (60, 220), (60, 175)]
        for x, y in click_points:
            await desktop_action(args.workspace, "click", x=x, y=y)
            await asyncio.sleep(2)
            items = (await browser_client.downloads(row.id)).get("downloads") or []
            fresh = [
                item for item in items
                if str(item.get("download_id")) not in downloads_before
            ]
            actions.append({
                "action": "click", "point": [x, y], "new_downloads": len(fresh),
            })
            if fresh:
                chosen = fresh[-1]
                break
        result["actions"] = actions
        result["download"] = chosen

        if chosen and chosen.get("workspace_path"):
            digest = str(chosen.get("sha256") or "")
            size = int(chosen.get("size") or 0)
            command = (
                f"sha256sum /workspace/{chosen['workspace_path']}; "
                f"stat -c %s /workspace/{chosen['workspace_path']}"
            )
            result["shell"] = await shell(args.workspace, command)
            expected_sha = (result["shell"].get("stdout") or "").split()[0] \
                if result["shell"].get("stdout") else ""
            expected_size = (result["shell"].get("stdout") or "").split()[-1] \
                if result["shell"].get("stdout") else ""
            result["assertions"] = {
                "dom_visible_before": before.get("element_count", 0) > 0,
                "screenshot_nonempty": len(raw_before) > 1000,
                "screenshot_after_nonempty": len(raw_after) > 1000,
                "desktop_navigation_changed_dom": "e05=desktop" in str(
                    after.get("url") or ""),
                "coordinate_click_downloaded": bool(chosen),
                "download_sha256_matches_shell": bool(digest)
                and digest == expected_sha,
                "download_size_matches_shell": str(size) == str(expected_size),
            }
        else:
            result["assertions"] = {
                "dom_visible_before": before.get("element_count", 0) > 0,
                "screenshot_nonempty": len(raw_before) > 1000,
                "screenshot_after_nonempty": len(raw_after) > 1000,
                "desktop_navigation_changed_dom": "e05=desktop" in str(
                    after.get("url") or ""),
                "coordinate_click_downloaded": False,
                "download_sha256_matches_shell": False,
                "download_size_matches_shell": False,
            }
        result["status"] = "PASS" if all(result["assertions"].values()) else "FAIL"
    finally:
        async with AsyncSessionLocal() as db:
            fresh = await db.get(BrowserSession, row.id)
            if fresh is not None:
                try:
                    await session_service.close_session(db, fresh)
                except Exception:  # noqa: BLE001 清理失败不影响已有证据
                    pass
    result["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
