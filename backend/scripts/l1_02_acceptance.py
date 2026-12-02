"""L1-02 响应式数据仪表盘：独立浏览器验收（不依赖被测模型）。

覆盖：默认汇总、图表类型切换（截图差异）、日期筛选、空状态、重置、
移动视口 390×844 无横向溢出、Console 无错误。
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


def _find(snapshot: dict, name_hint: str, role: str = "") -> dict:
    for item in snapshot.get("elements") or []:
        if role and str(item.get("role") or "") != role:
            continue
        if name_hint in str(item.get("name") or ""):
            return item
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
        run_id = f"l1-02-acceptance-{uuid.uuid4().hex[:8]}"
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


async def _screenshot(ctx: RuntimeContext) -> dict:
    return await session_service.tool_screenshot(ctx, {})


async def run(project_id: int, service_name: str) -> dict:
    ctx, opened, preview_url = await _open(project_id, service_name)
    evidence: dict = {
        "project_id": project_id, "service": service_name, "preview_url": preview_url,
        "open": {k: opened.get(k) for k in ("session_id", "mode", "url", "title")},
        "steps": [],
    }
    try:
        _require(opened.get("mode") == "preview", evidence["open"])
        _require(opened.get("title") == "响应式数据仪表盘", evidence["open"])
        snap = await _snap(ctx)
        snap = await _wait_until(ctx, lambda text: "49,190" in text, desc="默认汇总")
        _require("30" in _text(snap) and "0.06%" in _text(snap), _text(snap))
        evidence["steps"].append({"step": "open", "title": snap.get("title"),
                                  "text": _text(snap)})

        line_shot = await _screenshot(ctx)
        _result, snap = await _click(ctx, snap, "分类柱状图", "button")
        await asyncio.sleep(0.4)
        bar_shot = await _screenshot(ctx)
        _require(line_shot.get("sha256") != bar_shot.get("sha256"),
                 "切换图表类型后画面未变化")
        evidence["steps"].append({
            "step": "switch_chart", "text": _text(snap),
            "line_sha256": line_shot.get("sha256"),
            "bar_sha256": bar_shot.get("sha256"),
        })

        _result, snap = await _click(ctx, snap, "趋势折线图", "button")
        await asyncio.sleep(0.3)
        snap = await _fill(ctx, snap, "开始日期", "2025-12-01")
        snap = await _fill(ctx, snap, "结束日期", "2025-12-05")
        _result, snap = await _click(ctx, snap, "趋势折线图", "button")
        snap = await _wait_until(
            ctx, lambda text: "6,560" in text and "0.08%" in text, desc="日期筛选",
        )
        evidence["steps"].append({"step": "date_filter", "text": _text(snap)})

        snap = await _fill(ctx, snap, "开始日期", "2026-01-01")
        snap = await _fill(ctx, snap, "结束日期", "2026-01-02")
        _result, snap = await _click(ctx, snap, "趋势折线图", "button")
        snap = await _wait_until(ctx, lambda text: "暂无数据" in text, desc="空状态")
        _require("0%" in _text(snap) or "\n0\n" in _text(snap), _text(snap))
        _require("undefined" not in _text(snap), f"空状态出现 undefined：{_text(snap)}")
        evidence["steps"].append({"step": "empty_state", "text": _text(snap)})

        _result, snap = await _click(ctx, snap, "重置", "button")
        snap = await _wait_until(ctx, lambda text: "49,190" in text, desc="重置日期")
        evidence["steps"].append({"step": "reset", "text": _text(snap)})

        opened_mobile = await session_service.tool_open(ctx, {
            "url": preview_url, "viewport_width": 390, "viewport_height": 844,
        })
        snap = await _snap(ctx)
        layout = snap.get("layout") or {}
        viewport = snap.get("viewport") or {}
        _require(int(viewport.get("width") or 0) == 390, viewport)
        _require(layout.get("horizontal_overflow") is False, layout)
        _require("响应式数据仪表盘" in _text(snap), _text(snap)[:300])
        evidence["steps"].append({
            "step": "mobile_390",
            "text": _text(snap)[:500],
            "viewport": viewport,
            "layout": layout,
            "mobile_open": {k: opened_mobile.get(k) for k in ("mode", "title")},
        })

        console = await session_service.tool_console(ctx, {})
        _require(not console.get("error_count"), f"页面存在脚本错误：{console}")
        evidence["console"] = console
        evidence["result"] = "passed"
        evidence["finished_at"] = time.time()
    except Exception as exc:  # noqa: BLE001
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
    parser.add_argument("--service", default="dashboard")
    parser.add_argument("--out", default="/tmp/l1-02-acceptance.json")
    args = parser.parse_args()
    evidence = await run(args.project_id, args.service)
    Path(args.out).write_text(json.dumps(evidence, ensure_ascii=False, indent=2),
                              encoding="utf-8")
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    return 0 if evidence.get("result") == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
