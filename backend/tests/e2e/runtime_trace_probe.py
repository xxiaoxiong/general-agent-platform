"""P7 运行 trace：统计 backend / sandbox-runner 日志中的旧全局浏览器引用与
Computer Gateway 请求，输出机器可读证据。

判定：
- `BROWSER_SERVICE_URL` / `ai_plat_browser_service` / `browser_api` /
  `browser_preview` 出现次数必须为 0（旧全局服务/网络）；
- `/gateway/sandboxes/` 请求必须 > 0（真实 Computer 数据面）；
- 可选包含浏览器相关的 gateway 行计数。

用法：
    python backend/tests/e2e/runtime_trace_probe.py \
        --output docs/computer-cutover/evidence/p7-runtime-trace-final.json
"""
from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path
from typing import Any

LEGACY_TOKENS = (
    "BROWSER_SERVICE_URL", "ai_plat_browser_service", "browser_api", "browser_preview",
)


def docker(*args: str, timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True,
                          timeout=timeout)


def container_start(container: str) -> str:
    proc = docker("inspect", container, "--format", "{{.State.StartedAt}}")
    return proc.stdout.strip() if proc.returncode == 0 else ""


def container_logs(container: str, since: str) -> str:
    args = ["logs", container]
    if since:
        args[1:1] = ["--since", since]
    proc = docker(*args, timeout=180)
    return (proc.stdout or "") + (proc.stderr or "")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", default="ai_plat_backend")
    parser.add_argument("--runner", default="ai_plat_sandbox_runner")
    parser.add_argument("--since", default="", help="docker logs --since（默认容器启动时间）")
    parser.add_argument("--output", default="")
    args = parser.parse_args()

    since = args.since or container_start(args.backend)
    backend_logs = container_logs(args.backend, since)
    runner_logs = container_logs(args.runner, since)
    combined = backend_logs + "\n" + runner_logs

    legacy = {token: combined.count(token) for token in LEGACY_TOKENS}
    gateway_lines = [
        line for line in combined.splitlines()
        if "/gateway/sandboxes/" in line
    ]
    browser_gateway_lines = [
        line for line in gateway_lines if "browser" in line.lower()
    ]
    terminal_gateway_lines = [
        line for line in gateway_lines if "terminal" in line.lower()
    ]
    result: dict[str, Any] = {
        "backend": args.backend,
        "runner": args.runner,
        "since": since,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "log_bytes": {"backend": len(backend_logs), "runner": len(runner_logs)},
        "legacy_reference_count": sum(legacy.values()),
        "legacy_references": legacy,
        "runner_gateway_requests": len(gateway_lines),
        "runner_gateway_browser_requests": len(browser_gateway_lines),
        "runner_gateway_terminal_requests": len(terminal_gateway_lines),
        "status": "PASS" if sum(legacy.values()) == 0 and gateway_lines else "FAIL",
    }
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.output:
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    raise SystemExit(0 if result["status"] == "PASS" else 1)


if __name__ == "__main__":
    main()
