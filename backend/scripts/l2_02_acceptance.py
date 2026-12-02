"""L2-02 工单管理系统：独立浏览器验收（不依赖被测模型）。

场景：创建 2 个工单 → 分派（页面内模态框）→ 状态流转到已完成（第三次被拒）
→ 关键字搜索 → 状态/优先级筛选 → 刷新一致 → 重启服务后数据仍在。

运行（backend 容器内）：
    docker cp backend/scripts/l2_02_acceptance.py ai_plat_backend:/tmp/
    docker exec -e PYTHONPATH=/app -w /app ai_plat_backend \
      python /tmp/l2_02_acceptance.py --project-id 42 --out /tmp/l2-02-acceptance.json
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

TICKET_A = "打印机故障-验收A"
TICKET_B = "网络中断-验收B"


def _text(snapshot: dict) -> str:
    return str(snapshot.get("text_excerpt") or "")


class AcceptanceFailed(Exception):
    pass


def _require(condition: bool, detail: object) -> None:
    if not condition:
        raise AcceptanceFailed(str(detail))


def _find_all(snapshot: dict, role: str, name: str) -> list[dict]:
    return [
        item for item in snapshot.get("elements") or []
        if str(item.get("role") or "") == role and name in str(item.get("name") or "")
    ]


def _find(snapshot: dict, role: str, name: str) -> dict:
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


async def _fill(ctx: RuntimeContext, snapshot: dict, name_hint: str, value: str) -> dict:
    element = _find(snapshot, "textbox", name_hint)
    return await _fill_element(ctx, snapshot, element["element_id"], value)


async def _select_element(ctx: RuntimeContext, snapshot: dict, element_id: str,
                          option: str) -> dict:
    _result, snap = await _action(ctx, snapshot, {
        "action": "select", "element_id": element_id, "option": option,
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
        run_id = f"l2-02-acceptance-{uuid.uuid4().hex[:8]}"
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


async def _create_ticket(ctx: RuntimeContext, snap: dict, *, title: str, desc: str,
                         priority: str, assignee: str) -> dict:
    snap = await _fill(ctx, snap, "请输入工单标题", title)
    snap = await _fill(ctx, snap, "请输入工单描述", desc)
    # combobox 顺序：状态筛选、优先级筛选、创建表单优先级（后两者都含“3 - 普通”）
    priority_select = _find_n(snap, "combobox", "3 - 普通", 1)
    snap = await _select_element(ctx, snap, priority_select["element_id"], priority)
    if assignee:
        assignee_input = _find(snap, "textbox", "请输入指派人姓名")
        snap = await _fill_element(ctx, snap, assignee_input["element_id"], assignee)
    _result, snap = await _click(ctx, snap, "button", "创建工单")
    return await _wait_until(ctx, lambda text: "创建成功" in text and title in text,
                             desc=f"创建工单 {title}")


async def _filter_keyword(ctx: RuntimeContext, snap: dict, keyword: str,
                          absent: str = "") -> dict:
    field = _find(snap, "textbox", "关键字搜索（标题/描述）")
    snap = await _fill_element(ctx, snap, field["element_id"], keyword)
    _result, snap = await _click(ctx, snap, "button", "搜索")
    return await _wait_until(
        ctx, lambda text: keyword in text and (not absent or absent not in text),
        desc=f"搜索 {keyword}",
    )


async def run(project_id: int, service_name: str) -> dict:
    ctx, opened, preview_url = await _open(project_id, service_name)
    evidence: dict = {
        "project_id": project_id, "service": service_name, "preview_url": preview_url,
        "open": {k: opened.get(k) for k in ("session_id", "mode", "url", "title")},
        "steps": [],
    }
    try:
        _require(opened.get("mode") == "preview", evidence["open"])
        snap = await _wait_until(ctx, lambda text: "创建新工单" in text and "工单列表" in text,
                                 desc="首页加载")
        evidence["steps"].append({"step": "open", "title": snap.get("title"),
                                  "text": _text(snap)})

        snap = await _create_ticket(ctx, snap, title=TICKET_A, desc="三楼打印机卡纸",
                                    priority="1 - 最高", assignee="张三")
        snap = await _create_ticket(ctx, snap, title=TICKET_B, desc="会议室网络不可用",
                                    priority="3 - 普通", assignee="")
        evidence["steps"].append({"step": "create_tickets", "text": _text(snap)})

        # 关键字搜索隔离 B，然后为该行分派（页面内模态框）
        keyword = _find(snap, "textbox", "关键字搜索（标题/描述）")
        snap = await _fill_element(ctx, snap, keyword["element_id"], TICKET_B)
        _result, snap = await _click(ctx, snap, "button", "搜索")
        snap = await _wait_until(ctx, lambda text: TICKET_B in text and TICKET_A not in text,
                                 desc="搜索 B")
        _result, snap = await _click(ctx, snap, "button", "分派")
        snap = await _wait_until(ctx, lambda text: "分派工单" in text, desc="分派模态框")
        modal_input = _find_n(snap, "textbox", "请输入指派人姓名", 1)
        snap = await _fill_element(ctx, snap, modal_input["element_id"], "李四")
        _result, snap = await _click(ctx, snap, "button", "确定")
        snap = await _wait_until(ctx, lambda text: "更新成功" in text and "李四" in text,
                                 desc="分派保存")
        evidence["steps"].append({"step": "assign_ticket", "text": _text(snap)})

        # 重置筛选，搜索 A 并连续流转：待处理 → 处理中 → 已完成 → 再次流转被拒
        # 注意：应用在更新后会重新加载全量列表（筛选条件不保留），
        # 因此每次流转前重新按标题筛选，确保点击的是 A 的“流转”。
        _result, snap = await _click(ctx, snap, "button", "重置")
        snap = await _wait_until(ctx, lambda text: TICKET_A in text and TICKET_B in text,
                                 desc="重置筛选")
        snap = await _filter_keyword(ctx, snap, TICKET_A, absent=TICKET_B)
        status_log: list[str] = []
        for attempt in range(1, 4):
            _result, snap = await _click(ctx, snap, "button", "流转")
            if attempt <= 2:
                snap = await _wait_until(ctx, lambda text: "更新成功" in text,
                                         desc=f"第 {attempt} 次流转")
                # 更新后列表重置为全量，重新搜索 A 再进入下一次流转
                snap = await _filter_keyword(ctx, snap, TICKET_A, absent=TICKET_B)
            else:
                snap = await _wait_until(ctx, lambda text: "当前状态不可再流转" in text,
                                         desc="第三次流转被拒")
            status_log.append(_text(snap)[-500:])
        evidence["steps"].append({"step": "status_flow", "attempts": status_log,
                                  "text": _text(snap)})

        # 搜索 / 状态筛选 / 优先级筛选
        _result, snap = await _click(ctx, snap, "button", "重置")
        snap = await _wait_until(ctx, lambda text: TICKET_A in text and TICKET_B in text,
                                 desc="搜索前重置")
        keyword = _find(snap, "textbox", "关键字搜索（标题/描述）")
        snap = await _fill_element(ctx, snap, keyword["element_id"], "网络中断")
        _result, snap = await _click(ctx, snap, "button", "搜索")
        snap = await _wait_until(ctx, lambda text: TICKET_B in text and TICKET_A not in text,
                                 desc="关键字搜索 B")
        evidence["steps"].append({"step": "search", "text": _text(snap)})

        _result, snap = await _click(ctx, snap, "button", "重置")
        snap = await _wait_until(ctx, lambda text: TICKET_A in text,
                                 desc="搜索后重置")
        status_filter = _find(snap, "combobox", "全部状态")
        snap = await _select_element(ctx, snap, status_filter["element_id"], "已完成")
        _result, snap = await _click(ctx, snap, "button", "搜索")
        snap = await _wait_until(ctx, lambda text: TICKET_A in text and TICKET_B not in text,
                                 desc="状态筛选已完成")
        evidence["steps"].append({"step": "filter_status", "text": _text(snap)})

        _result, snap = await _click(ctx, snap, "button", "重置")
        snap = await _wait_until(ctx, lambda text: TICKET_B in text, desc="状态筛选后重置")
        priority_filter = _find(snap, "combobox", "全部优先级")
        snap = await _select_element(ctx, snap, priority_filter["element_id"], "1 - 最高")
        _result, snap = await _click(ctx, snap, "button", "搜索")
        snap = await _wait_until(ctx, lambda text: TICKET_A in text and TICKET_B not in text,
                                 desc="优先级筛选最高")
        evidence["steps"].append({"step": "filter_priority", "text": _text(snap)})

        # 刷新（重新打开预览）后一致
        opened2 = await session_service.tool_open(ctx, {"url": preview_url})
        snap = await _wait_until(
            ctx, lambda text: TICKET_A in text and TICKET_B in text
            and "张三" in text and "李四" in text,
            desc="刷新后数据一致",
        )
        evidence["steps"].append({"step": "reload", "text": _text(snap)})

        # 重启服务后仍存在
        await _restart_service(project_id, service_name)
        opened3 = await session_service.tool_open(ctx, {"url": preview_url})
        snap = await _wait_until(
            ctx, lambda text: TICKET_A in text and TICKET_B in text and "李四" in text,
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
    parser = argparse.ArgumentParser(description="L2-02 工单系统独立浏览器验收")
    parser.add_argument("--project-id", type=int, required=True)
    parser.add_argument("--service", default="ticket-app")
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    evidence = asyncio.run(run(args.project_id, args.service))
    out = Path(args.out or f"/tmp/l2-02-acceptance-{int(time.time())}.json")
    out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, default=str),
                   encoding="utf-8")
    print(f"[result] {evidence.get('result')} out={out}")
    return 0 if evidence.get("result") == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
