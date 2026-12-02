"""导入首轮基线结果到 Evaluation（改造前/首次尝试 vs 最终通过对比）。

只写入真实存在的失败 Run/验收证据；每项 outcome=fail，并保留证据文件与 Run ID。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import httpx

from app.core.security import create_access_token

DATASET_NAME = "Coding-Agent-E2E-v2（L1-L5）"
TASK_SET_VERSION = "coding-e2e-v2/2026-12-02"
FIRST_ROUND = {
    "L1-01": {
        "run_id": "36d854ce453d4830a36014113b73059c",
        "evidence": ["docs/evidence/l1-01-v8-completed.json",
                     "docs/evidence/l1-01-independent-acceptance.json"],
        "reason": "首轮 Run 声称编辑完成，但源码无编辑入口且完成状态切换重复绑定",
    },
    "L1-02": {
        "run_id": "dad79a4752dc443aa3e3dce9fe02a1be",
        "evidence": ["docs/evidence/l1-02-budget-blocked.json"],
        "reason": "首轮因预算阻塞，未完成浏览器验收",
    },
    "L1-03": {
        "run_id": "69195ac923af4f62a4578c7030093689",
        "evidence": ["docs/evidence/l1-03-baseline3.json"],
        "reason": "首轮点击 succeeded 但页面未变化，验收门禁误判",
    },
    "L2-01": {
        "run_id": "",
        "evidence": ["docs/evidence/l2-01-independent-acceptance-attempt3.json"],
        "reason": "首次独立验收被表单提交风险拦截且确认时序失败",
    },
    "L2-02": {
        "run_id": "300ecf00aad14164bf46ed8228c792b6",
        "evidence": ["docs/evidence/l2-02-run1-failed.json",
                     "docs/evidence/l2-02-run2-failed.json"],
        "reason": "首轮规划 research 阻塞编码 / 静态页与分派交互缺陷",
    },
    "L2-03": {
        "run_id": "e64ddeccfad744e481fdfba5ea6244bf",
        "evidence": ["docs/evidence/l2-03-run1-limit-exceeded.json"],
        "reason": "首轮上传链路缺少隐藏 file input 支持，模型 curl 循环超限",
    },
    "L3-01": {
        "run_id": "e836062e35ff4775ae67f6043370627b",
        "evidence": ["docs/evidence/l3-01-run2-failed.json",
                     "docs/evidence/l5-03-interrupt-resume.json"],
        "reason": "首轮运行中断，恢复前服务文件损坏 / GET / 404",
    },
    "L5-02": {
        "run_id": "93a3e2f8a10a453686c87efce6723ee8",
        "evidence": ["docs/evidence/l5-02-initial-verify.json",
                     "docs/evidence/l5-02-run1-failed.json"],
        "reason": "缺陷注入仓库初始 9/11 失败；首轮未修复 D-05",
    },
    "L5-03": {
        "run_id": "c24afc1f7d684c20bc1704e2444d1ee6",
        "evidence": ["docs/evidence/l5-03-interrupt-resume.json"],
        "reason": "首轮运行被取消，未完成最终验收（恢复后通过）",
    },
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent-id", type=int, default=6)
    parser.add_argument("--user-id", type=int, default=2)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--out", default="/tmp/coding-eval-first-round.json")
    args = parser.parse_args()
    headers = {"Authorization": f"Bearer {create_access_token(args.user_id)}"}
    with httpx.Client(base_url=args.base_url, headers=headers, timeout=180) as client:
        datasets = client.get("/api/v2/evaluation/datasets").json().get("items") or []
        dataset = next((item for item in datasets if item["name"] == DATASET_NAME), None)
        if dataset is None:
            print("[error] 数据集不存在，请先运行 seed_coding_eval.py")
            return 1
        detail = client.get(f"/api/v2/evaluation/datasets/{dataset['id']}").json()
        by_key = {
            (item.get("metadata") or {}).get("task_key"): item
            for item in detail.get("items") or []
        }
        items = []
        for task_key, first in FIRST_ROUND.items():
            item = by_key.get(task_key)
            if item is None:
                continue
            items.append({
                "dataset_item_id": item["id"],
                "outcome": "fail",
                "score": 0,
                "run_id": first["run_id"],
                "actual_output": first["reason"],
                "evidence": {
                    "phase": "first_round",
                    "evidence_files": first["evidence"],
                    "run_id": first["run_id"],
                    "reason": first["reason"],
                },
                "stats": {"phase": "first_round", "run_id": first["run_id"],
                          "evidence_files": first["evidence"]},
            })
        response = client.post("/api/v2/evaluation/runs/import-evidence", json={
            "name": "Coding-E2E-v2 首轮基线（真实失败证据）",
            "dataset_id": dataset["id"],
            "agent_id": args.agent_id,
            "task_set_version": TASK_SET_VERSION,
            "note": "首轮失败 Run/独立验收证据导入；用于最终通过率对比",
            "items": items,
        })
        print(f"[eval] first-round {response.status_code} {response.text[:300]}")
        if response.status_code >= 400:
            return 1
        Path(args.out).write_text(json.dumps(response.json(), ensure_ascii=False,
                                             indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
