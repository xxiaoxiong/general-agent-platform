"""L2-02 工单系统：sandbox 内直连接口的独立核对（补充浏览器验收）。

校验：工单状态/指派人、非法状态流转被拒绝且数据不变、标题/优先级校验。

运行（sandbox 容器内）：
    docker cp backend/scripts/l2_02_api_check.py gap-sbx-34-g1:/workspace/tool-outputs/
    docker exec gap-sbx-34-g1 python3 /workspace/tool-outputs/l2_02_api_check.py
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8080"
TICKET_A = "打印机故障-验收A"
TICKET_B = "网络中断-验收B"


def _req(path: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8") or "{}"
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = {"raw": body[:500]}
        return exc.code, parsed


def main() -> int:
    evidence: dict = {"checks": [], "result": "passed"}
    code, data = _req("/tickets")
    tickets = data.get("tickets") or []
    a = next((item for item in tickets if item.get("title") == TICKET_A), None)
    b = next((item for item in tickets if item.get("title") == TICKET_B), None)
    evidence["checks"].append({"check": "list", "code": code, "a": a, "b": b})
    ok = bool(
        code == 200 and a and b
        and a.get("status") == "已完成"
        and b.get("status") == "待处理"
        and b.get("assignee") == "李四"
    )
    evidence["checks"][-1]["passed"] = ok

    if b:
        code, data = _req("/tickets/update", "POST",
                          {"ticket_id": b["id"], "status": "已完成"})
        evidence["checks"].append({
            "check": "invalid_transition", "code": code, "response": data,
            "passed": code == 400 and "非法流转" in str(data.get("error") or ""),
        })
        _code, after = _req("/tickets")
        current = next(
            (item for item in (after.get("tickets") or []) if item.get("id") == b["id"]), None)
        evidence["checks"].append({
            "check": "invalid_transition_keeps_status", "status": (current or {}).get("status"),
            "passed": (current or {}).get("status") == "待处理",
        })

    code, data = _req("/tickets", "POST", {"title": "", "priority": 3})
    evidence["checks"].append({
        "check": "empty_title_rejected", "code": code, "response": data,
        "passed": code == 400,
    })
    code, data = _req("/tickets", "POST", {"title": "优先级校验", "priority": 9})
    evidence["checks"].append({
        "check": "invalid_priority_rejected", "code": code, "response": data,
        "passed": code == 400,
    })

    evidence["result"] = "passed" if all(
        item.get("passed") for item in evidence["checks"]) else "failed"
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    return 0 if evidence["result"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
