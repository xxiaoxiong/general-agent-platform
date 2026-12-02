"""L2-03 文件管理系统：独立浏览器验收（不依赖被测模型）。

场景：空列表 → 上传合法 .txt/.png → 非法类型/超限被拒 → 预览文本 →
重命名 → 删除（确认）→ 刷新一致 → 重启服务后文件与元数据仍在。

运行（backend 容器内）：
    docker cp backend/scripts/l2_03_acceptance.py ai_plat_backend:/tmp/
    docker exec -e PYTHONPATH=/app -w /app ai_plat_backend \
      python /tmp/l2_03_acceptance.py --project-id 43 --out /tmp/l2-03-acceptance.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
import uuid
from pathlib import Path

import httpx

from app.core.database import AsyncSessionLocal
from app.core.security import create_access_token
from app.services.agent_runtime.context import RunScope, RuntimeContext
from app.services.browser import session_service

TEXT_FILE = "hello.txt"
IMAGE_FILE = "photo.png"
RENAMED = "hello-renamed.txt"


def _text(snapshot: dict) -> str:
    return str(snapshot.get("text_excerpt") or "")


class AcceptanceFailed(Exception):
    pass


def _require(condition: bool, detail: object) -> None:
    if not condition:
        raise AcceptanceFailed(str(detail))


def _find_all(snapshot: dict, role: str, name: str = "") -> list[dict]:
    return [
        item for item in snapshot.get("elements") or []
        if str(item.get("role") or "") == role
        and (not name or name in str(item.get("name") or ""))
    ]


def _find(snapshot: dict, role: str, name: str = "") -> dict:
    matches = _find_all(snapshot, role, name)
    if matches:
        return matches[0]
    raise AcceptanceFailed(f"缺少元素 role={role} name~{name}: {snapshot.get('elements')}")


def _find_n(snapshot: dict, role: str, name: str, index: int) -> dict:
    matches = _find_all(snapshot, role, name)
    if len(matches) > index:
        return matches[index]
    raise AcceptanceFailed(
        f"缺少第 {index + 1} 个元素 role={role} name~{name}: {snapshot.get('elements')}"
    )


async def _snap(ctx: RuntimeContext) -> dict:
    return await session_service.tool_snapshot(ctx, {})


async def _wait_until(ctx: RuntimeContext, predicate, *, desc: str = "",
                      timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    snap = await _snap(ctx)
    while time.time() < deadline:
        if predicate(_text(snap)):
            return snap
        await asyncio.sleep(0.25)
        snap = await _snap(ctx)
    raise AcceptanceFailed(
        f"等待条件 {desc or predicate} 超时；当前页面：{_text(snap)[:900]}"
    )


async def _action(ctx: RuntimeContext, snapshot: dict, payload: dict,
                  *, snapshot_on_blocked: bool = True) -> tuple[dict, dict]:
    body = {
        "action_id": f"{payload.get('action', 'act')}-{uuid.uuid4().hex[:10]}",
        "tab_id": snapshot.get("tab_id") or "",
        "snapshot_id": snapshot.get("snapshot_id") or "",
        **payload,
    }
    result = await session_service.tool_action(ctx, body)
    if snapshot_on_blocked is False and str(result.get("status")) == "blocked":
        return result, snapshot
    return result, await _snap(ctx)


async def _click_element(ctx: RuntimeContext, snapshot: dict,
                         element_id: str) -> tuple[dict, dict]:
    result, snap = await _action(ctx, snapshot, {
        "action": "click", "element_id": element_id,
    }, snapshot_on_blocked=False)
    if str(result.get("status")) == "blocked" or str(
        result.get("error_type") or ""
    ) == "confirmation_required":
        confirmed = await session_service.tool_confirm(ctx, {})
        result = {"blocked": result, "confirmed": confirmed}
        snap = await _snap(ctx)
    return result, snap


async def _click(ctx: RuntimeContext, snapshot: dict, role: str, name: str) -> tuple[dict, dict]:
    element = _find(snapshot, role, name)
    return await _click_element(ctx, snapshot, element["element_id"])


async def _fill_element(ctx: RuntimeContext, snapshot: dict, element_id: str,
                        value: str) -> dict:
    _result, snap = await _action(ctx, snapshot, {
        "action": "fill", "element_id": element_id, "value": value,
    })
    return snap


async def _upload(ctx: RuntimeContext, snapshot: dict, path: str) -> tuple[dict, dict]:
    file_input = _find(snapshot, "file")
    result = await session_service.tool_upload(ctx, {
        "action_id": f"up-{uuid.uuid4().hex[:12]}",
        "tab_id": snapshot.get("tab_id") or "",
        "snapshot_id": snapshot.get("snapshot_id") or "",
        "element_id": file_input["element_id"],
        "path": path,
    })
    return result, await _snap(ctx)


async def _open(project_id: int, service_name: str) -> tuple[RuntimeContext, dict, str]:
    headers = {"Authorization": f"Bearer {create_access_token(2)}"}
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", headers=headers,
                                 timeout=120) as client:
        state = (await client.get(f"/api/v2/projects/{project_id}/workspace")).json()
        workspace_id = int((state.get("workspace") or {})["id"])
        services = (await client.get(
            f"/api/v2/workspaces/{workspace_id}/services")).json().get("items") or []
        service = next((item for item in services if item.get("name") == service_name), None)
        _require(service is not None, f"缺少服务 {service_name}")
        _require(service.get("observed_state") == "healthy", service)
        grant = (await client.post(
            f"/api/v2/workspaces/{workspace_id}/services/{service['id']}/preview-grants",
            json={"ttl_seconds": 1800},
        )).json()
        run_id = f"l2-03-acceptance-{uuid.uuid4().hex[:8]}"
        ctx = RuntimeContext(
            scope=RunScope(user_id=2), run_id=run_id, thread_id=f"thread-{run_id}",
            agent_id=1, session_id=None, project_id=project_id,
        )
        opened = await session_service.tool_open(ctx, {"url": grant["url"]})
        await asyncio.sleep(1.2)
        return ctx, opened, str(grant.get("url") or "")


async def _restart_service(project_id: int, service_name: str) -> None:
    headers = {"Authorization": f"Bearer {create_access_token(2)}"}
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", headers=headers,
                                 timeout=180) as client:
        state = (await client.get(f"/api/v2/projects/{project_id}/workspace")).json()
        workspace_id = int((state.get("workspace") or {})["id"])
        services = (await client.get(
            f"/api/v2/workspaces/{workspace_id}/services")).json().get("items") or []
        service = next(item for item in services if item["name"] == service_name)
        await client.post(
            f"/api/v2/workspaces/{workspace_id}/services/{service['id']}/restart")
        for _ in range(45):
            await asyncio.sleep(2)
            row = (await client.get(
                f"/api/v2/workspaces/{workspace_id}/services/{service['id']}")).json()
            if row.get("observed_state") == "healthy":
                return
        raise AcceptanceFailed("服务重启后未恢复 healthy")


async def run(project_id: int, service_name: str) -> dict:
    ctx, opened, preview_url = await _open(project_id, service_name)
    evidence: dict = {
        "project_id": project_id, "service": service_name, "preview_url": preview_url,
        "open": {k: opened.get(k) for k in ("session_id", "mode", "url", "title")},
        "steps": [],
    }
    try:
        _require(opened.get("mode") == "preview", evidence["open"])
        snap = await _wait_until(ctx, lambda text: "文件管理系统" in text,
                                 desc="首页加载")
        evidence["steps"].append({"step": "open", "title": snap.get("title"),
                                  "text": _text(snap)})

        # 合法 .txt 上传
        result, snap = await _upload(ctx, snap, f"uploads_test/{TEXT_FILE}")
        _require(str(result.get("status")) == "succeeded", result)
        snap = await _wait_until(ctx, lambda text: TEXT_FILE in text and "上传成功" in text,
                                 desc="上传 hello.txt")
        evidence["steps"].append({"step": "upload_text", "text": _text(snap)})

        # 非法类型被拒
        _result, snap = await _upload(ctx, snap, "uploads_test/bad.exe")
        snap = await _wait_until(ctx, lambda text: "不支持的文件类型" in text,
                                 desc="非法类型错误提示")
        _require("bad.exe" not in _text(snap), _text(snap))
        evidence["steps"].append({"step": "reject_bad_type", "text": _text(snap)})

        # 超过 2MB 被拒
        _result, snap = await _upload(ctx, snap, "uploads_test/big.txt")
        snap = await _wait_until(ctx, lambda text: "文件过大" in text or "2MB" in text,
                                 desc="超限错误提示")
        evidence["steps"].append({"step": "reject_oversize", "text": _text(snap)})

        # 合法 .png 上传
        _result, snap = await _upload(ctx, snap, f"uploads_test/{IMAGE_FILE}")
        snap = await _wait_until(ctx, lambda text: IMAGE_FILE in text and ".PNG" in text,
                                 desc="上传 photo.png")
        evidence["steps"].append({"step": "upload_image", "text": _text(snap)})

        # 预览文本（photo.png 在前，hello.txt 在后）
        preview_buttons = _find_all(snap, "button", "预览")
        _require(len(preview_buttons) >= 2, preview_buttons)
        _result, snap = await _click_element(ctx, snap, preview_buttons[1]["element_id"])
        snap = await _wait_until(ctx, lambda text: "hello world from E2E" in text,
                                 desc="文本预览")
        evidence["steps"].append({"step": "preview_text", "text": _text(snap)})
        result, snap = await _click(ctx, snap, "button", "关闭")

        # 重命名 hello.txt
        rename_buttons = _find_all(snap, "button", "重命名")
        _require(len(rename_buttons) >= 2, rename_buttons)
        _result, snap = await _click_element(ctx, snap, rename_buttons[1]["element_id"])
        snap = await _wait_until(ctx, lambda text: "重命名文件" in text, desc="重命名模态框")
        name_input = _find(snap, "textbox", "请输入新文件名")
        snap = await _fill_element(ctx, snap, name_input["element_id"], RENAMED)
        _result, snap = await _click(ctx, snap, "button", "确定")
        snap = await _wait_until(
            ctx, lambda text: RENAMED in text and "重命名成功" in text
            and TEXT_FILE not in text,
            desc="重命名保存",
        )
        evidence["steps"].append({"step": "rename", "text": _text(snap)})

        # 删除重命名后的文件（第二行 → 确认弹窗 → 删除）
        delete_buttons = _find_all(snap, "button", "删除")
        _require(len(delete_buttons) >= 2, delete_buttons)
        _result, snap = await _click_element(ctx, snap, delete_buttons[1]["element_id"])
        snap = await _wait_until(ctx, lambda text: "确定要删除" in text, desc="删除确认弹窗")
        all_delete = _find_all(snap, "button", "删除")
        _require(bool(all_delete), all_delete)
        _result, snap = await _click_element(ctx, snap, all_delete[-1]["element_id"])
        snap = await _wait_until(ctx, lambda text: "删除成功" in text and RENAMED not in text,
                                 desc="删除完成")
        evidence["steps"].append({"step": "delete", "text": _text(snap)})

        # 刷新后一致
        opened2 = await session_service.tool_open(ctx, {"url": preview_url})
        snap = await _wait_until(
            ctx, lambda text: IMAGE_FILE in text and RENAMED not in text,
            desc="刷新后一致",
        )
        evidence["steps"].append({"step": "reload", "text": _text(snap)})

        # 重启服务后文件与元数据仍在
        await _restart_service(project_id, service_name)
        opened3 = await session_service.tool_open(ctx, {"url": preview_url})
        snap = await _wait_until(
            ctx, lambda text: IMAGE_FILE in text and "B" in text and RENAMED not in text,
            desc="重启后数据仍存在",
        )
        evidence["steps"].append({"step": "after_restart", "text": _text(snap)})

        evidence["reloaded_title"] = opened2.get("title")
        evidence["restart_title"] = opened3.get("title")
        evidence["result"] = "passed"
        evidence["finished_at"] = time.time()
    except AcceptanceFailed as exc:
        evidence["error"] = str(exc)
        evidence["result"] = "failed"
        evidence["finished_at"] = time.time()
        try:
            evidence["console"] = await session_service.tool_console(ctx, {})
        except Exception:  # noqa: BLE001
            pass
    finally:
        try:
            async with AsyncSessionLocal() as db:
                row = await session_service._load_run_session(db, ctx)
                if row is not None:
                    await session_service.close_session(db, row)
        except Exception:  # noqa: BLE001
            pass
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description="L2-03 文件管理系统独立浏览器验收")
    parser.add_argument("--project-id", type=int, required=True)
    parser.add_argument("--service", default="file-app")
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    evidence = asyncio.run(run(args.project_id, args.service))
    out = Path(args.out or f"/tmp/l2-03-acceptance-{int(time.time())}.json")
    out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, default=str),
                   encoding="utf-8")
    print(f"[result] {evidence.get('result')} out={out}")
    return 0 if evidence.get("result") == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
