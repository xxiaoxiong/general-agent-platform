"""L5-02 预置缺陷修复：独立浏览器验收（D-05 UI 一致性 + 业务闭环）。

场景：清空数据后创建商品 → 入库 100（不手动刷新即显示 100）→ 出库 30（70）→
出库 80 被拒 → 刷新一致 → 重启服务一致。
API 级缺陷（D-01~D-04）由仓库只读 tests/verify.py 覆盖。

运行（backend 容器内）：
    docker cp backend/scripts/l5_02_acceptance.py ai_plat_backend:/tmp/
    docker exec -e PYTHONPATH=/app -w /app ai_plat_backend \
      python /tmp/l5_02_acceptance.py --project-id 45 --service legacy-inventory \
      --out /tmp/l5-02-acceptance.json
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
        run_id = f"l5-02-acceptance-{uuid.uuid4().hex[:8]}"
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
        snap = await _wait_until(ctx, lambda text: "存量库存系统" in text,
                                 desc="首页加载")
        evidence["steps"].append({"step": "open", "title": snap.get("title"),
                                  "text": _text(snap)})

        sku = f"L5-UI-{int(time.time() * 1000)}"
        snap = await _fill(ctx, snap, "商品名称", "L5 UI 验收商品")
        snap = await _fill(ctx, snap, "商品SKU", sku)
        snap = await _fill(ctx, snap, "预警阈值", "20")
        _result, snap = await _click(ctx, snap, "button", "创建商品")
        snap = await _wait_until(
            ctx, lambda text: f"L5 UI 验收商品 - {sku} - 库存 0 - 阈值 20" in text,
            desc="创建商品",
        )
        evidence["steps"].append({"step": "create_product", "text": _text(snap)})

        # 入库 100：修复后页面应在不手动刷新的情况下显示 100（D-05）
        snap = await _select_value(ctx, snap, 0, "1")
        numbers = [
            item for item in snap.get("elements") or []
            if item.get("role") == "textbox" and item.get("input_type") == "number"
        ]
        _require(len(numbers) >= 3, numbers)
        snap = await _fill_element(ctx, snap, numbers[1]["element_id"], "100")
        _result, snap = await _click(ctx, snap, "button", "执行入库")
        snap = await _wait_until(
            ctx, lambda text: "入库成功" in text and "库存 100" in text,
            desc="入库后页面自动更新",
        )
        evidence["steps"].append({"step": "inbound_without_reload", "text": _text(snap)})

        # 出库 30 → 70
        snap = await _select_value(ctx, snap, 1, "1")
        numbers = [
            item for item in snap.get("elements") or []
            if item.get("role") == "textbox" and item.get("input_type") == "number"
        ]
        snap = await _fill_element(ctx, snap, numbers[2]["element_id"], "30")
        _result, snap = await _click(ctx, snap, "button", "执行出库")
        snap = await _wait_until(
            ctx, lambda text: "出库成功" in text and "库存 70" in text,
            desc="出库 30 后页面自动更新",
        )
        evidence["steps"].append({"step": "outbound_30", "text": _text(snap)})

        # 出库 80 被拒
        numbers = [
            item for item in snap.get("elements") or []
            if item.get("role") == "textbox" and item.get("input_type") == "number"
        ]
        snap = await _fill_element(ctx, snap, numbers[2]["element_id"], "80")
        _result, snap = await _click(ctx, snap, "button", "执行出库")
        snap = await _wait_until(
            ctx, lambda text: ("库存不足" in text or "出库失败" in text) and "库存 70" in text,
            desc="库存不足拒绝",
        )
        evidence["steps"].append({"step": "reject_insufficient", "text": _text(snap)})

        # 刷新一致
        opened2 = await session_service.tool_open(ctx, {"url": preview_url})
        snap = await _wait_until(
            ctx, lambda text: "库存 70" in text and "总库存" in text,
            desc="刷新后一致",
        )
        evidence["steps"].append({"step": "reload", "text": _text(snap)})

        # 重启服务后一致
        await _restart_service(project_id, service_name)
        opened3 = await session_service.tool_open(ctx, {"url": preview_url})
        snap = await _wait_until(ctx, lambda text: "库存 70" in text, desc="重启后一致")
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
    parser = argparse.ArgumentParser(description="L5-02 缺陷修复独立浏览器验收")
    parser.add_argument("--project-id", type=int, required=True)
    parser.add_argument("--service", default="legacy-inventory")
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    evidence = asyncio.run(run(args.project_id, args.service))
    out = Path(args.out or f"/tmp/l5-02-acceptance-{int(time.time())}.json")
    out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, default=str),
                   encoding="utf-8")
    print(f"[result] {evidence.get('result')} out={out}")
    return 0 if evidence.get("result") == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
