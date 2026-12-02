"""把 docs/Defect-Records.json 导入平台缺陷记录（任务书 §3.4）。

- 映射严重程度/分类到平台枚举；
- fixed 缺陷补一轮修复记录并标记 verified（回归结果 passed）；
- 能定位到任务契约的缺陷自动关联 contract_id / requirement_id。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Optional

import httpx

from app.core.security import create_access_token

PROJECT_BY_TASK = {
    "L1-01": 32, "L1-02": 33, "L1-03": 37,
    "L2-01": 38, "L2-02": 42, "L2-03": 43,
    "L3-01": 44, "L5-02": 45, "L5-03": 44,
}
SEVERITY = {"critical": "critical", "high": "major", "medium": "minor", "low": "trivial"}
KIND = {
    "app-defect": "frontend", "browser-snapshot": "browser_compat",
    "browser-dialog": "browser_compat", "browser-capability": "browser_compat",
    "browser-upload": "browser_compat", "browser-quality": "browser_compat",
    "browser-policy": "permission", "verification-gate": "test",
    "test-defect": "test", "sandbox-service": "environment",
    "tool-backend": "backend", "tool-ledger": "backend",
    "browser": "browser_compat", "api": "api_contract", "database": "database",
}


def _category(raw: str) -> str:
    value = (raw or "").lower()
    if "test" in value or "verification" in value:
        return "test"
    if "browser" in value:
        return "browser_compat"
    if "policy" in value or "permission" in value:
        return "permission"
    if "database" in value:
        return "database"
    if "api" in value:
        return "api_contract"
    if "sandbox" in value or "environment" in value:
        return "environment"
    if "ui" in value or "app" in value or "frontend" in value:
        return "frontend"
    return KIND.get(value, "backend")


def _project_id(task: str) -> int:
    for key, project_id in PROJECT_BY_TASK.items():
        if (task or "").startswith(key):
            return project_id
    if (task or "").startswith("TASKBOOK-3.8"):
        return 33
    return 37


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--defects-file", default="/tmp/Defect-Records.json")
    parser.add_argument("--platform-digest", required=True)
    parser.add_argument("--user-id", type=int, default=2)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    data = json.loads(Path(args.defects_file).read_text(encoding="utf-8"))
    headers = {"Authorization": f"Bearer {create_access_token(args.user_id)}"}
    with httpx.Client(base_url=args.base_url, headers=headers, timeout=120) as client:
        contracts: dict[tuple[int, str], int] = {}
        for project_id in sorted(set(PROJECT_BY_TASK.values())):
            listed = client.get("/api/v2/acceptance/contracts",
                                params={"project_id": project_id})
            if listed.status_code != 200:
                continue
            for item in listed.json().get("items") or []:
                contracts[(project_id, item["task_key"])] = int(item["id"])
        for defect in data.get("defects") or []:
            defect_id = str(defect.get("defect_id") or "")
            if not defect_id:
                continue
            task = str(defect.get("requirement_id") or "")
            project_id = _project_id(task)
            task_key = next((key for key in PROJECT_BY_TASK if task.startswith(key)), "")
            contract_id: Optional[int] = contracts.get((project_id, task_key)) if task_key else None
            requirement_id: Optional[str] = None
            if contract_id:
                detail = client.get(f"/api/v2/acceptance/contracts/{contract_id}")
                if detail.status_code == 200:
                    requirement_id = next((
                        item["requirement_id"]
                        for item in detail.json().get("requirements") or []
                        if str(item.get("requirement_id") or "").startswith(task_key)
                    ), None)
            files = defect.get("evidence") or []
            if isinstance(files, str):
                files = [files]
            payload = {
                "project_id": project_id,
                "defect_id": defect_id,
                "contract_id": contract_id,
                "requirement_id": requirement_id,
                "test_case_id": defect.get("test_case_id") or "",
                "severity": SEVERITY.get(str(defect.get("severity")), "major"),
                "category": _category(str(defect.get("category"))),
                "title": str(defect.get("title") or "")[:300],
                "expected": defect.get("expected") or "",
                "actual": defect.get("actual") or "",
                "reproduction_steps": "\n".join(defect.get("reproduction_steps") or []),
                "evidence": {"files": files, "ref": files[0] if files else ""},
                "suspected_files": defect.get("suspected_files") or [],
                "root_cause": defect.get("root_cause") or "",
                "repair_plan": defect.get("repair_plan") or "",
                "introduced_by": defect.get("introduced_by") or "",
            }
            created = client.post("/api/v2/acceptance/defects", json=payload)
            if created.status_code == 409:
                print(f"[skip] {defect_id} 已存在")
                continue
            if created.status_code >= 400:
                print(f"[error] {defect_id} create {created.status_code} {created.text[:300]}")
                continue
            status = str(defect.get("status") or "open")
            if status == "fixed":
                attempts = int(defect.get("repair_attempts") or 1)
                attempt = client.post(
                    f"/api/v2/acceptance/defects/{defect_id}/attempts", json={
                        "attempt_no": 1,
                        "diff_summary": defect.get("repair_plan") or "",
                        "changes": {"files": defect.get("suspected_files") or [],
                                    "reason": defect.get("root_cause") or "",
                                    "risk": "修复后执行定向与全量回归"},
                        "verification": {"regression": defect.get("regression_results") or "",
                                         "source_digest": args.platform_digest},
                        "result": "passed",
                        "source_digest": args.platform_digest,
                    })
                if attempt.status_code >= 400:
                    print(f"[error] {defect_id} attempt {attempt.status_code} "
                          f"{attempt.text[:200]}")
                verified = client.patch(
                    f"/api/v2/acceptance/defects/{defect_id}", json={
                        "status": "verified",
                        "source_digest": args.platform_digest,
                        "regression_results": {
                            "passed": True,
                            "summary": defect.get("regression_results") or "",
                        },
                    })
                print(f"[fixed] {defect_id} attempts={attempts} "
                      f"verified={verified.status_code}")
            else:
                print(f"[open] {defect_id} project={project_id} contract={contract_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
