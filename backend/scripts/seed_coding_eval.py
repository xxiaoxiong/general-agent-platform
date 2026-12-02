"""把 Coding E2E 分级任务集与真实验收证据接入 Evaluation（任务书 §3.7）。

- 数据集按 L1/L2/L3/L5 任务生成（complexity/task_type/capability/metadata）；
- 每个任务的 outcome 来自平台验收契约 gate（passed/failed/blocked），
  不执行模型、不伪造分数；
- 通过 /evaluation/runs/import-evidence 写入 EvalRun/EvalRunItem，
  保留 run_id、source_digest、证据文件与门禁明细。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import httpx

from app.core.security import create_access_token

DATASET_NAME = "Coding-Agent-E2E-v2（L1-L5）"
TASK_SET_VERSION = "coding-e2e-v2/2026-12-02"


def _items_from_contracts(contracts: list[dict]) -> list[dict]:
    items = []
    for contract in contracts:
        gate = contract.get("gate") or {}
        status = gate.get("status")
        outcome = "pass" if status == "passed" else (
            "fail" if status == "failed" else "inconclusive"
        )
        items.append({
            "input": f"{contract['task_key']}：{contract.get('name') or contract['task_key']}",
            "expected": json.dumps({
                "gate": status,
                "counts": gate.get("counts"),
                "failures": gate.get("failures"),
            }, ensure_ascii=False),
            "criteria": "以平台验收契约与独立浏览器/API 证据为准；blocked/skipped 不计通过",
            "scoring_method": "none",
            "complexity": (contract.get("metadata") or {}).get("level") or "L2",
            "task_type": "project_build",
            "capability": "delivery",
            "item_metadata": {
                "task_key": contract["task_key"],
                "project_id": contract["project_id"],
                "contract_id": contract["id"],
                "gate_status": status,
                "run_status": (contract.get("metadata") or {}).get("run_status"),
                "source_digest": contract.get("source_digest"),
                "run_id": contract.get("run_id"),
                "evidence_files": (contract.get("metadata") or {}).get("evidence_files"),
            },
            "outcome": outcome,
            "score": 10.0 if outcome == "pass" else (0.0 if outcome == "fail" else None),
            "run_id": contract.get("run_id"),
            "stats": {
                "source_digest": contract.get("source_digest"),
                "run_status": (contract.get("metadata") or {}).get("run_status"),
                "evidence_files": (contract.get("metadata") or {}).get("evidence_files"),
                "gate": gate,
                "contract_id": contract["id"],
            },
        })
    return items


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent-id", type=int, default=6)
    parser.add_argument("--user-id", type=int, default=2)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--project-ids", default="32,33,37,38,42,43,44,45")
    parser.add_argument("--out", default="/tmp/coding-eval-import.json")
    args = parser.parse_args()
    project_ids = [int(item) for item in args.project_ids.split(",") if item.strip()]
    headers = {"Authorization": f"Bearer {create_access_token(args.user_id)}"}
    with httpx.Client(base_url=args.base_url, headers=headers, timeout=180) as client:
        contracts: list[dict] = []
        for project_id in project_ids:
            listed = client.get("/api/v2/acceptance/contracts",
                                params={"project_id": project_id})
            if listed.status_code != 200:
                print(f"[contract] project={project_id} {listed.status_code} "
                      f"{listed.text[:200]}")
                continue
            for row in listed.json().get("items") or []:
                detail = client.get(f"/api/v2/acceptance/contracts/{row['id']}")
                if detail.status_code != 200:
                    continue
                data = detail.json()
                gate = client.get(
                    f"/api/v2/acceptance/contracts/{row['id']}/gate")
                data["gate"] = gate.json() if gate.status_code == 200 else {}
                contracts.append(data)
        print(f"[contract] loaded={len(contracts)}")
        if not contracts:
            return 1

        datasets = client.get("/api/v2/evaluation/datasets").json().get("items") or []
        dataset = next((item for item in datasets if item["name"] == DATASET_NAME), None)
        task_items = _items_from_contracts(contracts)
        if dataset is None:
            response = client.post("/api/v2/evaluation/datasets", json={
                "name": DATASET_NAME,
                "description": "Coding Agent L1-L5 分级任务集；结果来自真实平台 Run 与独立验收证据",
                "category": "coding",
                "scoring_method": "none",
                "items": task_items,
            })
            if response.status_code >= 400:
                print(f"[dataset] create failed {response.status_code} {response.text[:400]}")
                return 1
            dataset_id = int(response.json()["id"])
        else:
            dataset_id = int(dataset["id"])
        detail = client.get(f"/api/v2/evaluation/datasets/{dataset_id}").json()
        by_key = {
            (item.get("metadata") or {}).get("task_key"): item
            for item in detail.get("items") or []
        }
        import_items = []
        for task in task_items:
            item = by_key.get(task["item_metadata"]["task_key"])
            if item is None:
                continue
            import_items.append({
                "dataset_item_id": item["id"],
                "outcome": task["outcome"],
                "score": task["score"],
                "run_id": task["run_id"],
                "actual_output": json.dumps(task["item_metadata"], ensure_ascii=False),
                "evidence": {
                    "contract_id": task["item_metadata"]["contract_id"],
                    "gate_status": task["item_metadata"]["gate_status"],
                    "run_status": task["item_metadata"]["run_status"],
                    "source_digest": task["item_metadata"]["source_digest"],
                    "evidence_files": task["item_metadata"]["evidence_files"],
                    "run_id": task["run_id"],
                },
                "stats": task["stats"],
            })
        response = client.post("/api/v2/evaluation/runs/import-evidence", json={
            "name": "Coding-E2E-v2 分级任务集（真实运行证据）",
            "dataset_id": dataset_id,
            "agent_id": args.agent_id,
            "task_set_version": TASK_SET_VERSION,
            "note": "由 e2e_acceptance_seed 冻结的验收契约 gate 导入；不执行模型",
            "items": import_items,
        })
        print(f"[eval] import {response.status_code} {response.text[:400]}")
        if response.status_code >= 400:
            return 1
        Path(args.out).write_text(json.dumps(response.json(), ensure_ascii=False,
                                             indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
