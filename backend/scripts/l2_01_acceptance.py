"""L2-01 个人记账系统：独立浏览器验收（不依赖被测模型）。

场景：新增收入/支出 → 列表与分类汇总 → 日期筛选 → 删除（高风险确认）→
刷新后数据一致 → 重启服务后数据仍存在。

运行（backend 容器内）：
    docker cp backend/scripts/l2_01_acceptance.py ai_plat_backend:/tmp/
    docker exec -e PYTHONPATH=/app -w /app ai_plat_backend \
      python /tmp/l2_01_acceptance.py --project-id 38 --out /tmp/l2-01-acceptance.json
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


def _find(snapshot: dict, role: str, name: str) -> dict:
    matches = _find_all(snapshot, role, name)
    if matches:
        return matches[0]
    raise AcceptanceFailed(f"缺少元素 role={role} name~{name}: {snapshot.get('elements')}")


def _find_all(snapshot: dict, role: str, name: str) -> list[dict]:
    return [
        item for item in snapshot.get("elements") or []
        if str(item.get("role") or "") == role and name in str(item.get("name") or "")
    ]


def _find_n(snapshot: dict, role: str, name: str, index: int) -> dict:
    matches = _find_all(snapshot, role, name)
    if len(matches) > index:
        return matches[index]
    raise AcceptanceFailed(
        f"缺少第 {index + 1} 个元素 role={role} name~{name}: {snapshot.get('elements')}"
    )


async def _close(ctx: RuntimeContext) -> None:
    async with AsyncSessionLocal() as db:
        row = await session_service._load_run_session(db, ctx)
        if row is not None:
            await session_service.close_session(db, row)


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
        run_id = f"l2-01-acceptance-{uuid.uuid4().hex[:8]}"
        ctx = RuntimeContext(
            scope=RunScope(user_id=2), run_id=run_id, thread_id=f"thread-{run_id}",
            agent_id=1, session_id=None, project_id=project_id,
        )
        opened = await session_service.tool_open(ctx, {"url": grant["url"]})
        await asyncio.sleep(1.2)
        return ctx, opened, str(grant.get("url") or "")


async def _snap(ctx: RuntimeContext) -> dict:
    return await session_service.tool_snapshot(ctx, {})


async def _wait_until(ctx: RuntimeContext, predicate, *, desc: str = "",
                      timeout: float = 8.0) -> dict:
    """轮询 Snapshot，直到文本满足条件（避免 POST/渲染竞态）。"""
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


async def _wait_for(ctx: RuntimeContext, tokens: tuple[str, ...], *,
                    timeout: float = 8.0) -> dict:
    return await _wait_until(
        ctx, lambda text: all(token in text for token in tokens),
        desc=str(tokens), timeout=timeout,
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
    # 高风险动作被拦截时，确认必须紧接原动作执行：先 Snapshot 会让
    # pending_action 的 snapshot_id 过期，确认报 stale_element_ref。
    if snapshot_on_blocked is False and str(result.get("status")) == "blocked":
        return result, snapshot
    return result, await _snap(ctx)


async def _click(ctx: RuntimeContext, snapshot: dict, role: str, name: str) -> tuple[dict, dict]:
    """点击并按需确认高风险动作（表单提交按钮会被策略拦截）。"""
    element = _find(snapshot, role, name)
    result, snap = await _action(ctx, snapshot, {
        "action": "click", "element_id": element["element_id"],
    }, snapshot_on_blocked=False)
    if str(result.get("status")) == "blocked" or str(
        result.get("error_type") or ""
    ) == "confirmation_required":
        confirmed = await session_service.tool_confirm(ctx, {})
        result = {"blocked": result, "confirmed": confirmed}
        snap = await _snap(ctx)
    return result, snap


async def _fill(ctx: RuntimeContext, snapshot: dict, name_hint: str, value: str,
                trace: list | None = None) -> dict:
    element = _find(snapshot, "textbox", name_hint)
    result, snap = await _action(ctx, snapshot, {
        "action": "fill", "element_id": element["element_id"], "value": value,
    })
    if trace is not None:
        trace.append({"op": "fill", "hint": name_hint, "value": value,
                      "status": result.get("status"),
                      "element_state": result.get("element_state"),
                      "message": str(result.get("message") or "")[:200]})
    return snap


async def _click_element(ctx: RuntimeContext, snapshot: dict,
                         element_id: str) -> tuple[dict, dict]:
    """按 element_id 点击并按需确认高风险动作。"""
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


async def _fill_element(ctx: RuntimeContext, snapshot: dict, element_id: str,
                        value: str) -> dict:
    _result, snap = await _action(ctx, snapshot, {
        "action": "fill", "element_id": element_id, "value": value,
    })
    return snap


async def _select(ctx: RuntimeContext, snapshot: dict, name_hint: str, option: str,
                  trace: list | None = None) -> dict:
    element = _find(snapshot, "combobox", name_hint)
    result, snap = await _action(ctx, snapshot, {
        "action": "select", "element_id": element["element_id"], "option": option,
    })
    if trace is not None:
        trace.append({"op": "select", "hint": name_hint, "option": option,
                      "status": result.get("status"),
                      "element_state": result.get("element_state"),
                      "message": str(result.get("message") or "")[:200]})
    return snap


async def _add_record(ctx: RuntimeContext, snap: dict, *, kind: str, amount: str,
                      category: str, date: str, remark: str,
                      trace: list | None = None,
                      wait_for: tuple[str, ...] = ()) -> tuple[dict, dict]:
    snap = await _select(ctx, snap, "请选择", kind, trace)
    snap = await _fill(ctx, snap, "0.00", amount, trace)
    snap = await _fill(ctx, snap, "如：餐饮、工资、交通", category, trace)
    date_inputs = [
        item for item in snap.get("elements") or []
        if item.get("role") == "textbox" and item.get("input_type") == "date"
    ]
    _require(bool(date_inputs), f"缺少日期输入框: {snap.get('elements')}")
    result, snap = await _action(ctx, snap, {
        "action": "fill", "element_id": date_inputs[0]["element_id"], "value": date,
    })
    if trace is not None:
        trace.append({"op": "fill", "hint": "date", "value": date,
                      "status": result.get("status"),
                      "element_state": result.get("element_state"),
                      "message": str(result.get("message") or "")[:200]})
    snap = await _fill(ctx, snap, "可选备注", remark, trace)
    result, snap = await _click(ctx, snap, "button", "添加记录")
    if trace is not None:
        trace.append({"op": "click", "hint": "添加记录",
                      "status": result.get("blocked", {}).get("status")
                      if isinstance(result.get("blocked"), dict) else result.get("status"),
                      "confirmed": result.get("confirmed", {}).get("status")
                      if isinstance(result.get("confirmed"), dict) else None,
                      "message": str(((result.get("confirmed") or {}).get("message")
                                      if isinstance(result.get("confirmed"), dict)
                                      else result.get("message")) or "")[:200]})
    if wait_for:
        snap = await _wait_for(ctx, wait_for)
    return result, snap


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
        snap = await _wait_for(ctx, ("记录列表",))
        evidence["steps"].append({"step": "open", "title": snap.get("title"),
                                  "text": _text(snap)})

        trace1: list = []
        trace2: list = []
        add1, snap = await _add_record(ctx, snap, kind="收入", amount="200", category="奖金",
                                       date="2026-12-02", remark="项目奖金", trace=trace1,
                                       wait_for=("200", "奖金"))
        add2, snap = await _add_record(ctx, snap, kind="支出", amount="50", category="餐饮",
                                       date="2026-12-02", remark="团队午餐", trace=trace2,
                                       wait_for=("50", "餐饮"))
        # 增加一条不同日期的记录，用于验证日期筛选真的排除范围外数据
        trace3: list = []
        add3, snap = await _add_record(ctx, snap, kind="支出", amount="25", category="交通",
                                       date="2026-11-01", remark="旧日期记录", trace=trace3,
                                       wait_for=("25", "旧日期记录"))
        list_text = _text(snap)
        evidence["steps"].append({"step": "add_records", "result1": add1, "result2": add2,
                                  "result3": add3, "trace1": trace1, "trace2": trace2,
                                  "trace3": trace3, "text": list_text})
        print("[add1]", json.dumps(add1, ensure_ascii=False, default=str)[:600])
        print("[add2]", json.dumps(add2, ensure_ascii=False, default=str)[:600])
        print("[add3]", json.dumps(add3, ensure_ascii=False, default=str)[:600])
        print("[list]", list_text[:500])
        _require("奖金" in list_text and "餐饮" in list_text, list_text)
        _require("200" in list_text and "50" in list_text, list_text)
        _require("旧日期记录" in list_text, list_text)

        # 日期筛选（当日）
        date_fields = [
            item for item in snap.get("elements") or []
            if item.get("role") == "textbox" and item.get("input_type") == "date"
        ]
        _require(len(date_fields) >= 2, date_fields)
        _result, snap = await _action(ctx, snap, {
            "action": "fill", "element_id": date_fields[-2]["element_id"],
            "value": "2026-12-02",
        })
        _result, snap = await _action(ctx, snap, {
            "action": "fill", "element_id": date_fields[-1]["element_id"],
            "value": "2026-12-02",
        })
        _click_result, snap = await _click(ctx, snap, "button", "筛选")
        snap = await _wait_for(ctx, ("奖金", "餐饮"))
        filter_text = _text(snap)
        _require("奖金" in filter_text and "餐饮" in filter_text, filter_text)
        _require("旧日期记录" not in filter_text, filter_text)
        evidence["steps"].append({"step": "filter_by_date", "text": filter_text})

        # 编辑第二条（餐饮）记录：金额 50 → 60，备注改为“修改后午餐”
        edit_buttons = _find_all(snap, "button", "编辑")
        _require(len(edit_buttons) >= 2, f"编辑按钮不足: {snap.get('elements')}")
        _edit_result, snap = await _click_element(
            ctx, snap, edit_buttons[1]["element_id"])
        amount_edit = _find_n(snap, "textbox", "0.00", 1)
        snap = await _fill_element(ctx, snap, amount_edit["element_id"], "60")
        category_edit = _find_n(snap, "textbox", "如：餐饮、工资、交通", 1)
        snap = await _fill_element(ctx, snap, category_edit["element_id"], "餐饮")
        remark_edit = _find_n(snap, "textbox", "可选备注", 1)
        snap = await _fill_element(ctx, snap, remark_edit["element_id"], "修改后午餐")
        _save_result, snap = await _click(ctx, snap, "button", "保存修改")
        snap = await _wait_until(
            ctx, lambda text: "60.00" in text and "修改后午餐" in text,
            desc="编辑保存后列表更新",
        )
        evidence["steps"].append({"step": "edit_record", "text": _text(snap)})

        # 删除第一行（高风险语义 → 确认）
        delete_buttons = [
            item for item in snap.get("elements") or []
            if item.get("role") == "button" and "删除" in str(item.get("name") or "")
        ]
        _require(bool(delete_buttons), f"缺少删除按钮: {snap.get('elements')}")
        result, _ = await _action(ctx, snap, {
            "action": "click", "element_id": delete_buttons[0]["element_id"],
        }, snapshot_on_blocked=False)
        if str(result.get("status")) == "blocked" or str(
            result.get("error_type") or ""
        ) == "confirmation_required":
            await session_service.tool_confirm(ctx, {})
        snap = await _wait_until(
            ctx, lambda text: "奖金" not in text and "餐饮" in text,
            desc="删除奖金记录后列表更新",
        )
        after_delete = _text(snap)
        evidence["steps"].append({"step": "delete_one", "text": after_delete})

        # 刷新（重新打开预览）后核对持久化
        opened2 = await session_service.tool_open(ctx, {"url": preview_url})
        snap = await _wait_for(ctx, ("记录列表", "餐饮"))
        refresh_text = _text(snap)
        evidence["steps"].append({"step": "reload", "text": refresh_text})

        # 重启服务后再次打开，核对数据仍存在
        await _restart_service(project_id, service_name)
        opened3 = await session_service.tool_open(ctx, {"url": preview_url})
        snap = await _wait_for(ctx, ("记录列表", "餐饮"))
        restart_text = _text(snap)
        evidence["steps"].append({"step": "after_restart", "text": restart_text})

        _require("餐饮" in restart_text and "60.00" in restart_text, restart_text)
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
            await _close(ctx)
        except Exception:  # noqa: BLE001
            pass
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description="L2-01 个人记账系统独立浏览器验收")
    parser.add_argument("--project-id", type=int, required=True)
    parser.add_argument("--service", default="expense-app")
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    evidence = asyncio.run(run(args.project_id, args.service))
    out = Path(args.out or f"/tmp/l2-01-acceptance-{int(time.time())}.json")
    out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, default=str),
                   encoding="utf-8")
    print(f"[result] {evidence.get('result')} out={out}")
    return 0 if evidence.get("result") == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
