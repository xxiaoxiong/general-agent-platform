"""L3-01 库存管理系统：独立浏览器验收（不依赖被测模型）。

场景：建 2 商品（阈值 20/5）→ 入库 100 → 出库 30 → 再出库 80 被拒 →
预警与统计一致 → 刷新 → 重启服务 → 390px 视口无横向溢出。
重复 request_id 幂等由 sandbox 内 l3_01_api_check.py 单独核对。

运行（backend 容器内）：
    docker cp backend/scripts/l3_01_acceptance.py ai_plat_backend:/tmp/
    docker exec -e PYTHONPATH=/app -w /app ai_plat_backend \
      python /tmp/l3_01_acceptance.py --project-id 44 --out /tmp/l3-01-acceptance.json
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


def _number_fields(snapshot: dict) -> list[dict]:
    return [
        item for item in snapshot.get("elements") or []
        if item.get("role") == "textbox" and item.get("input_type") == "number"
    ]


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


async def _fill(ctx: RuntimeContext, snapshot: dict, name_hint: str, value: str) -> dict:
    element = _find(snapshot, "textbox", name_hint)
    return await _fill_element(ctx, snapshot, element["element_id"], value)


async def _select_value(ctx: RuntimeContext, snapshot: dict, index: int,
                        value: str) -> dict:
    combos = _find_all(snapshot, "combobox")
    _require(len(combos) > index, f"缺少第 {index + 1} 个下拉框: {combos}")
    _result, snap = await _action(ctx, snapshot, {
        "action": "select", "element_id": combos[index]["element_id"], "value": value,
    })
    return snap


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
        run_id = f"l3-01-acceptance-{uuid.uuid4().hex[:8]}"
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
        snap = await _wait_until(ctx, lambda text: "库存管理系统" in text,
                                 desc="首页加载")
        evidence["steps"].append({"step": "open", "title": snap.get("title"),
                                  "text": _text(snap)})

        # 创建两个商品：验收商品阈值 20，预警商品阈值 5
        snap = await _fill(ctx, snap, "商品名称", "验收商品")
        snap = await _fill(ctx, snap, "商品SKU", "ACC-001")
        snap = await _fill(ctx, snap, "预警阈值", "20")
        _result, snap = await _click(ctx, snap, "button", "创建商品")
        snap = await _wait_until(
            ctx, lambda text: "验收商品 - SKU:ACC-001 Stock:0 Threshold:20" in text,
            desc="创建验收商品",
        )
        snap = await _fill(ctx, snap, "商品名称", "预警商品")
        snap = await _fill(ctx, snap, "商品SKU", "WARN-001")
        snap = await _fill(ctx, snap, "预警阈值", "5")
        _result, snap = await _click(ctx, snap, "button", "创建商品")
        snap = await _wait_until(
            ctx, lambda text: "预警商品 - SKU:WARN-001 Stock:0 Threshold:5" in text,
            desc="创建预警商品",
        )
        _require("2\n商品总数" in _text(snap), _text(snap))
        _require("2\n预警数量" in _text(snap), _text(snap))
        evidence["steps"].append({"step": "create_products", "text": _text(snap)})

        # 入库 100（商品 id=1）
        snap = await _select_value(ctx, snap, 0, "1")
        numbers = _number_fields(snap)
        _require(len(numbers) >= 3, numbers)
        snap = await _fill_element(ctx, snap, numbers[1]["element_id"], "100")
        _result, snap = await _click(ctx, snap, "button", "执行入库")
        snap = await _wait_until(
            ctx, lambda text: "入库成功" in text and "Stock:100" in text,
            desc="入库 100",
        )
        evidence["steps"].append({"step": "inbound_100", "text": _text(snap)})

        # 出库 30
        snap = await _select_value(ctx, snap, 1, "1")
        numbers = _number_fields(snap)
        snap = await _fill_element(ctx, snap, numbers[2]["element_id"], "30")
        _result, snap = await _click(ctx, snap, "button", "执行出库")
        snap = await _wait_until(
            ctx, lambda text: "出库成功" in text and "Stock:70" in text,
            desc="出库 30",
        )
        evidence["steps"].append({"step": "outbound_30", "text": _text(snap)})

        # 出库 80 必须被拒绝
        numbers = _number_fields(snap)
        snap = await _fill_element(ctx, snap, numbers[2]["element_id"], "80")
        _result, snap = await _click(ctx, snap, "button", "执行出库")
        snap = await _wait_until(
            ctx, lambda text: "库存不足" in text and "当前 70" in text,
            desc="库存不足拒绝",
        )
        _require("Stock:70" in _text(snap), _text(snap))
        evidence["steps"].append({"step": "reject_insufficient", "text": _text(snap)})

        # 预警与统计一致
        _require("预警商品 - SKU:WARN-001 Stock:0 Threshold:5" in _text(snap), _text(snap))
        _require("2\n商品总数" in _text(snap), _text(snap))
        _require("70\n总库存" in _text(snap), _text(snap))
        _require("1\n预警数量" in _text(snap), _text(snap))
        evidence["steps"].append({"step": "stats_and_warning", "text": _text(snap)})

        # 刷新后一致
        opened2 = await session_service.tool_open(ctx, {"url": preview_url})
        snap = await _wait_until(
            ctx, lambda text: "Stock:70" in text and "1\n预警数量" in text,
            desc="刷新后一致",
        )
        evidence["steps"].append({"step": "reload", "text": _text(snap)})

        # 重启服务后数据仍在
        await _restart_service(project_id, service_name)
        opened3 = await session_service.tool_open(ctx, {"url": preview_url})
        snap = await _wait_until(
            ctx, lambda text: "Stock:70" in text and "预警商品 - SKU:WARN-001" in text,
            desc="重启后数据仍存在",
        )
        evidence["steps"].append({"step": "after_restart", "text": _text(snap)})

        # 390px 移动视口无横向溢出
        await session_service.tool_open(ctx, {
            "url": preview_url, "viewport_width": 390, "viewport_height": 844,
        })
        snap = await _wait_until(ctx, lambda text: "库存管理系统" in text,
                                 desc="移动视口加载")
        layout = snap.get("layout") or {}
        viewport = snap.get("viewport") or {}
        _require(int(viewport.get("width") or 0) == 390, viewport)
        _require(layout.get("horizontal_overflow") is False, layout)
        evidence["mobile"] = {"viewport": viewport, "layout": layout}
        evidence["steps"].append({"step": "mobile_390", "text": _text(snap),
                                  "layout": layout, "viewport": viewport})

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
    parser = argparse.ArgumentParser(description="L3-01 库存系统独立浏览器验收")
    parser.add_argument("--project-id", type=int, required=True)
    parser.add_argument("--service", default="inventory-app")
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    evidence = asyncio.run(run(args.project_id, args.service))
    out = Path(args.out or f"/tmp/l3-01-acceptance-{int(time.time())}.json")
    out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, default=str),
                   encoding="utf-8")
    print(f"[result] {evidence.get('result')} out={out}")
    return 0 if evidence.get("result") == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
