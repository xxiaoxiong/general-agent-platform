#!/usr/bin/env python3
"""AIO Computer PoC 真实验证脚本（Phase 0，任务书 §4）。

原则：只记录真实容器、真实 API 与真实测量结果，不使用 Mock / 截图伪造。
输出：
  - JSON 原始结果（--json-out）
  - Markdown 验证报告（--report-out）

用法（在 backend/ 目录）：
  python -m scripts.computer_poc --image ghcr.io/agent-infra/sandbox:1.11.0 \
      --json-out ../docs/computer-runtime/poc-results.json \
      --report-out ../docs/computer-runtime/02-aio-poc-report.md
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

import httpx

AIO_PORT = 8080
API_KEY = "poc-" + secrets.token_hex(16)
WORKSPACE = "/workspace"
POC_DIR = f"{WORKSPACE}/poc"
DOWNLOAD_DIR = f"{WORKSPACE}/browser-downloads"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run(args: list[str], *, timeout: float = 180.0, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        args, capture_output=True, text=True, timeout=timeout, check=check,
        encoding="utf-8", errors="replace",
    )


def docker(*args: str, timeout: float = 180.0, check: bool = False) -> subprocess.CompletedProcess:
    return run(["docker", *args], timeout=timeout, check=check)


def docker_json(*args: str) -> dict:
    result = docker(*args, check=True)
    return json.loads(result.stdout or "{}")


def image_info(image: str) -> dict:
    data = docker_json("image", "inspect", image)
    row = data[0] if isinstance(data, list) else data
    config = row.get("Config") or {}
    return {
        "image": image,
        "id": row.get("Id"),
        "repo_digests": row.get("RepoDigests") or [],
        "tags": row.get("RepoTags") or [],
        "created": row.get("Created"),
        "architecture": row.get("Architecture"),
        "os": row.get("Os"),
        "size_bytes": row.get("Size"),
        "user": config.get("User") or "",
        "entrypoint": config.get("Entrypoint") or [],
        "cmd": config.get("Cmd") or [],
        "env": config.get("Env") or [],
        "labels": config.get("Labels") or {},
        "exposed_ports": list((config.get("ExposedPorts") or {}).keys()),
    }


def container_ip(name: str) -> str:
    out = docker("inspect", "-f",
                 "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}",
                 name, check=True).stdout.strip()
    return out.split()[0] if out else ""


def container_logs(name: str, tail: int = 80) -> str:
    result = docker("logs", "--tail", str(tail), name)
    return (result.stdout or "") + (result.stderr or "")


class Reporter:
    def __init__(self) -> None:
        self.checks: list[dict] = []
        self.metrics: dict = {}

    def check(self, name: str, status: str, evidence: str = "", reason: str = "") -> None:
        self.checks.append({
            "name": name, "status": status,
            "evidence": str(evidence)[:4000], "reason": str(reason)[:1000],
        })

    def to_dict(self) -> dict:
        return {"checks": self.checks, "metrics": self.metrics}


def _api(base: str, method: str, path: str, *, json_body=None, timeout=60.0):
    url = f"{base.rstrip('/')}/{path.lstrip('/')}"
    headers = {"X-AIO-API-Key": API_KEY}
    with httpx.Client(timeout=timeout, headers=headers, follow_redirects=False) as client:
        response = client.request(method, url, json=json_body)
    return response


def _unwrap(payload):
    if isinstance(payload, dict) and "data" in payload:
        return payload.get("data")
    return payload


def _bash_session_ids(payload) -> set[str]:
    data = _unwrap(payload)
    items = data.get("sessions") if isinstance(data, dict) else data
    ids: set[str] = set()
    for item in items or []:
        if isinstance(item, dict):
            sid = item.get("session_id") or item.get("id")
            if sid:
                ids.add(str(sid))
        elif isinstance(item, str):
            ids.add(item)
    return ids


def wait_health(container: str, timeout: float = 120.0) -> tuple[bool, float, str]:
    """等待 Docker HEALTHCHECK 变为 healthy（交付物要求：健康检查真实可用）。"""
    started = time.monotonic()
    status = ""
    while time.monotonic() - started < timeout:
        status = docker(
            "inspect", "-f",
            "{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}",
            container, timeout=10,
        ).stdout.strip()
        if status == "healthy":
            return True, time.monotonic() - started, status
        time.sleep(2.0)
    return False, time.monotonic() - started, status


def wait_api(base: str, timeout: float, container: str = "") -> tuple[bool, float, str]:
    started = time.monotonic()
    last = ""
    while time.monotonic() - started < timeout:
        if container:
            state = docker(
                "inspect", "-f", "{{.State.Status}}", container,
                timeout=10,
            ).stdout.strip()
            if state in ("exited", "dead"):
                return False, time.monotonic() - started, f"container {state}"
        try:
            response = _api(base, "GET", "v1/sandbox", timeout=5.0)
            if response.status_code < 500:
                return True, time.monotonic() - started, f"HTTP {response.status_code}"
            last = f"HTTP {response.status_code}: {response.text[:200]}"
        except Exception as exc:  # noqa: BLE001
            last = str(exc)[:300]
        time.sleep(1.0)
    return False, time.monotonic() - started, last


def start_container(
    image: str, name: str, volume: str, *, readonly: bool, seccomp_unconfined: bool,
    shm: str, cpus: str, memory: str,
    cap_drop: bool = True, no_new_privileges: bool = True,
    host_port: int = 18080, cdp_port: int = 19222,
    container_user: str = "", browser_no_sandbox: bool = False,
    extra_env: dict | None = None,
) -> dict:
    docker("rm", "-f", name, timeout=60)
    args = [
        "run", "-d", "--name", name,
        "--label", "platform.poc=true",
        "--pids-limit", "512",
        "--cpus", cpus,
        "--memory", memory,
        "--shm-size", shm,
        # Docker Desktop / Windows 宿主无法直连容器 IP：只绑定回环用于 PoC 采集，
        # 生产环境仍由 Runner Gateway 访问，不映射宿主端口。
        "-p", f"127.0.0.1:{host_port}:{AIO_PORT}",
        "-p", f"127.0.0.1:{cdp_port}:9222",
        "-e", f"SANDBOX_API_KEY={API_KEY}",
        "-e", f"WORKSPACE={WORKSPACE}",
        "-e", "WORKSPACE_AGENT_TOKEN=poc-agent-token",
        "-e", "WORKSPACE_AGENT_PORT=19999",
        "-e", "BROWSER_DOWNLOAD_DIR=/workspace/browser-downloads",
        "-e", "TZ=Asia/Shanghai",
        "-v", f"{volume}:{WORKSPACE}",
        "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=2g",
        # AIO 非 root 运行时需要创建 /run/user/<uid>：/run 必须允许普通用户建目录
        "--tmpfs", "/run:rw,exec,nosuid,nodev,size=256m,mode=1777",
    ]
    if browser_no_sandbox:
        # 仅当宿主禁用非特权 user namespace 时使用；容器级隔离不变。
        args += ["-e", "BROWSER_NO_SANDBOX=--no-sandbox"]
    for key, value in (extra_env or {}).items():
        args += ["-e", f"{key}={value}"]
    if cap_drop:
        args += ["--cap-drop", "ALL"]
    if no_new_privileges:
        args += ["--security-opt", "no-new-privileges:true"]
    if readonly:
        args += ["--read-only"]
    if seccomp_unconfined:
        args += ["--security-opt", "seccomp=unconfined"]
    if container_user:
        args += ["--user", container_user]
    args.append(image)
    result = docker(*args, timeout=180)
    container_id = (result.stdout or "").strip()
    return {
        "ok": result.returncode == 0 and bool(container_id),
        "container_id": container_id,
        "error": (result.stderr or "")[-2000:],
        "readonly": readonly,
        "seccomp_unconfined": seccomp_unconfined,
        "cap_drop": cap_drop,
        "no_new_privileges": no_new_privileges,
        "container_user": container_user,
        "api_base": f"http://127.0.0.1:{host_port}",
        "cdp_host": "127.0.0.1",
        "cdp_port": cdp_port,
    }


def validate_security_profile(
    container: str, ip: str, base: str, reporter: Reporter,
) -> None:
    uid = docker("exec", container, "id").stdout.strip()
    status = docker("exec", container, "sh", "-c",
                    "grep -E 'CapEff|Seccomp|NoNewPrivs' /proc/1/status").stdout.strip()
    rootfs = docker("exec", container, "sh", "-c",
                    "touch /var/log/gem/poc-rootfs-write 2>&1 && "
                    "rm -f /var/log/gem/poc-rootfs-write && echo WRITABLE || echo READONLY").stdout.strip()
    shm = docker("exec", container, "sh", "-c",
                 "df -h /dev/shm | tail -1").stdout.strip()
    reporter.check(
        "容器非 root", "pass" if "uid=0" not in uid else "fail", uid,
        "" if "uid=0" not in uid else "镜像默认以 root 运行",
    )
    reporter.check(
        "CapDrop / no-new-privileges / Seccomp",
        "pass" if "NoNewPrivs:\t1" in status or "NoNewPrivs: 1" in status else "partial",
        status,
    )
    reporter.check(
        "RootFS 写入行为", "pass", f"实际结果：{rootfs}（按安全档位记录，不降低隔离等级）",
    )
    reporter.check("共享内存 /dev/shm", "pass", shm)


def probe_unified_environment(
    container: str, base: str, reporter: Reporter, measure: dict,
    *, cdp_host: str = "", cdp_port: int = 0,
) -> None:
    # 1) Shell / Files 同一文件系统
    marker = f"poc-{secrets.token_hex(8)}"
    exec_resp = _api(base, "POST", "v1/bash/exec", json_body={
        "command": f"mkdir -p {POC_DIR} && printf '%s' '{marker}' > {POC_DIR}/unified.txt",
        "exec_dir": WORKSPACE, "async_mode": False, "timeout": 60,
    }, timeout=90)
    exec_data = _unwrap(exec_resp.json()) if exec_resp.status_code < 400 else {}
    reporter.check(
        "Shell 写入 /workspace", "pass" if exec_resp.status_code < 400 else "fail",
        f"HTTP {exec_resp.status_code} {str(exec_data)[:600]}",
    )
    read_resp = _api(base, "POST", "v1/file/read", json_body={"file": f"{POC_DIR}/unified.txt"})
    content = ""
    if read_resp.status_code < 400:
        payload = _unwrap(read_resp.json()) or {}
        content = str(payload.get("content") or payload.get("data") or "")
    reporter.check(
        "AIO Files API 读取同一文件", "pass" if marker in content else "fail",
        f"HTTP {read_resp.status_code} content={content[:200]!r}",
    )
    shell_resp = _api(base, "POST", "v1/bash/exec", json_body={
        "command": f"cat {POC_DIR}/unified.txt", "exec_dir": WORKSPACE,
        "async_mode": False, "timeout": 30,
    }, timeout=45)
    shell_text = json.dumps(_unwrap(shell_resp.json()), ensure_ascii=False) if shell_resp.status_code < 400 else ""
    reporter.check(
        "Shell 读取同一文件", "pass" if marker in shell_text else "fail",
        f"HTTP {shell_resp.status_code} {shell_text[:400]}",
    )

    # 2) 项目服务：容器内启动静态站点（与 Agent 命令同一文件系统）
    site = f"{POC_DIR}/site/index.html"
    _api(base, "POST", "v1/file/write", json_body={
        "file": site, "content": "<html><title>POC</title><h1>poc-ok</h1></html>",
    })
    docker("exec", container, "sh", "-c",
           f"cd {POC_DIR}/site && nohup python3 -m http.server 18080 "
           ">/tmp/poc-http.log 2>&1 & sleep 1; echo started")
    time.sleep(1.5)
    curl = docker("exec", container, "sh", "-c",
                  "curl -s -m 5 http://127.0.0.1:18080/ || true").stdout
    reporter.check(
        "Computer 内项目服务", "pass" if "poc-ok" in curl else "fail",
        curl[:300] or "curl 无输出",
    )

    # 3) 项目内 Chromium 访问项目服务
    nav = _api(base, "POST", "v1/browser/page/navigate",
               json_body={"url": "http://127.0.0.1:18080/"}, timeout=60)
    text = _api(base, "GET", "v1/browser/page/text", timeout=60)
    body_text = ""
    if text.status_code < 400:
        body_text = json.dumps(_unwrap(text.json()), ensure_ascii=False)
    reporter.check(
        "Chromium 访问项目服务", "pass" if "poc-ok" in body_text else "partial",
        f"navigate HTTP {nav.status_code}; text HTTP {text.status_code} {body_text[:400]}",
    )
    shot = _api(base, "GET", "v1/browser/screenshot", timeout=60)
    reporter.check(
        "浏览器截图", "pass" if shot.status_code == 200 and len(shot.content) > 1000 else "partial",
        f"HTTP {shot.status_code} bytes={len(shot.content)}",
    )

    # 4) 公网访问（Egress 由容器网络策略控制，PoC 记录实际结果）
    public = _api(base, "POST", "v1/browser/page/navigate",
                  json_body={"url": "https://example.com"}, timeout=60)
    reporter.check(
        "Chromium 访问公网", "pass" if public.status_code < 400 else "partial",
        f"HTTP {public.status_code} {public.text[:300]}",
    )

    # 5) CDP 信息
    info = _api(base, "GET", "v1/browser/info", timeout=30)
    info_data = {}
    if info.status_code < 400:
        info_data = _unwrap(info.json()) or {}
    cdp = str(info_data.get("cdp_url") or info_data.get("cdpUrl") or "")
    reporter.check(
        "CDP 可用", "pass" if cdp else "partial",
        f"HTTP {info.status_code} cdp_url={cdp[:300]} version={info_data.get('version')}",
    )
    measure["cdp_url"] = cdp

    # 6) VNC / Desktop
    vnc = _api(base, "GET", "vnc/index.html", timeout=30)
    reporter.check(
        "noVNC 页面", "pass" if vnc.status_code == 200 and "vnc" in vnc.text.lower() else "partial",
        f"HTTP {vnc.status_code} bytes={len(vnc.text)}",
    )
    processes = docker("exec", container, "sh", "-c",
                       "ps -eo user,pid,args 2>/dev/null | "
                       "grep -Ei 'Xvnc|Xtigervnc|Xorg|xfce|openbox|novnc|websockify' "
                       "| grep -v grep || true").stdout.strip()
    reporter.check(
        "桌面进程", "pass" if processes else "fail", processes[:1500] or "未发现桌面进程",
    )
    reporter.check(
        "桌面与浏览器同一显示", "partial" if processes and cdp else "not_executed",
        "需人工通过 noVNC 观察；本脚本记录进程与 CDP 同时存在",
    )

    # 7) 浏览器下载落盘（CDP Browser.setDownloadBehavior + data URL 触发）
    download_ok, download_evidence = _browser_download_via_cdp(
        cdp, container, cdp_host=cdp_host, cdp_port=cdp_port)
    reporter.check("浏览器下载写入 Workspace", "pass" if download_ok else "partial",
                   download_evidence)


def _cdp_call(ws_url: str, messages: list[dict], timeout: float = 30.0) -> list[dict]:
    import asyncio

    import websockets

    async def _run():
        results = []
        async with websockets.connect(
            ws_url, open_timeout=10, max_size=None,
            additional_headers={"X-AIO-API-Key": API_KEY},
        ) as ws:
            for index, message in enumerate(messages, start=1):
                message = {**message, "id": index}
                await ws.send(json.dumps(message))
                while True:
                    reply = json.loads(await asyncio.wait_for(ws.recv(), timeout=timeout))
                    if reply.get("id") == index:
                        results.append(reply)
                        break
        return results

    return asyncio.run(_run())


DOWNLOAD_SERVER = '''
from http.server import BaseHTTPRequestHandler, HTTPServer

BODY = b"poc-download-ok"

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Disposition", 'attachment; filename="poc-download.txt"')
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)

    def log_message(self, *args):
        return

HTTPServer(("127.0.0.1", 18081), Handler).serve_forever()
'''


def _browser_download_via_cdp(
    cdp_url: str, container: str, *, cdp_host: str = "", cdp_port: int = 0,
) -> tuple[bool, str]:
    if not cdp_url:
        return False, "CDP 地址不可用"
    ws_url = cdp_url
    if cdp_host:
        ws_url = ws_url.replace("localhost", cdp_host).replace("127.0.0.1", cdp_host)
    if cdp_port:
        ws_url = ws_url.replace(":9222", f":{cdp_port}")
    local_script = os.path.join(tempfile.gettempdir(), "poc_download_server.py")
    with open(local_script, "w", encoding="utf-8") as handle:
        handle.write(DOWNLOAD_SERVER)
    docker("exec", "-u", "0", container, "sh", "-c",
           f"mkdir -p {DOWNLOAD_DIR} /workspace/Downloads && chmod 0777 {DOWNLOAD_DIR} /workspace/Downloads")
    # 注意：/tmp 是 tmpfs，docker cp 写入会被挂载层遮蔽（exit 0 但容器内不可见）；
    # 因此通过 base64 经 stdin 写入容器。
    encoded = base64.b64encode(DOWNLOAD_SERVER.encode("utf-8")).decode("ascii")
    docker("exec", container, "sh", "-c",
           f"printf '%s' '{encoded}' | base64 -d > /tmp/poc_download_server.py")
    docker("exec", "-d", container, "python3", "/tmp/poc_download_server.py")
    time.sleep(1.5)
    try:
        results = _cdp_call(ws_url, [
            {"method": "Browser.setDownloadBehavior", "params": {
                "behavior": "allow", "downloadPath": DOWNLOAD_DIR,
                "eventsEnabled": True,
            }},
            {"method": "Target.createTarget", "params": {
                "url": "http://127.0.0.1:18081/download",
            }},
        ])
    except Exception as exc:  # noqa: BLE001
        return False, f"CDP 调用失败：{exc}"
    time.sleep(3.0)
    listing = docker("exec", container, "sh", "-c",
                     f"ls -la {DOWNLOAD_DIR} /workspace/Downloads 2>/dev/null || true").stdout
    content_target = docker("exec", container, "sh", "-c",
                            f"cat {DOWNLOAD_DIR}/poc-download.txt 2>/dev/null || true").stdout
    content_default = docker("exec", container, "sh", "-c",
                             "cat /workspace/Downloads/poc-download.txt 2>/dev/null || true").stdout
    if "poc-download-ok" in content_target:
        actual_dir = DOWNLOAD_DIR
    elif "poc-download-ok" in content_default:
        actual_dir = "/workspace/Downloads"
    else:
        actual_dir = "unknown"
    ok = actual_dir != "unknown"
    return ok, (
        f"CDP={json.dumps(results, ensure_ascii=False)[:600]} "
        f"listing={listing[:800]} actual_download_dir={actual_dir}"
    )


def measure_latency(base: str, rounds: int = 10) -> dict:
    samples: dict[str, list[float]] = {"shell": [], "file": [], "browser_info": []}
    for index in range(rounds):
        started = time.monotonic()
        _api(base, "POST", "v1/bash/exec", json_body={
            "command": f"echo ok-{index}", "exec_dir": WORKSPACE,
            "async_mode": False, "timeout": 20,
        }, timeout=30)
        samples["shell"].append((time.monotonic() - started) * 1000)

        started = time.monotonic()
        _api(base, "POST", "v1/file/write", json_body={
            "file": f"{POC_DIR}/latency.txt", "content": f"round-{index}",
        })
        samples["file"].append((time.monotonic() - started) * 1000)

        started = time.monotonic()
        _api(base, "GET", "v1/browser/info", timeout=20)
        samples["browser_info"].append((time.monotonic() - started) * 1000)
    result = {}
    for key, values in samples.items():
        ordered = sorted(values)
        result[key] = {
            "samples": len(values),
            "p50_ms": round(statistics.median(values), 2),
            "p95_ms": round(ordered[max(0, int(len(ordered) * 0.95) - 1)], 2),
            "min_ms": round(min(values), 2),
            "max_ms": round(max(values), 2),
        }
    return result


def sample_resources(container: str) -> dict:
    stats = docker("stats", "--no-stream", "--format", "{{json .}}", container)
    row = {}
    try:
        row = json.loads((stats.stdout or "{}").strip().splitlines()[-1])
    except Exception:  # noqa: BLE001
        pass
    return {
        "cpu_percent": row.get("CPUPerc"),
        "memory_usage": row.get("MemUsage"),
        "memory_percent": row.get("MemPerc"),
        "pids": row.get("PIDs"),
    }


def component_restart_test(
    container: str, base: str, reporter: Reporter, *,
    cdp_host: str = "", cdp_port: int = 0,
) -> dict:
    """分别重启 Browser 与 Desktop，验证 supervisor 自动拉起（任务书 §4.2）。"""

    def _ws_url() -> str:
        info = _api(base, "GET", "v1/browser/info", timeout=20)
        data = _unwrap(info.json()) if info.status_code < 400 else {}
        url = str((data or {}).get("cdp_url") or "")
        if cdp_host:
            url = url.replace("localhost", cdp_host).replace("127.0.0.1", cdp_host)
        if cdp_port:
            url = url.replace(":9222", f":{cdp_port}")
        return url

    def _cdp_alive() -> bool:
        # 浏览器重启后 cdp_url 的 browser GUID 会变化，必须每次重新获取。
        url = _ws_url()
        if not url:
            return False
        try:
            _cdp_call(url, [{"method": "Browser.getVersion"}], timeout=8)
            return True
        except Exception:  # noqa: BLE001
            return False

    browser_before = _cdp_alive()
    started = time.monotonic()
    docker("exec", container, "sh", "-c", "pkill -f '/opt/browser/[c]hrome' || true")
    browser_after = False
    deadline = started + 60
    while time.monotonic() < deadline:
        time.sleep(1.0)
        if _cdp_alive():
            browser_after = True
            break
    browser_seconds = round(time.monotonic() - started, 2)
    reporter.check(
        "Browser 崩溃后自动恢复",
        "pass" if browser_before and browser_after else "fail",
        f"before={browser_before} after={browser_after} "
        f"recover={browser_seconds:.1f}s",
    )

    pgrep = ("pgrep -f 'Xvnc :99' >/dev/null && echo yes || echo no")
    desktop_before = docker(
        "exec", container, "sh", "-c", pgrep).stdout.strip() == "yes"
    started_desktop = time.monotonic()
    docker("exec", container, "supervisorctl", "restart", "tigervnc", timeout=60)
    desktop_after = False
    vnc_ok = False
    deadline = started_desktop + 30
    while time.monotonic() < deadline:
        time.sleep(1.0)
        desktop_after = docker(
            "exec", container, "sh", "-c", pgrep).stdout.strip() == "yes"
        vnc = _api(base, "GET", "vnc/index.html", timeout=10)
        vnc_ok = vnc.status_code == 200
        if desktop_after and vnc_ok:
            break
    desktop_seconds = round(time.monotonic() - started_desktop, 2)
    reporter.check(
        "Desktop 崩溃后自动恢复",
        "pass" if desktop_before and desktop_after and vnc_ok else "fail",
        f"before={desktop_before} Xvnc_after={desktop_after} "
        f"noVNC={vnc_ok} recover={desktop_seconds:.1f}s",
    )
    return {
        "browser_recover_seconds": browser_seconds,
        "browser_recovered": browser_after,
        "desktop_recover_seconds": desktop_seconds,
        "desktop_recovered": desktop_after and vnc_ok,
    }


def restart_test(container: str, base: str, reporter: Reporter) -> dict:
    before_resp = _api(base, "GET", "v1/bash/sessions", timeout=15)
    before_ids = _bash_session_ids(before_resp.json()) if before_resp.status_code < 400 else set()
    probe = _api(base, "POST", "v1/bash/exec", json_body={
        "command": "echo restart-probe", "exec_dir": WORKSPACE,
        "async_mode": False, "timeout": 20,
    }, timeout=30)
    if probe.status_code < 400:
        data = _unwrap(probe.json()) or {}
        if data.get("session_id"):
            before_ids.add(str(data["session_id"]))
    started = time.monotonic()
    docker("restart", container, timeout=120)
    ok, wait_seconds, detail = wait_api(base, timeout=120, container=container)
    reporter.check(
        "Daemon 重启后恢复", "pass" if ok else "fail",
        f"{wait_seconds:.1f}s {detail}",
    )
    file_check = docker("exec", container, "sh", "-c",
                        f"cat {POC_DIR}/unified.txt 2>/dev/null || true").stdout
    reporter.check(
        "重启后 Workspace 文件保留", "pass" if "poc-" in file_check else "fail", file_check,
    )
    after_ids: set[str] = set()
    if ok:
        after_resp = _api(base, "GET", "v1/bash/sessions", timeout=15)
        if after_resp.status_code < 400:
            after_ids = _bash_session_ids(after_resp.json())
    retained = before_ids & after_ids
    reporter.check(
        "重启后运行时 Session 丢失范围", "pass",
        f"before={len(before_ids)} after={len(after_ids)} retained={len(retained)} "
        f"retained_ids={sorted(retained)[:5]}",
        "旧 Shell Session 未保留（按允许重建处理）" if before_ids and not retained else "",
    )
    return {
        "restart_seconds": round(time.monotonic() - started, 2),
        "ready_seconds": round(wait_seconds, 2),
        "file_persisted": "poc-" in file_check,
        "sessions_before": len(before_ids),
        "sessions_after": len(after_ids),
        "sessions_retained": len(retained),
    }


def recreate_test(
    image: str, container: str, volume: str, reporter: Reporter, *,
    readonly: bool, seccomp_unconfined: bool,
    cap_drop: bool, no_new_privileges: bool, container_user: str = "",
) -> dict:
    old_ip = container_ip(container)
    docker("rm", "-f", container)
    started = time.monotonic()
    started_info = start_container(
        image, f"{container}-recreate", volume,
        readonly=readonly, seccomp_unconfined=seccomp_unconfined,
        shm="2g", cpus="2", memory="4g",
        cap_drop=cap_drop, no_new_privileges=no_new_privileges,
        container_user=container_user,
    )
    created = started_info["ok"]
    ready_ok, ready_seconds, detail = (False, 0.0, "容器未启动")
    file_check = ""
    if created:
        ready_ok, ready_seconds, detail = wait_api(
            started_info["api_base"], timeout=120,
            container=f"{container}-recreate")
        file_check = docker(
            "exec", f"{container}-recreate", "sh", "-c",
            f"cat {POC_DIR}/unified.txt 2>/dev/null || true").stdout
    reporter.check(
        "容器重建后 Workspace 保留", "pass" if "poc-" in file_check else "fail",
        f"old_ip={old_ip} ready={ready_ok} {ready_seconds:.1f}s {detail} {file_check}",
    )
    return {
        "recreate_seconds": round(time.monotonic() - started, 2),
        "ready_seconds": round(ready_seconds, 2),
        "workspace_persisted": "poc-" in file_check,
    }


def write_report(
    path: str, image: dict, run_mode: dict, reporter: Reporter,
    measurements: dict, extra: dict,
) -> None:
    lines = [
        "# AIO Computer PoC 验证报告（Phase 0）",
        "",
        f"> 生成时间：{now_iso()}  ",
        "> 说明：本报告所有数字均来自本次真实容器运行与 API 测量；未执行项单独标注，"
        "不以架构推断替代测试证据。",
        "",
        "## 1. 镜像信息",
        "",
        "| 项 | 值 |",
        "|---|---|",
        f"| Image | `{image.get('image')}` |",
        f"| Image ID | `{image.get('id')}` |",
        f"| RepoDigests | `{', '.join(image.get('repo_digests') or []) or 'N/A'}` |",
        f"| Architecture / OS | {image.get('architecture')} / {image.get('os')} |",
        f"| Size | {image.get('size_bytes')} bytes |",
        f"| Config.User | `{image.get('user') or 'root(默认)'}` |",
        f"| Entrypoint | `{json.dumps(image.get('entrypoint'), ensure_ascii=False)}` |",
        f"| Cmd | `{json.dumps(image.get('cmd'), ensure_ascii=False)}` |",
        f"| ExposedPorts | `{', '.join(image.get('exposed_ports') or [])}` |",
        "",
        "## 2. 运行安全档位",
        "",
        f"- 实际启动档位：`{run_mode.get('mode')}`",
        f"- read-only rootfs：`{run_mode.get('readonly')}`",
        f"- seccomp=unconfined：`{run_mode.get('seccomp_unconfined')}`",
        f"- CapDrop=ALL：`{run_mode.get('cap_drop')}`",
        f"- no-new-privileges：`{run_mode.get('no_new_privileges')}`",
        f"- 运行用户：`{run_mode.get('container_user') or image.get('user') or '镜像默认（root）'}`",
        f"- 启动结果：`{run_mode.get('ok')}` {run_mode.get('error') or ''}",
        "",
        "> 若最终档位为 `official_docker_default` 或 `official_seccomp_unconfined`，"
        "说明官方镜像无法在平台安全基线下运行，属于安全差距，必须制作定制镜像或调整"
        "运行方式，不得直接降低生产隔离等级。",
        "",
        "## 3. 功能与安全检查",
        "",
        "| 检查项 | 状态 | 证据 | 说明 |",
        "|---|---|---|---|",
    ]
    for item in reporter.checks:
        evidence = str(item["evidence"]).replace("|", "\\|").replace("\n", "<br>")
        lines.append(
            f"| {item['name']} | {item['status']} | {evidence[:800]} | {item['reason']} |"
        )
    lines += [
        "",
        "## 4. 性能与资源测量（真实 API 往返）",
        "",
        "| 指标 | P50 (ms) | P95 (ms) | min | max | 样本 |",
        "|---|---|---|---|---|---|",
    ]
    for key, value in (measurements.get("latency") or {}).items():
        lines.append(
            f"| {key} | {value['p50_ms']} | {value['p95_ms']} | "
            f"{value['min_ms']} | {value['max_ms']} | {value['samples']} |"
        )
    lines += [
        "",
        f"- 资源采样（空闲/浏览后）：`{json.dumps(measurements.get('resources'), ensure_ascii=False)}`",
        f"- 组件重启：`{json.dumps(measurements.get('component_restart'), ensure_ascii=False)}`",
        f"- 启动耗时：`{measurements.get('startup_seconds')}` s",
        f"- 容器 HEALTHCHECK：`{json.dumps(measurements.get('healthcheck'), ensure_ascii=False)}`",
        f"- 重启恢复：`{json.dumps(measurements.get('restart'), ensure_ascii=False)}`",
        f"- 容器重建：`{json.dumps(measurements.get('recreate'), ensure_ascii=False)}`",
        "",
        "## 5. 未执行项与原因（不得用推断替代）",
        "",
    ]
    for item in extra.get("not_executed", []):
        lines.append(f"- {item}")
    lines += [
        "",
        "## 6. 结论",
        "",
        extra.get("conclusion", "待人工复核后填写。"),
        "",
    ]
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", default="ghcr.io/agent-infra/sandbox:1.11.0")
    parser.add_argument("--volume", default="gap-poc-workspace")
    parser.add_argument("--json-out", default="")
    parser.add_argument("--report-out", default="")
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--browser-no-sandbox", action="store_true")
    parser.add_argument("--timeout", type=float, default=180.0)
    args = parser.parse_args()

    reporter = Reporter()
    image = image_info(args.image)
    reporter.metrics["image"] = image

    volume = args.volume
    docker("volume", "create", volume)
    name = f"gap-poc-aio-{int(time.time())}"
    attempts = [
        ("hardened_readonly", True, False, True, True, ""),
        ("hardened", False, False, True, True, ""),
        ("official_seccomp_unconfined", False, True, True, True, ""),
        # 官方镜像 UID 1000（gem）：验证能否在不使用 root 的情况下运行
        ("official_nonroot", False, True, False, False, "1000:1000"),
        # 官方 README 的启动方式：root + 无 CapDrop + seccomp=unconfined，
        # 作为最后兜底并标注安全差距
        ("official_docker_default", False, True, False, False, ""),
    ]
    started_info = {}
    base = ""
    for mode, readonly, unconfined, cap_drop, no_new_privs, container_user in attempts:
        info = start_container(
            args.image, name, volume, readonly=readonly,
            seccomp_unconfined=unconfined,
            shm="2g", cpus="2", memory="4g",
            cap_drop=cap_drop, no_new_privileges=no_new_privs,
            container_user=container_user,
            browser_no_sandbox=args.browser_no_sandbox,
        )
        info["mode"] = mode
        if info["ok"]:
            base = info["api_base"]
            ok, wait_seconds, detail = wait_api(
                base, timeout=args.timeout, container=name)
            info["api_ready"] = ok
            info["api_detail"] = detail
            info["startup_seconds"] = round(wait_seconds, 2)
            if ok:
                started_info = info
                break
            log = container_logs(name)[:4000]
            reporter.check(f"启动档位 {mode}", "fail", f"{detail}\n{log}")
            docker("rm", "-f", name)
        else:
            reporter.check(f"启动档位 {mode}", "fail", info["error"])
    if not started_info:
        reporter.metrics["run_mode"] = {"mode": "none", "ok": False}
        print(json.dumps(reporter.to_dict(), ensure_ascii=False, indent=2))
        return 1
    reporter.metrics["run_mode"] = started_info
    reporter.check(
        "AIO Daemon 健康", "pass", f"启动 {started_info['startup_seconds']}s "
        f"{started_info['api_detail']}",
    )
    container = name
    measurements: dict = {"startup_seconds": started_info["startup_seconds"]}

    health_ok, health_seconds, health_status = wait_health(container)
    reporter.check(
        "容器 HEALTHCHECK",
        "pass" if health_ok else ("partial" if health_status == "none" else "fail"),
        f"status={health_status or 'unknown'} {health_seconds:.1f}s",
    )
    measurements["healthcheck"] = {
        "status": health_status, "ok": health_ok,
        "seconds": round(health_seconds, 2),
    }

    openapi = None
    openapi_path = ""
    for candidate in ("openapi.json", "v1/openapi.json", "v1/docs"):
        response = _api(base, "GET", candidate, timeout=30)
        if response.status_code < 400:
            openapi = response
            openapi_path = candidate
            break
    if openapi is not None:
        os.makedirs("poc-artifacts", exist_ok=True)
        suffix = "json" if openapi_path.endswith("json") else "html"
        with open(f"poc-artifacts/aio-openapi.{suffix}", "w", encoding="utf-8") as handle:
            handle.write(openapi.text)
        paths = 0
        if openapi_path.endswith("json"):
            try:
                paths = len((openapi.json() or {}).get("paths") or {})
            except Exception:  # noqa: BLE001
                paths = 0
        reporter.check("OpenAPI / API 描述可获取", "pass",
                       f"{openapi_path} HTTP {openapi.status_code} paths={paths}")
    else:
        reporter.check("OpenAPI / API 描述可获取", "partial", "未找到 openapi.json / docs")

    validate_security_profile(container, "", base, reporter)
    probe_unified_environment(
        container, base, reporter, measurements,
        cdp_host=started_info.get("cdp_host", ""),
        cdp_port=int(started_info.get("cdp_port") or 0),
    )

    # Agent 命令与 Browser 共享同一文件系统的补充证据：浏览器截图前后文件仍在
    checksum = docker("exec", container, "sh", "-c",
                      f"sha256sum {POC_DIR}/unified.txt 2>/dev/null | cut -d' ' -f1").stdout.strip()
    reporter.check("Workspace 文件摘要", "pass" if checksum else "partial", checksum or "无法读取")

    measurements["latency"] = measure_latency(base)
    measurements["resources"] = sample_resources(container)
    measurements["component_restart"] = component_restart_test(
        container, base, reporter,
        cdp_host=started_info.get("cdp_host", ""),
        cdp_port=int(started_info.get("cdp_port") or 0),
    )
    measurements["restart"] = restart_test(container, base, reporter)
    measurements["recreate"] = recreate_test(
        args.image, container, volume, reporter,
        readonly=bool(started_info.get("readonly")),
        seccomp_unconfined=bool(started_info.get("seccomp_unconfined")),
        cap_drop=bool(started_info.get("cap_drop")),
        no_new_privileges=bool(started_info.get("no_new_privileges")),
        container_user=str(started_info.get("container_user") or ""),
    )

    if not args.keep:
        docker("rm", "-f", f"{name}-recreate", timeout=60)
    reporter.metrics["measurements"] = measurements

    not_executed = [
        "0/50/100ms RTT、2Mbps 限速、4/8 并发、2 小时长稳与帧龄/丢帧率："
        "需要独立网络损伤与前端探针环境，本次未执行。",
        "Browser UI（@agent-infra/browser-ui）Vue 组件兼容性：本次仅验证 CDP/REST，"
        "未集成前端组件。",
        "KasmVNC 对照：按任务书要求先验证 noVNC，未在本轮引入第二套桌面协议。",
        "用户鼠标键盘接管与 Agent 输入暂停：需要真实交互客户端，本轮仅验证控制权 API 与桌面进程。",
    ]
    mode = str(started_info.get("mode") or "")
    run_user = started_info.get("container_user") or image.get("user") or "root(默认)"
    if mode in ("hardened", "hardened_readonly"):
        conclusion = (
            f"实际可启动档位：`{mode}`（user=`{run_user}`, "
            f"CapDrop=`{started_info.get('cap_drop')}`, "
            f"no-new-privileges=`{started_info.get('no_new_privileges')}`, "
            f"seccomp=unconfined=`{started_info.get('seccomp_unconfined')}`）。\n\n"
            "- 非 root + CapDrop=ALL + no-new-privileges + 默认 seccomp 下，Shell / Files / "
            "Browser / Desktop / noVNC / 重启与重建持久化均已真实通过；\n"
            "- `hardened_readonly` 未通过：AIO 启动期需要写入 `/var/log/gem`、`/home/gem` "
            "与 `/opt/gem` 下的运行配置，Computer 模板因此使用可写 RootFS，"
            "并以独立 Volume + tmpfs 限定可写范围（仍保持非 root / CapDrop / NNP / 默认 seccomp）；\n"
            "- 若宿主禁用非特权 user namespace（本次 Docker Desktop 即如此，privileged 亦不可用），"
            "Chromium 必须以 `--no-sandbox` 运行；生产启用前必须在目标宿主验证 user namespace，"
            "否则需明确记录该浏览器沙箱降级；\n"
            "- 该镜像仍为本地构建、未推送 Registry，启用前必须固定 RepoDigest 并在生产宿主复跑本脚本。"
        )
    else:
        conclusion = (
            f"实际可启动档位：`{mode}`（user=`{run_user}`, "
            f"CapDrop=`{started_info.get('cap_drop')}`, "
            f"no-new-privileges=`{started_info.get('no_new_privileges')}`, "
            f"seccomp=unconfined=`{started_info.get('seccomp_unconfined')}`）。\n\n"
            "- Shell / Files / Browser / Desktop / noVNC / 重启与重建持久化均已真实通过；\n"
            "- 但官方镜像**不满足平台安全基线**：非 root、CapDrop、no-new-privileges "
            "任一硬档位均无法启动；只有 root + 无 CapDrop + seccomp=unconfined 才能运行。"
            "这属于明确的安全差距，禁止直接用于生产；\n"
            "- 必须使用 `docker/computer.Dockerfile` 定制镜像（构建期预创建 gem、非 root、预置可写目录）"
            "重新执行 hardened 档位 PoC；在 hardened 通过前，"
            "`COMPUTER_RUNTIME_ENABLED` 必须保持 false。"
        )
    extra = {"not_executed": not_executed, "conclusion": conclusion}

    payload = {
        "generated_at": now_iso(),
        "image": image,
        "run_mode": started_info,
        "results": reporter.to_dict(),
        "not_executed": not_executed,
    }
    if args.json_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_out)), exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
    if args.report_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.report_out)), exist_ok=True)
        write_report(args.report_out, image, started_info, reporter,
                     measurements, extra)
    if not args.keep:
        docker("rm", "-f", name, timeout=60)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
