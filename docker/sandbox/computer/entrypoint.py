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
BROWSER_SERVICE = "/opt/gap/browser_service/run.py"
BROWSER_PROFILE_DIR = os.environ.get(
    "BROWSER_PROFILE_DIR", "/home/gem/.config/browser")


def _clean_stale_browser_locks() -> None:
    """清理上一代容器遗留的 Chromium 单例锁。

    Browser Profile 随 Workspace Volume 跨 Generation 保留；旧容器被删除后，
    SingletonLock 仍记录旧 hostname/PID，Chromium 会误判“另一台电脑正在使用”
    并拒绝启动。同一 Profile 卷同一时刻只允许一个 Computer 容器挂载
    （P7 禁止双写），因此启动前清理是安全的。
    """
    if (os.environ.get("GAP_COMPUTER_BROWSER") or "0") != "1":
        return
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        try:
            os.unlink(os.path.join(BROWSER_PROFILE_DIR, name))
        except FileNotFoundError:
            continue
        except OSError as exc:
            print(f"清理浏览器单例锁失败 {name}: {exc}", file=sys.stderr, flush=True)


def _json_env(name: str) -> list[str]:
    raw = (os.environ.get(name) or "[]").strip()
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        # 构建工具可能丢失 JSON 引号（得到 ``[/opt/gem/run.sh]``）；退回
        # 方括号内的 shell 词法解析，避免误判为“无入口”后仅等待 agent。
        if not (raw.startswith("[") and raw.endswith("]")):
            return []
        import shlex

        try:
            return shlex.split(raw[1:-1].strip())
        except ValueError:
            return []
    return [str(item) for item in value] if isinstance(value, list) else []


def main() -> int:
    entrypoint = _json_env("GAP_AIO_ENTRYPOINT")
    command = _json_env("GAP_AIO_CMD")

    _clean_stale_browser_locks()

    agent = subprocess.Popen([sys.executable, AGENT], start_new_session=True)
    browser_service = None
    if (os.environ.get("COMPUTER_BROWSER_CDP_URL") or "").strip():
        # Computer 模板：浏览器自动化服务在容器内运行，仅通过 CDP 连接 AIO 的
        # Chromium，不另起浏览器；端口只经 Runner Gateway 访问。
        browser_service = subprocess.Popen(
            [sys.executable, BROWSER_SERVICE], start_new_session=True,
        )

    def _shutdown(signum, _frame):
        for process in (browser_service, agent):
            try:
                if process is not None:
                    process.terminate()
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
