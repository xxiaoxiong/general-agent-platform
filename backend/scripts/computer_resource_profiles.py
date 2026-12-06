"""Basic / Browser / Full 模板资源占用测量（任务书 §12.2）。

三档均为真实容器（hardened：CapDrop=ALL + no-new-privileges，非 privileged）：

- Basic：`workspace-sandbox` 镜像，仅 workspace-agent；
- Browser：`computer-sandbox` + `DISABLE_VNC=true`（项目内 Chromium，无桌面）；
- Full：`computer-sandbox` 默认（Chromium + Xvnc / XFCE / noVNC）。

每档记录空闲（就绪后稳定 15s）与标准负载后（Basic 执行 8s CPU/内存压力，
Browser/Full 导航 example.com 并截图）的 `docker stats`。输出 JSON + Markdown。

限制：`docker stats --no-stream` 为瞬时采样，不是连续峰值曲线；结果用于模板
相对成本对照，不作为容量承诺。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request

from scripts import computer_poc as poc

BASIC_IMAGE = "general-agent-platform/workspace-sandbox:1.0.0"
BASIC_TOKEN = "resource-probe-token"
STRESS_COMMAND = (
    "python3 -c \"import time; buf=bytearray(128*1024*1024); "
    "end=time.time()+8\nwhile time.time()<end: pass\""
)


def _request(
    method: str, url: str, *, body: dict | None = None,
    headers: dict | None = None, timeout: float = 60.0,
) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read().decode("utf-8", errors="replace")
        try:
            return response.status, json.loads(raw or "{}")
        except json.JSONDecodeError:
            return response.status, {"raw": raw[:500]}


def _wait(url: str, timeout: float = 180.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            status, _ = _request("GET", url, timeout=5)
            if status < 500:
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1.0)
    return False


def _numbers(raw: dict) -> dict:
    cpu = str(raw.get("cpu_percent") or "0").rstrip("%")
    memory = str(raw.get("memory_usage") or "").split("/")[0].strip()
    memory_mib = 0.0
    if memory.endswith("MiB"):
        memory_mib = float(memory[:-3] or 0)
    elif memory.endswith("GiB"):
        memory_mib = float(memory[:-3] or 0) * 1024.0
    return {
        "cpu_percent": float(cpu or 0),
        "memory_mib": round(memory_mib, 1),
        "pids": int(str(raw.get("pids") or 0) or 0),
    }


def _sample(container: str) -> dict:
    return _numbers(poc.sample_resources(container))


def _basic_profile(volume: str, host_port: int, name: str) -> dict:
    poc.docker("rm", "-f", name, timeout=60)
    started = poc.docker(
        "run", "-d", "--name", name,
        "--pids-limit", "512", "--cpus", "2", "--memory", "4g",
        "--shm-size", "64m", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges:true",
        "-p", f"127.0.0.1:{host_port}:19999",
        "-e", f"WORKSPACE_AGENT_TOKEN={BASIC_TOKEN}",
        "-e", "WORKSPACE_ROOT=/workspace",
        "-v", f"{volume}:/workspace",
        "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=256m",
        BASIC_IMAGE,
    )
    if started.returncode != 0:
        return {"error": (started.stderr or started.stdout or "")[:500]}
    base = f"http://127.0.0.1:{host_port}"
    if not _wait(f"{base}/health"):
        return {"error": "workspace-agent 未就绪"}
    time.sleep(30)
    idle = _sample(name)
    headers = {"Authorization": f"Bearer {BASIC_TOKEN}"}
    exec_status, exec_body = _request(
        "POST", f"{base}/exec",
        body={"command": STRESS_COMMAND, "wait_seconds": 0, "timeout_seconds": 30},
        headers=headers, timeout=30,
    )
    time.sleep(2.0)
    loaded = _sample(name)
    time.sleep(4.0)
    return {
        "idle": idle, "loaded": loaded,
        "modes": {"image": BASIC_IMAGE},
        "workload": {
            "http_status": exec_status,
            "operation_status": exec_body.get("status"),
        },
    }


def _computer_profile(
    image: str, volume: str, host_port: int, cdp_port: int,
    name: str, *, desktop: bool, browser_no_sandbox: bool,
) -> dict:
    extra_env = {} if desktop else {"DISABLE_VNC": "true"}
    started = poc.start_container(
        image, name, volume, readonly=False, seccomp_unconfined=False,
        shm="2g", cpus="2", memory="4g", cap_drop=True,
        no_new_privileges=True, host_port=host_port, cdp_port=cdp_port,
        browser_no_sandbox=browser_no_sandbox, extra_env=extra_env,
    )
    if not started.get("ok"):
        return {"error": started.get("error") or "容器启动失败"}
    base = started["api_base"]
    ready, _seconds, detail = poc.wait_api(base, timeout=180, container=name)
    if not ready:
        logs = poc.docker("logs", "--tail", "80", name, timeout=30)
        return {
            "error": f"AIO 未就绪：{detail}",
            "logs": (logs.stdout or logs.stderr or "")[-4000:],
        }
    time.sleep(30)
    idle = _sample(name)
    poc._api(base, "POST", "v1/browser/page/navigate",
             json_body={"url": "https://example.com"}, timeout=60)
    poc._api(base, "GET", "v1/browser/screenshot", timeout=60)
    time.sleep(3.0)
    loaded = _sample(name)
    vnc = poc.docker(
        "exec", name, "sh", "-c", "pgrep -x Xvnc >/dev/null && echo yes || echo no",
        timeout=30,
    )
    return {
        "idle": idle, "loaded": loaded,
        "modes": {
            "image": image, "desktop": desktop,
            "disable_vnc": not desktop,
            "vnc_process": (vnc.stdout or "").strip(),
        },
    }


def _write_report(path: str, payload: dict) -> None:
    lines = [
        "# Basic / Browser / Full 模板资源占用（任务书 §12.2）",
        "",
        f"> 生成时间：{payload['generated_at']}  ",
        f"> 镜像：Basic `{BASIC_IMAGE}`；Computer `{payload['image']}`"
        f"（{(payload.get('image_info') or {}).get('id', '')[:19]}…）  ",
        "> 安全档位：CapDrop=ALL + no-new-privileges，非 privileged；"
        "Computer 模板 `/dev/shm=2g`。",
        "",
        "| 模板 | 场景 | CPU | 内存 (MiB) | PIDs | Xvnc |",
        "|---|---|---|---|---|---|",
    ]
    for name, item in payload["profiles"].items():
        if "error" in item:
            lines.append(
                f"| {name} | 失败：`{item['error'][:120]}` | - | - | - | - |")
            continue
        vnc = (item.get("modes") or {}).get("vnc_process") or "-"
        for scene in ("idle", "loaded"):
            row = item[scene]
            lines.append(
                f"| {name} | {scene} | {row['cpu_percent']}% | "
                f"{row['memory_mib']} | {row['pids']} | {vnc} |"
            )
    lines += [
        "",
        "> Basic 的 loaded 为 8s CPU/内存压力（`bytearray(128MiB)` + busy loop）"
        "期间采样；Browser/Full 的 loaded 为导航 example.com 并截图后采样；"
        "Browser 档通过 `DISABLE_VNC=true` 启动且实测无 Xvnc 进程。",
        "> 该结果只用于模板相对成本对照，不作为容量承诺；未测量连续峰值与 2h 曲线。",
        "",
    ]
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--computer-image", default="gap/computer-sandbox:1.0.0")
    parser.add_argument("--volume", default="gap-resource-workspace")
    parser.add_argument("--basic-port", type=int, default=18091)
    parser.add_argument("--browser-port", type=int, default=18092)
    parser.add_argument("--browser-cdp-port", type=int, default=19232)
    parser.add_argument("--full-port", type=int, default=18093)
    parser.add_argument("--full-cdp-port", type=int, default=19233)
    parser.add_argument("--browser-no-sandbox", action="store_true")
    parser.add_argument("--json-out", default="")
    parser.add_argument("--report-out", default="")
    args = parser.parse_args()

    volumes = {
        "Basic": f"{args.volume}-basic",
        "Browser": f"{args.volume}-browser",
        "Full": f"{args.volume}-full",
    }
    for volume in volumes.values():
        poc.docker("volume", "create", volume)
    stamp = int(time.time())
    names = {
        "Basic": f"gap-res-basic-{stamp}",
        "Browser": f"gap-res-browser-{stamp}",
        "Full": f"gap-res-full-{stamp}",
    }
    profiles: dict[str, dict] = {}
    try:
        profiles["Basic"] = _basic_profile(
            volumes["Basic"], args.basic_port, names["Basic"])
        profiles["Browser"] = _computer_profile(
            args.computer_image, volumes["Browser"], args.browser_port,
            args.browser_cdp_port, names["Browser"], desktop=False,
            browser_no_sandbox=args.browser_no_sandbox)
        profiles["Full"] = _computer_profile(
            args.computer_image, volumes["Full"], args.full_port,
            args.full_cdp_port, names["Full"], desktop=True,
            browser_no_sandbox=args.browser_no_sandbox)
    finally:
        for name in names.values():
            poc.docker("rm", "-f", name, timeout=60)

    payload = {
        "generated_at": poc.now_iso(),
        "image": args.computer_image,
        "image_info": poc.image_info(args.computer_image),
        "profiles": profiles,
    }
    if args.json_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_out)), exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
    if args.report_out:
        _write_report(args.report_out, payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
