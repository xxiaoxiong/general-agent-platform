#!/usr/bin/env python3
"""Computer Sandbox 入口：先启动 workspace-agent，再执行 AIO 原始入口。

- 基础镜像的 ENTRYPOINT / CMD 由 build.sh 以 JSON Build Arg 注入；
- 不吞掉 SIGTERM：收到停止信号时先终止 workspace-agent，再退出；
- 若原始入口不存在，则只运行 workspace-agent（便于诊断镜像构建）。
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys

AGENT = "/opt/workspace-agent/workspace_agent.py"


def _json_env(name: str) -> list[str]:
    raw = os.environ.get(name) or "[]"
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


def main() -> int:
    entrypoint = _json_env("GAP_AIO_ENTRYPOINT")
    command = _json_env("GAP_AIO_CMD")

    agent = subprocess.Popen([sys.executable, AGENT], start_new_session=True)

    def _shutdown(signum, _frame):
        try:
            agent.terminate()
        except Exception:  # noqa: BLE001
            pass
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    target = entrypoint + command
    if not target:
        return agent.wait()
    try:
        os.execvp(target[0], target)
    except OSError as exc:
        print(f"原始入口启动失败：{exc}", file=sys.stderr, flush=True)
        agent.terminate()
        return 127


if __name__ == "__main__":
    raise SystemExit(main())
