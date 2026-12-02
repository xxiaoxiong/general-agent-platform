"""创建项目预览 Grant 并输出浏览器服务可用的内部 URL（性能探针用）。"""
from __future__ import annotations

import argparse
import json

import httpx

from app.core.config import settings
from app.core.security import create_access_token


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-id", type=int, required=True)
    parser.add_argument("--service", required=True)
    parser.add_argument("--ttl", type=int, default=3600)
    parser.add_argument("--user-id", type=int, default=2)
    args = parser.parse_args()
    headers = {"Authorization": f"Bearer {create_access_token(args.user_id)}"}
    with httpx.Client(base_url="http://127.0.0.1:8000", headers=headers, timeout=120) as client:
        state = client.get(f"/api/v2/projects/{args.project_id}/workspace").json()
        workspace_id = int((state.get("workspace") or {})["id"])
        services = client.get(
            f"/api/v2/workspaces/{workspace_id}/services").json().get("items") or []
        service = next((item for item in services if item.get("name") == args.service), None)
        if service is None:
            print(json.dumps({"error": f"缺少服务 {args.service}"}, ensure_ascii=False))
            return 2
        grant = client.post(
            f"/api/v2/workspaces/{workspace_id}/services/{service['id']}/preview-grants",
            json={"ttl_seconds": args.ttl},
        ).json()
        token = str(grant.get("token") or "")
        port = int(settings.PREVIEW_PROXY_PORT)
        print(json.dumps({
            "grant": grant,
            "internal_url": f"http://{token}.preview.internal:{port}/",
            "public_url": grant.get("url"),
        }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
