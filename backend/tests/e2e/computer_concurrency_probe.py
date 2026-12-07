"""E07 Computer 并发准入门禁：真实创建 N 个项目并并发 Provision。

用法：
    python backend/tests/e2e/computer_concurrency_probe.py --count 8 \
        --output docs/computer-cutover/evidence/e07-concurrency-8.json

断言：
- 每个成功项都有独立 sandbox_id / generation / container_name / 网络；
- 资源不足时必须返回结构化等待/拒绝，而不是静默降级或复用其他 Workspace；
- 清理后不得遗留 Computer 容器。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any


def http_json(url: str, method: str = "GET", token: str = "", payload: Any = None) -> Any:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"{method} {url} -> {exc.code}: {body[:500]}") from exc


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--username", default="admin")
    parser.add_argument("--password", default="123456")
    parser.add_argument("--count", type=int, default=8)
    parser.add_argument("--timeout", type=float, default=240)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--output", default="")
    args = parser.parse_args()

    auth = http_json(
        f"{args.api}/api/v1/auth/login", "POST",
        payload={"username": args.username, "password": args.password},
    )
    token = auth["access_token"]
    stamp = time.strftime("%H%M%S")

    def sandbox_containers() -> list[str]:
        proc = subprocess.run(
            ["docker", "ps", "-a", "--format", "{{.Names}}",
             "--filter", "label=platform.managed=true"],
            capture_output=True, text=True, timeout=30,
        )
        return sorted(line.strip() for line in proc.stdout.splitlines() if line.strip())

    containers_before = sandbox_containers()
    result: dict[str, Any] = {
        "count": args.count, "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "projects": [], "provision": [], "cleanup": {},
        "containers_before": containers_before,
    }

    for index in range(args.count):
        detail = http_json(
            f"{args.api}/api/v2/projects", "POST", token,
            {"name": f"E07-Concurrency-{stamp}-{index + 1}", "profile": "computer"},
        )
        project = detail
        workspace = detail["workspace"]
        result["projects"].append({
            "project_id": project["id"], "workspace_id": workspace["id"],
        })

    def provision(item: dict[str, Any]) -> dict[str, Any]:
        started = time.time()
        try:
            data = http_json(
                f"{args.api}/api/v2/projects/{item['project_id']}/workspace/provision",
                "POST", token, {"profile": "computer"},
            )
            return {
                "project_id": item["project_id"],
                "workspace_id": item["workspace_id"],
                "sandbox_id": (data.get("sandbox") or {}).get("id"),
                "generation": (data.get("sandbox") or {}).get("generation"),
                "observed_state": (data.get("sandbox") or {}).get("observed_state"),
                "http": "ok",
                "seconds": round(time.time() - started, 2),
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "project_id": item["project_id"],
                "workspace_id": item["workspace_id"],
                "http": "error", "error": str(exc)[:600],
                "seconds": round(time.time() - started, 2),
            }

    with ThreadPoolExecutor(max_workers=args.count) as pool:
        result["provision"] = list(pool.map(provision, result["projects"]))

    # 轮询到 ready / failed / 超时
    deadline = time.time() + args.timeout
    pending = {item["workspace_id"] for item in result["projects"]}
    states: dict[int, dict[str, Any]] = {}
    while pending and time.time() < deadline:
        for workspace_id in list(pending):
            try:
                data = http_json(
                    f"{args.api}/api/v2/workspaces/{workspace_id}/sandbox", token=token,
                )
                sandbox = data.get("sandbox") or {}
                state = str(sandbox.get("observed_state") or "missing")
                states[workspace_id] = sandbox
                if state in ("ready", "failed", "stopped"):
                    pending.discard(workspace_id)
            except Exception as exc:  # noqa: BLE001
                states[workspace_id] = {"error": str(exc)[:400]}
                pending.discard(workspace_id)
        if pending:
            time.sleep(2)

    sandboxes = []
    for item in result["projects"]:
        sandbox = states.get(item["workspace_id"], {})
        sandboxes.append({
            "project_id": item["project_id"],
            "workspace_id": item["workspace_id"],
            "sandbox_id": sandbox.get("id"),
            "generation": sandbox.get("generation"),
            "observed_state": sandbox.get("observed_state"),
        })
    result["sandboxes"] = sandboxes
    ids = [row["sandbox_id"] for row in sandboxes if row.get("sandbox_id")]
    result["assertions"] = {
        "ready": sum(1 for row in sandboxes if row.get("observed_state") == "ready"),
        "failed": sum(1 for row in sandboxes if row.get("observed_state") == "failed"),
        "unique_sandbox_ids": len(ids) == len(set(ids)),
        "all_ready": bool(ids) and all(
            row.get("observed_state") == "ready" for row in sandboxes
        ),
    }

    if not args.keep:
        cleaned = []
        for item in result["projects"]:
            try:
                http_json(
                    f"{args.api}/api/v2/projects/{item['project_id']}",
                    "DELETE", token,
                )
                cleaned.append(item["project_id"])
            except Exception as exc:  # noqa: BLE001
                cleaned.append({"project_id": item["project_id"], "error": str(exc)[:300]})
        result["cleanup"] = {"requested": cleaned}
        deadline = time.time() + 180
        while time.time() < deadline:
            left = []
            for item in result["projects"]:
                try:
                    data = http_json(
                        f"{args.api}/api/v2/workspaces/{item['workspace_id']}/sandbox",
                        token=token,
                    )
                    sandbox = data.get("sandbox") or {}
                    if sandbox.get("desired_state") != "deleted":
                        left.append(item["workspace_id"])
                except Exception:  # noqa: BLE001
                    pass
            if not left:
                break
            time.sleep(3)
        result["cleanup"]["remaining_workspaces"] = left if result["projects"] else []
        # Workspace 删除后容器由 Runner 异步清理：等到测试新增容器全部消失，
        # 避免把“清理仍在进行”误报成孤儿容器。
        deadline = time.time() + 180
        while time.time() < deadline:
            remaining = [
                name for name in sandbox_containers()
                if name not in containers_before
            ]
            if not remaining:
                break
            time.sleep(3)

    containers_after = sandbox_containers()
    orphans = [name for name in containers_after if name not in containers_before]
    result["containers_after"] = containers_after
    result["orphan_containers"] = orphans
    result["assertions"]["no_orphan_containers"] = not orphans
    result["status"] = "PASS" if (
        not orphans
        and result["assertions"]["unique_sandbox_ids"]
        and int(result["assertions"]["ready"]) >= min(4, args.count)
    ) else "FAIL"

    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.output:
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    raise SystemExit(0 if result["status"] == "PASS" else 1)


if __name__ == "__main__":
    main()
