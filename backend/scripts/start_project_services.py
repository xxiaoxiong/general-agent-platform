"""启动指定项目的工作区沙箱与全部服务（验收前置）。"""
from __future__ import annotations

import argparse
import time

import httpx

from app.core.security import create_access_token


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-id", type=int, action="append", required=True)
    parser.add_argument("--user-id", type=int, default=2)
    args = parser.parse_args()
    headers = {"Authorization": f"Bearer {create_access_token(args.user_id)}"}
    with httpx.Client(base_url="http://127.0.0.1:8000", headers=headers, timeout=180) as client:
        for project_id in args.project_id:
            response = client.post(f"/api/v2/projects/{project_id}/workspace/provision", json={})
            print("provision", project_id, response.status_code, response.text[:200])
            workspace = (client.get(
                f"/api/v2/projects/{project_id}/workspace").json().get("workspace") or {})
            if (workspace.get("sandbox") or {}).get("observed_state") != "ready":
                for _ in range(60):
                    time.sleep(2)
                    workspace = (client.get(
                        f"/api/v2/projects/{project_id}/workspace").json().get("workspace") or {})
                    if (workspace.get("sandbox") or {}).get("observed_state") == "ready":
                        break
            print("sandbox", project_id,
                  (workspace.get("sandbox") or {}).get("observed_state"))
            workspace_id = int(workspace["id"])
            services = (client.get(
                f"/api/v2/workspaces/{workspace_id}/services").json().get("items") or [])
            for service in services:
                print("service", project_id, service["name"], service["observed_state"])
                if service["observed_state"] == "healthy":
                    continue
                client.post(
                    f"/api/v2/workspaces/{workspace_id}/services/{service['id']}/restart")
                for _ in range(30):
                    time.sleep(2)
                    current = client.get(
                        f"/api/v2/workspaces/{workspace_id}/services/{service['id']}").json()
                    if current.get("observed_state") == "healthy":
                        print("healthy", project_id, service["name"])
                        break
                else:
                    print("unhealthy", project_id, service["name"], current)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
