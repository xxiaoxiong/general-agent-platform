"""L1-03 多步骤表单：独立浏览器验收（不依赖被测模型）。

用平台真实 Browser Service + Preview Grant 执行：
空提交错误提示 → 合法填写进入第 2 步 → 填写第 2 步进入第 3 步 →
返回第 2 步数据保留 → 提交成功。

运行（backend 容器内）：
    docker cp backend/scripts/l1_03_acceptance.py ai_plat_backend:/tmp/
    docker exec -e PYTHONPATH=/app -w /app ai_plat_backend \
      python /tmp/l1_03_acceptance.py --project-id 37 --out /tmp/l1-03-acceptance.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
import uuid
from pathlib import Path

import httpx

from app.core.security import create_access_token
from app.services.agent_runtime.context import RunScope, RuntimeContext
from app.services.browser import session_service


def _text(snapshot: dict) -> str:
    return str(snapshot.get("text_excerpt") or "")


class AcceptanceFailed(Exception):
    """业务验收断言失败（保存证据后以 failed 退出）。"""


def _require(condition: bool, detail: Any) -> None:
    if not condition:
        raise AcceptanceFailed(str(detail))


def _find(snapshot: dict, role: str, name: str) -> dict:
    for item in snapshot.get("elements") or []:
        if str(item.get("role") or "") == role and name in str(item.get("name") or ""):
            return item
    raise AssertionError(f"页面缺少元素 role={role} name~{name}: {snapshot.get('elements')}")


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
        assert service is not None, f"缺少服务 {service_name}"
        if service.get("observed_state") != "healthy":
            await client.post(
                f"/api/v2/workspaces/{workspace_id}/services/{service['id']}/restart")
            for _ in range(30):
                await asyncio.sleep(2)
                service = (await client.get(
                    f"/api/v2/workspaces/{workspace_id}/services/{service['id']}")).json()
                if service.get("observed_state") == "healthy":
                    break
        assert service.get("observed_state") == "healthy", service
        grant = (await client.post(
            f"/api/v2/workspaces/{workspace_id}/services/{service['id']}/preview-grants",
            json={"ttl_seconds": 900},
        )).json()
        run_id = f"l1-03-acceptance-{uuid.uuid4().hex[:8]}"
        ctx = RuntimeContext(
            scope=RunScope(user_id=2), run_id=run_id, thread_id=f"thread-{run_id}",
            agent_id=1, session_id=None, project_id=project_id,
        )
        opened = await session_service.tool_open(ctx, {"url": grant["url"]})
        return ctx, opened, str(grant.get("url") or "")


async def _snap(ctx: RuntimeContext) -> dict:
    return await session_service.tool_snapshot(ctx, {})


async def _fill(ctx: RuntimeContext, snapshot: dict, role: str, name: str, value: str) -> dict:
    element = _find(snapshot, role, name)
    await session_service.tool_action(ctx, {
        "action": "fill",
        "action_id": f"fill-{uuid.uuid4().hex[:10]}",
        "tab_id": snapshot.get("tab_id") or "",
        "snapshot_id": snapshot.get("snapshot_id") or "",
        "element_id": element["element_id"],
        "value": value,
    })
    return await _snap(ctx)


async def _click(ctx: RuntimeContext, snapshot: dict, role: str, name: str) -> dict:
    _result, snap = await _click_result(ctx, snapshot, role, name)
    return snap


async def _click_result(ctx: RuntimeContext, snapshot: dict, role: str,
                        name: str) -> tuple[dict, dict]:
    element = _find(snapshot, role, name)
    result = await session_service.tool_action(ctx, {
        "action": "click",
        "action_id": f"click-{uuid.uuid4().hex[:10]}",
        "tab_id": snapshot.get("tab_id") or "",
        "snapshot_id": snapshot.get("snapshot_id") or "",
        "element_id": element["element_id"],
    })
    return result, await _snap(ctx)


async def run(project_id: int, service_name: str) -> dict:
    ctx, opened, preview_url = await _open(project_id, service_name)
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

        # 1) 空提交：错误提示
        snap_err = await _click(ctx, snap, "button", "下一步")
        err_text = _text(snap_err)
        _require("姓名是必填项" in err_text, err_text)
        _require("请输入有效的邮箱地址" in err_text, err_text)
        evidence["steps"].append({"step": "empty_submit", "title": snap_err.get("title"),
                                  "text": err_text})

        # 2) 合法填写进入第 2 步
        snap = await _fill(ctx, snap_err, "textbox", "姓名", "张三")
        snap = await _fill(ctx, snap, "textbox", "邮箱", "test@example.com")
        snap_step2 = await _click(ctx, snap, "button", "下一步")
        step2_text = _text(snap_step2)
        _require("第 2 步" in step2_text, step2_text)
        _require("地址" in step2_text and "手机号" in step2_text, step2_text)
        evidence["steps"].append({"step": "to_step_2", "title": snap_step2.get("title"),
                                  "text": step2_text})

        # 3) 填写第 2 步进入第 3 步
        snap = await _fill(ctx, snap_step2, "textbox", "地址", "上海市浦东新区")
        snap = await _fill(ctx, snap, "textbox", "手机号", "13800138000")
        snap_step3 = await _click(ctx, snap, "button", "下一步")
        step3_text = _text(snap_step3)
        _require("第 3 步" in step3_text or "确认" in step3_text, step3_text)
        evidence["steps"].append({"step": "to_step_3", "title": snap_step3.get("title"),
                                  "text": step3_text})

        # 4) 返回上一步：数据保留
        snap_back = await _click(ctx, snap_step3, "button", "上一步")
        back_text = _text(snap_back)
        _require("第 2 步" in back_text, back_text)
        address = _find(snap_back, "textbox", "地址")
        phone = _find(snap_back, "textbox", "手机号")
        _require(address.get("filled") is True and phone.get("filled") is True, snap_back)
        evidence["steps"].append({"step": "back_keep_data", "title": snap_back.get("title"),
                                  "text": back_text, "address_filled": address.get("filled"),
                                  "phone_filled": phone.get("filled")})

        # 5) 再次前进并提交
        snap = await _click(ctx, snap_back, "button", "下一步")
        element = _find(snap, "button", "提交")
        result = await session_service.tool_action(ctx, {
            "action": "click",
            "action_id": f"click-{uuid.uuid4().hex[:10]}",
            "tab_id": snap.get("tab_id") or "",
            "snapshot_id": snap.get("snapshot_id") or "",
            "element_id": element["element_id"],
        })
        if str(result.get("status")) == "blocked" or str(
            result.get("error_type") or ""
        ) == "confirmation_required":
            # 提交表单是高风险管理动作：确认后执行（等价 Agent 的 browser_confirm_action）。
            # 确认必须紧接着阻塞动作执行，中间不能再取 Snapshot（会刷新 element 引用）。
            await session_service.tool_confirm(ctx, {})
        snap_done = await _snap(ctx)
        done_text = _text(snap_done)
        evidence["submit_result"] = result
        evidence["console"] = await session_service.tool_console(ctx, {})
        evidence["done_text"] = done_text
        submit_ok = (
            "提交成功" in done_text or "提交摘要" in done_text or "姓名：" in done_text
        )
        evidence["steps"].append({"step": "submit_success", "title": snap_done.get("title"),
                                  "text": done_text, "ok": submit_ok})
        evidence["result"] = "passed" if submit_ok else "failed"
        evidence["finished_at"] = time.time()
    except AcceptanceFailed as exc:
        evidence["error"] = str(exc)
        evidence["result"] = "failed"
        evidence["finished_at"] = time.time()
    finally:
        try:
            await session_service.close_session(ctx)
        except Exception:  # noqa: BLE001
            pass
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description="L1-03 多步骤表单独立浏览器验收")
    parser.add_argument("--project-id", type=int, required=True)
    parser.add_argument("--service", default="multistep-form")
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    evidence = asyncio.run(run(args.project_id, args.service))
    out = Path(args.out or f"/tmp/l1-03-acceptance-{int(time.time())}.json")
    out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, default=str),
                   encoding="utf-8")
    print(f"[result] {evidence.get('result')} out={out}")
    return 0 if evidence.get("result") == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
