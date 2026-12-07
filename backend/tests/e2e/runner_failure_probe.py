"""E10 / §5 AIO Runner 停止与恢复实测（真实 Docker + 真实 Computer）。

流程（宿主执行，backend 容器内做真实服务调用）：
1. 选择一个活动 BrowserSession（不存在时用 create_local_browser_session 创建）；
2. 基线检查：`ensure_remote_alive` + `browser_client.get_session` 成功；
3. `docker stop` sandbox-runner，再检查：必须抛出结构化
   `BrowserSessionInterrupted`（“浏览器服务暂不可用”），不回落旧全局浏览器；
4. `docker start`，轮询到同一 session 恢复并返回 URL/标题；
5. 输出机器可读 JSON，断言失败以非零码退出。

用法：
    python backend/tests/e2e/runner_failure_probe.py --conversation 506 \
        --output docs/computer-cutover/evidence/e10-runner-failure.json
"""
from __future__ import annotations

import argparse
import json
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

E2E = Path(__file__).resolve().parent

HELPER = r'''
import asyncio, json, os

from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.browser import BrowserSession
from app.services.browser import browser_client, session_service


async def main():
    session_id = os.environ["GAP_PROBE_SESSION_ID"]
    async with AsyncSessionLocal() as db:
        row = (await db.execute(
            select(BrowserSession).where(BrowserSession.id == session_id)
        )).scalar_one_or_none()
        if row is None:
            print("PROBE_JSON " + json.dumps({"found": False}))
            return
        out = {
            "found": True, "session_id": row.id, "status": row.status,
            "sandbox_id": row.sandbox_id,
            "sandbox_generation": row.sandbox_generation,
            "mode": row.mode,
        }
        try:
            await session_service.ensure_remote_alive(db, row)
            info = await browser_client.get_session(row.id)
            out.update({
                "alive": True, "url": info.get("url") or "",
                "title": info.get("title") or "",
                "tabs": len(info.get("tabs") or []),
            })
        except Exception as exc:  # noqa: BLE001
            out.update({
                "alive": False, "error_class": type(exc).__name__,
                "error": str(exc)[:500],
                "code": getattr(exc, "code", ""),
                "status_code": getattr(exc, "status_code", None),
            })
        print("PROBE_JSON " + json.dumps(out, ensure_ascii=False))


asyncio.run(main())
'''


def http_json(url: str, method: str = "GET", token: str = "", payload: Any = None) -> Any:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"{method} {url} -> {exc.code}: {body[:400]}") from exc


def docker(*args: str, timeout: float = 180) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True,
                          timeout=timeout)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--username", default="admin")
    parser.add_argument("--password", default="123456")
    parser.add_argument("--conversation", type=int, required=True)
    parser.add_argument("--session", default="", help="指定 BrowserSession（默认活动会话）")
    parser.add_argument("--workspace", type=int, default=70)
    parser.add_argument("--project", type=int, default=72)
    parser.add_argument("--service-port", type=int, default=18081)
    parser.add_argument("--backend-container", default="ai_plat_backend")
    parser.add_argument("--runner-container", default="ai_plat_sandbox_runner")
    parser.add_argument("--recover-timeout", type=float, default=120)
    parser.add_argument("--output", default="")
    args = parser.parse_args()

    auth = http_json(
        f"{args.api}/api/v1/auth/login", "POST",
        payload={"username": args.username, "password": args.password},
    )
    token = auth["access_token"]
    live = ("created", "starting", "ready", "agent_running",
            "user_takeover", "waiting_approval")
    sessions = http_json(
        f"{args.api}/api/v2/browser/sessions?conversation_id={args.conversation}",
        token=token,
    ).get("sessions") or []
    active = [row for row in sessions if row.get("status") in live]
    if args.session:
        active = [row for row in active if row.get("id") == args.session] or active
    if not active:
        helper = E2E / "create_local_browser_session.py"
        target = f"{args.backend_container}:/tmp/gap_create_session.py"
        copied = docker("cp", str(helper), target)
        if copied.returncode != 0:
            raise SystemExit(f"创建会话脚本复制失败：{copied.stderr[-300:]}")
        origin = f"http://127.0.0.1:{args.service_port}"
        created = docker(
            "exec", "-w", "/app", "-e", "PYTHONPATH=/app", args.backend_container,
            "python", "/tmp/gap_create_session.py",
            "--conversation", str(args.conversation),
            "--workspace", str(args.workspace),
            "--project", str(args.project),
            "--url", f"{origin}/dynamic.html", "--origin", origin,
            "--ttl-seconds", "86400",
        )
        if created.returncode != 0:
            raise SystemExit(f"创建会话失败：{created.stderr.strip()[-400:]}")
        session_id = created.stdout.strip().splitlines()[-1].strip()
    else:
        session_id = str(active[0]["id"])

    def check() -> dict[str, Any]:
        proc = docker(
            "exec", "-w", "/app", "-e", "PYTHONPATH=/app",
            "-e", f"GAP_PROBE_SESSION_ID={session_id}",
            args.backend_container, "python", "-c",
            HELPER.replace("\r\n", "\n"),
        )
        for line in reversed(proc.stdout.splitlines()):
            if line.startswith("PROBE_JSON "):
                return json.loads(line[len("PROBE_JSON "):])
        return {
            "alive": False, "error_class": "ProbeExecutionError",
            "error": (proc.stderr or proc.stdout)[-500:], "exit_code": proc.returncode,
        }

    result: dict[str, Any] = {
        "session_id": session_id,
        "runner_container": args.runner_container,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    result["baseline"] = check()
    stopped = docker("stop", args.runner_container, timeout=180)
    result["stdout"] = {
        "stop_rc": stopped.returncode,
        "stop_error": stopped.stderr.strip()[-200:],
    }
    time.sleep(2)
    result["runner_stopped"] = check()
    started_at = time.time()
    started = docker("start", args.runner_container, timeout=180)
    result["stdout"]["start_rc"] = started.returncode
    result["stdout"]["start_error"] = started.stderr.strip()[-200:]
    recovered = None
    deadline = time.time() + args.recover_timeout
    while time.time() < deadline:
        state = check()
        if state.get("alive"):
            recovered = state
            break
        time.sleep(2)
    result["recovered"] = recovered
    result["recovery_seconds"] = round(time.time() - started_at, 1) if recovered else None

    stopped_ok = (
        result["runner_stopped"].get("alive") is False
        and result["runner_stopped"].get("error_class") == "BrowserSessionInterrupted"
        and "浏览器服务暂不可用" in str(result["runner_stopped"].get("error") or "")
    )
    recovered_ok = (
        bool(recovered)
        and recovered.get("session_id") == session_id
        and recovered.get("url") == (result["baseline"].get("url") or recovered.get("url"))
    )
    result["assertions"] = {
        "baseline_alive": result["baseline"].get("alive") is True,
        "runner_stopped_structured_error": stopped_ok,
        "same_session_recovered": recovered_ok,
        "legacy_fallback_absent": "browser-service" not in json.dumps(
            result, ensure_ascii=False).lower(),
    }
    result["status"] = "PASS" if all(result["assertions"].values()) else "FAIL"
    result["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.output:
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    raise SystemExit(0 if result["status"] == "PASS" else 1)


if __name__ == "__main__":
    main()
