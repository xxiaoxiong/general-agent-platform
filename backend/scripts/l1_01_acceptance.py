"""L1-01 待办事项应用：独立浏览器验收（不依赖被测模型）。

覆盖：新增、编辑、删除、全部/未完成/已完成筛选、刷新后 localStorage 保留。
编辑入口优先使用显式“编辑”按钮（可能触发 prompt）；未找到入口即判定失败。

运行（backend 容器内）：
    docker cp backend/scripts/l1_01_acceptance.py ai_plat_backend:/tmp/
    docker exec -e PYTHONPATH=/app -w /app ai_plat_backend \
      python /tmp/l1_01_acceptance.py --project-id 32 --out /tmp/l1-01-acceptance.json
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


def _text(snapshot: dict) -> str:
    return str(snapshot.get("text_excerpt") or "")


class AcceptanceFailed(Exception):
    pass


def _require(condition: bool, detail: object) -> None:
    if not condition:
        raise AcceptanceFailed(str(detail))


def _find_all(snapshot: dict, name_hint: str = "", role: str = "") -> list[dict]:
    return [
        item for item in snapshot.get("elements") or []
        if (not role or str(item.get("role") or "") == role)
        and (not name_hint or name_hint in str(item.get("name") or ""))
    ]


def _find(snapshot: dict, name_hint: str = "", role: str = "") -> dict:
    matches = _find_all(snapshot, name_hint, role)
    if matches:
        return matches[0]
    raise AcceptanceFailed(
        f"缺少元素 role={role or '*'} name~{name_hint}: {snapshot.get('elements')}"
    )


async def _open(project_id: int, service_name: str) -> tuple[RuntimeContext, dict, str]:
    token = create_access_token(2)
    headers = {"Authorization": f"Bearer {token}"}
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
            json={"ttl_seconds": 1200},
        )).json()
        run_id = f"l1-01-acceptance-{uuid.uuid4().hex[:8]}"
        ctx = RuntimeContext(
            scope=RunScope(user_id=2), run_id=run_id, thread_id=f"thread-{run_id}",
            agent_id=1, session_id=None, project_id=project_id,
        )
        opened = await session_service.tool_open(ctx, {"url": grant["url"]})
        await asyncio.sleep(1.0)
        return ctx, opened, str(grant.get("url") or "")


async def _snap(ctx: RuntimeContext) -> dict:
    return await session_service.tool_snapshot(ctx, {})


async def _wait_until(ctx: RuntimeContext, predicate, *, desc: str = "",
                      timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    snap = await _snap(ctx)
    while time.time() < deadline:
        if predicate(_text(snap)):
            return snap
        await asyncio.sleep(0.2)
        snap = await _snap(ctx)
    raise AcceptanceFailed(
        f"等待条件 {desc or predicate} 超时；当前页面：{_text(snap)[:800]}"
    )


async def _action(ctx: RuntimeContext, snapshot: dict, payload: dict) -> tuple[dict, dict]:
    body = {
        "action_id": f"{payload.get('action', 'act')}-{uuid.uuid4().hex[:10]}",
        "tab_id": snapshot.get("tab_id") or "",
        "snapshot_id": snapshot.get("snapshot_id") or "",
        **payload,
    }
    result = await session_service.tool_action(ctx, body)
    blocked = str(result.get("status")) == "blocked" or str(
        result.get("error_type") or "") == "confirmation_required"
    if blocked:
        confirmed = await session_service.tool_confirm(ctx, {})
        return {"blocked": result, "confirmed": confirmed}, await _snap(ctx)
    return result, await _snap(ctx)


async def _click(ctx: RuntimeContext, snapshot: dict, name_hint: str,
                 role: str = "") -> tuple[dict, dict]:
    element = _find(snapshot, name_hint, role)
    return await _action(ctx, snapshot, {
        "action": "click", "element_id": element["element_id"],
    })


async def _fill(ctx: RuntimeContext, snapshot: dict, name_hint: str,
                value: str) -> dict:
    element = _find(snapshot, name_hint, "textbox")
    _result, snap = await _action(ctx, snapshot, {
        "action": "fill", "element_id": element["element_id"], "value": value,
    })
    return snap


async def _delete_all(ctx: RuntimeContext, snapshot: dict) -> dict:
    snap = snapshot
    for _ in range(20):
        buttons = [
            item for item in snap.get("elements") or []
            if str(item.get("role") or "") in ("button", "")
            and str(item.get("name") or "").strip() in ("×", "删除", "x", "X")
        ]
        if not buttons:
            return snap
        _result, snap = await _action(ctx, snap, {
            "action": "click", "element_id": buttons[0]["element_id"],
        })
    return snap


async def run(project_id: int, service_name: str) -> dict:
    ctx, opened, preview_url = await _open(project_id, service_name)
    stamp = str(int(time.time()))
    first = f"买牛奶-{stamp}"
    second = f"买面包-{stamp}"
    edited = f"买牛奶和面包-{stamp}"
    evidence: dict = {
        "project_id": project_id, "service": service_name, "preview_url": preview_url,
        "open": {k: opened.get(k) for k in ("session_id", "mode", "url", "title")},
        "steps": [],
    }
    try:
        _require(opened.get("mode") == "preview", evidence["open"])
        _require(bool(str(opened.get("title") or "").strip()), "预览页标题为空")
        snap = await _snap(ctx)
        evidence["steps"].append({"step": "open", "title": snap.get("title"),
                                  "text": _text(snap)})

        snap = await _delete_all(ctx, snap)
        evidence["steps"].append({"step": "clean", "text": _text(snap)})

        snap = await _fill(ctx, snap, "输入新待办", first)
        _result, snap = await _click(ctx, snap, "添加")
        snap = await _wait_until(ctx, lambda text: first in text, desc="新增第一条")
        snap = await _fill(ctx, snap, "输入新待办", second)
        _result, snap = await _click(ctx, snap, "添加")
        snap = await _wait_until(ctx, lambda text: second in text, desc="新增第二条")
        _require(first in _text(snap) and second in _text(snap), _text(snap))
        evidence["steps"].append({"step": "add_two", "text": _text(snap)})

        # 完成第一条：点击待办文本（应用行为为切换完成状态）
        _result, snap = await _click(ctx, snap, first)
        snap = await _wait_until(
            ctx, lambda text: "未完成" in text, desc="切换完成状态", timeout=5,
        )
        evidence["steps"].append({"step": "toggle_first", "text": _text(snap)})

        _result, snap = await _click(ctx, snap, "未完成", "button")
        snap = await _wait_until(ctx, lambda text: second in text and first not in text,
                                 desc="未完成筛选")
        evidence["steps"].append({"step": "filter_active", "text": _text(snap)})

        _result, snap = await _click(ctx, snap, "已完成", "button")
        snap = await _wait_until(ctx, lambda text: first in text and second not in text,
                                 desc="已完成筛选")
        evidence["steps"].append({"step": "filter_completed", "text": _text(snap)})

        _result, snap = await _click(ctx, snap, "全部", "button")
        snap = await _wait_until(ctx, lambda text: first in text and second in text,
                                 desc="全部筛选")
        evidence["steps"].append({"step": "filter_all", "text": _text(snap)})

        # 编辑：必须存在显式编辑入口；prompt 场景预置文本响应。
        edit_controls = _find_all(snap, "编辑")
        _require(edit_controls, f"页面没有编辑入口（待办应用缺少编辑功能）：{_text(snap)[:500]}")
        await session_service.tool_dialog_response(ctx, {
            "action": "accept", "prompt_text": edited,
        })
        _result, snap = await _click(ctx, snap, "编辑")
        snap = await _wait_until(ctx, lambda text: edited in text, desc="编辑后文本生效")
        evidence["steps"].append({"step": "edit", "text": _text(snap),
                                  "dialog": await session_service.tool_console(ctx, {})})

        # 删除第二条：删除按钮按列表顺序（先清理后仅剩两条，第二条为 second）
        delete_buttons = [
            item for item in snap.get("elements") or []
            if str(item.get("role") or "") in ("button", "")
            and str(item.get("name") or "").strip() in ("×", "删除", "x", "X")
        ]
        _require(len(delete_buttons) >= 2, f"删除按钮数量异常：{snap.get('elements')}")
        _result, snap = await _action(ctx, snap, {
            "action": "click", "element_id": delete_buttons[1]["element_id"],
        })
        snap = await _wait_until(ctx, lambda text: second not in text,
                                 desc="删除第二条")
        _require(edited in _text(snap), _text(snap))
        evidence["steps"].append({"step": "delete", "text": _text(snap)})

        # 刷新：localStorage 持久化
        url = str(snap.get("url") or preview_url)
        _result, snap = await _action(ctx, snap, {"action": "navigate", "value": url})
        snap = await _wait_until(ctx, lambda text: edited in text, desc="刷新后保留")
        evidence["steps"].append({"step": "reload", "text": _text(snap)})

        evidence["console"] = await session_service.tool_console(ctx, {})
        _require(not evidence["console"].get("error_count"),
                 f"页面存在脚本错误：{evidence['console']}")
        evidence["result"] = "passed"
        evidence["finished_at"] = time.time()
    except Exception as exc:  # noqa: BLE001 保存失败证据
        evidence["result"] = "failed"
        evidence["error"] = f"{type(exc).__name__}: {exc}"
        evidence["finished_at"] = time.time()
        try:
            evidence["final_snapshot"] = await _snap(ctx)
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


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-id", type=int, required=True)
    parser.add_argument("--service", default="web")
    parser.add_argument("--out", default="/tmp/l1-01-acceptance.json")
    args = parser.parse_args()
    evidence = await run(args.project_id, args.service)
    Path(args.out).write_text(json.dumps(evidence, ensure_ascii=False, indent=2),
                              encoding="utf-8")
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    return 0 if evidence.get("result") == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
