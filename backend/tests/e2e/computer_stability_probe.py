"""E12 / §5.1 长稳探针：真实前端画面 + 平台 API + Computer 资源，持续 N 分钟。

用法：
    python backend/tests/e2e/computer_stability_probe.py --minutes 120 \
        --conversation 506 --output docs/computer-cutover/evidence/e12-stability-2h.json

前置：目标会话存在长期 BrowserSession（绑定当前 Computer 的动态页面）。
探针保持一个真实前端页面打开，周期性测量帧率/帧龄/Heap，并检查
/api/health、Sandbox 状态、WorkspaceService 健康与容器内存。
"""
from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from frontend_stream_probe import (  # noqa: E402
    HOOK, frame_stats, http_json, resource_sample,
)


def docker_memory(container: str) -> dict[str, Any]:
    try:
        out = subprocess.run(
            ["docker", "stats", "--no-stream", "--format",
             "{{.MemUsage}}", container],
            capture_output=True, text=True, timeout=30,
        )
        return {"raw": out.stdout.strip(), "error": out.stderr.strip()[:200]}
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:200]}


def service_states(api: str, token: str, workspace_id: int) -> list[dict[str, Any]]:
    data = http_json(f"{api}/api/v2/workspaces/{workspace_id}/services", token=token)
    return [
        {"id": row.get("id"), "name": row.get("name"), "state": row.get("observed_state")}
        for row in (data.get("items") or [])
    ]


def computer_command(api: str, token: str, workspace_id: int, command: str,
                     wait_seconds: float = 15.0) -> dict[str, Any]:
    return http_json(
        f"{api}/api/v2/computer/workspaces/{workspace_id}/commands",
        "POST", token=token,
        payload={
            "command": command,
            "working_directory": "/workspace",
            "timeout_seconds": 120,
            "wait_seconds": wait_seconds,
        },
    )


def browser_session_states(api: str, token: str, conversation: int) -> list[dict[str, Any]]:
    data = http_json(
        f"{api}/api/v2/browser/sessions?conversation_id={conversation}", token=token,
    )
    return [
        {"id": row.get("id"), "status": row.get("status")}
        for row in (data.get("sessions") or [])
    ]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1")
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--username", default="admin")
    parser.add_argument("--password", default="123456")
    parser.add_argument("--conversation", type=int, required=True)
    parser.add_argument("--workspace", type=int, default=70)
    parser.add_argument("--container", default="gap-sbx-136-g6")
    parser.add_argument("--minutes", type=float, default=120)
    parser.add_argument("--interval", type=float, default=60)
    parser.add_argument("--sample-seconds", type=float, default=10)
    parser.add_argument("--idle-every-minutes", type=float, default=0,
                        help="每隔 N 分钟关闭浏览器面板模拟空闲（0=关闭该行为）")
    parser.add_argument("--idle-seconds", type=float, default=180)
    parser.add_argument("--heartbeat", action="store_true",
                        help="在 Computer 中启动 8h 级后台心跳任务并持续校验")
    parser.add_argument("--heartbeat-path", default="/workspace/soak-heartbeat.txt")
    parser.add_argument("--output", default="")
    args = parser.parse_args()

    auth = http_json(
        f"{args.api}/api/v1/auth/login", "POST",
        payload={"username": args.username, "password": args.password},
    )
    access, refresh = auth["access_token"], auth["refresh_token"]
    deadline = time.time() + args.minutes * 60
    samples: list[dict[str, Any]] = []
    failures: list[str] = []
    heartbeat: dict[str, Any] = {"path": args.heartbeat_path, "lines_prev": None}
    containers_before = sorted(subprocess.run(
        ["docker", "ps", "-a", "--format", "{{.Names}}", "--filter", "label=platform.managed=true"],
        capture_output=True, text=True, timeout=30,
    ).stdout.split())
    if args.heartbeat:
        start = computer_command(
            args.api, access, args.workspace,
            f"rm -f {args.heartbeat_path} {args.heartbeat_path}.pid; "
            f"setsid nohup sh -c 'while true; do date -u +%s >> {args.heartbeat_path}; "
            f"sleep 30; done' >/dev/null 2>&1 < /dev/null & "
            f"echo $! > {args.heartbeat_path}.pid; sleep 1; cat {args.heartbeat_path}.pid",
        )
        heartbeat["start"] = {
            "status": start.get("status"),
            "exit_code": start.get("exit_code"),
            "pid": (start.get("stdout") or "").strip(),
        }

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1600, "height": 1000})
        context.add_init_script(HOOK)
        context.add_init_script(
            "try { localStorage.setItem('access_token', %s);"
            "localStorage.setItem('refresh_token', %s); } catch (e) {}"
            % (json.dumps(access), json.dumps(refresh))
        )
        page = context.new_page()
        page.goto(f"{args.base}/login", wait_until="domcontentloaded")
        page.wait_for_timeout(500)
        page.goto(f"{args.base}/workspace?conversation={args.conversation}",
                  wait_until="domcontentloaded")
        page.wait_for_selector("button[aria-label='Agent 浏览器']", timeout=60000)
        page.click("button[aria-label='Agent 浏览器']")
        page.wait_for_selector("canvas.sbv-canvas", timeout=60000)
        page.wait_for_function("() => window.__e12.frames.length > 0", timeout=60000)

        next_idle = (
            time.time() + args.idle_every_minutes * 60
            if args.idle_every_minutes > 0 else 0
        )
        while time.time() < deadline:
            cycle_started = time.time()
            sample: dict[str, Any] = {
                "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "elapsed_s": round(cycle_started - (deadline - args.minutes * 60), 1),
            }
            try:
                sample["frames"] = frame_stats(page, args.sample_seconds)
                sample["resource"] = resource_sample(page)
                sample["health"] = http_json(f"{args.api}/api/health")
                sandbox = http_json(
                    f"{args.api}/api/v2/workspaces/{args.workspace}/sandbox",
                    token=access,
                ).get("sandbox") or {}
                sample["sandbox"] = {
                    "id": sandbox.get("id"),
                    "generation": sandbox.get("generation"),
                    "observed_state": sandbox.get("observed_state"),
                }
                sample["services"] = service_states(args.api, access, args.workspace)
                sample["container"] = docker_memory(args.container)
                sessions = browser_session_states(args.api, access, args.conversation)
                sample["browser_sessions"] = sessions
                live = {"created", "starting", "ready", "agent_running",
                        "user_takeover", "waiting_approval"}
                if not any(row.get("status") in live for row in sessions):
                    failures.append(f"{sample['at']} browser_session_not_live")
                if args.heartbeat:
                    beat = computer_command(
                        args.api, access, args.workspace,
                        f"wc -l < {args.heartbeat_path} 2>/dev/null || echo 0; "
                        f"tail -n 1 {args.heartbeat_path} 2>/dev/null || true",
                    )
                    lines = (beat.get("stdout") or "").splitlines()
                    count = int(lines[0].strip() or 0) if lines else 0
                    sample["heartbeat"] = {
                        "status": beat.get("status"),
                        "duration_ms": beat.get("duration_ms"),
                        "lines": count,
                        "last_ts": lines[1].strip() if len(lines) > 1 else "",
                    }
                    if heartbeat["lines_prev"] is not None and count <= heartbeat["lines_prev"]:
                        failures.append(f"{sample['at']} heartbeat_stalled lines={count}")
                    heartbeat["lines_prev"] = count
                if sample["frames"].get("fps", 0) < 20:
                    failures.append(f"{sample['at']} fps={sample['frames'].get('fps')}")
                if sample["sandbox"].get("observed_state") != "ready":
                    failures.append(
                        f"{sample['at']} sandbox={sample['sandbox'].get('observed_state')}"
                    )
                if any(row.get("state") != "healthy" for row in sample["services"]):
                    failures.append(f"{sample['at']} services_not_healthy")
                if next_idle and time.time() >= next_idle:
                    next_idle = time.time() + args.idle_every_minutes * 60
                    page.evaluate("() => window.__e12.reset()")
                    page.click("button[aria-label='Agent 浏览器']")
                    page.wait_for_selector("canvas.sbv-canvas", state="detached",
                                            timeout=30000)
                    time.sleep(args.idle_seconds)
                    wake_started = time.time()
                    page.click("button[aria-label='Agent 浏览器']")
                    page.wait_for_selector("canvas.sbv-canvas", timeout=60000)
                    page.wait_for_function(
                        "() => window.__e12.frames.length > 0", timeout=60000)
                    sample["idle_wake"] = {
                        "idle_seconds": args.idle_seconds,
                        "wake_ms": round((time.time() - wake_started) * 1000, 1),
                    }
            except Exception as exc:  # noqa: BLE001
                sample["error"] = str(exc)[:500]
                failures.append(f"{sample['at']} error={sample['error'][:120]}")
                try:
                    page.reload(wait_until="domcontentloaded")
                    page.wait_for_selector("canvas.sbv-canvas", timeout=60000)
                except Exception:  # noqa: BLE001
                    pass
            samples.append(sample)
            print(json.dumps(sample, ensure_ascii=False), flush=True)
            wait = args.interval - (time.time() - cycle_started)
            if wait > 0:
                time.sleep(wait)

        if args.heartbeat:
            stop = computer_command(
                args.api, access, args.workspace,
                f"pid=$(cat {args.heartbeat_path}.pid 2>/dev/null || echo 0); "
                f"if [ \"$pid\" != \"0\" ]; then "
                f"kill -TERM -$pid 2>/dev/null || kill -TERM $pid 2>/dev/null || true; fi; "
                f"rm -f {args.heartbeat_path}.pid; "
                f"wc -l < {args.heartbeat_path} 2>/dev/null || echo 0",
            )
            lines = (stop.get("stdout") or "").splitlines()
            heartbeat["lines_final"] = int(lines[0].strip() or 0) if lines else 0
            heartbeat["stop"] = {"status": stop.get("status")}
            minimum = max(2, int(args.minutes * 2 * 0.5))
            if heartbeat["lines_final"] < minimum:
                failures.append(
                    f"heartbeat_lines_final={heartbeat['lines_final']}<{minimum}"
                )
        browser.close()

    containers_after = sorted(subprocess.run(
        ["docker", "ps", "-a", "--format", "{{.Names}}", "--filter", "label=platform.managed=true"],
        capture_output=True, text=True, timeout=30,
    ).stdout.split())
    orphans = [name for name in containers_after if name not in containers_before]
    if orphans:
        failures.append(f"orphan_containers={','.join(orphans)}")

    fps_values = [
        float(item["frames"]["fps"]) for item in samples
        if isinstance(item.get("frames"), dict) and item["frames"].get("fps")
    ]
    first_frames = [
        float(item["frames"]["frame_age_ms"]["p95"])
        for item in samples
        if isinstance(item.get("frames"), dict)
        and item["frames"].get("frame_age_ms", {}).get("p95") is not None
    ]
    heaps = [
        item["resource"]["heap_bytes"] for item in samples
        if isinstance(item.get("resource"), dict) and item["resource"].get("heap_bytes")
    ]
    result = {
        "minutes": args.minutes,
        "samples": len(samples),
        "fps": {
            "min": round(min(fps_values), 2) if fps_values else None,
            "mean": round(statistics.fmean(fps_values), 2) if fps_values else None,
        },
        "frame_age_p95": {
            "max": round(max(first_frames), 2) if first_frames else None,
            "mean": round(statistics.fmean(first_frames), 2) if first_frames else None,
        },
        "heap_bytes": {
            "max": max(heaps) if heaps else None,
            "first": heaps[0] if heaps else None,
            "last": heaps[-1] if heaps else None,
        },
        "idle_wakes": [s["idle_wake"] for s in samples if s.get("idle_wake")],
        "heartbeat": heartbeat if args.heartbeat else None,
        "containers_before": containers_before,
        "containers_after": containers_after,
        "orphan_containers": orphans,
        "failures": failures,
        "status": "PASS" if not failures and fps_values else "FAIL",
        "samples_detail": samples,
    }
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    print(json.dumps({
        "status": result["status"], "samples": result["samples"],
        "fps": result["fps"], "frame_age_p95": result["frame_age_p95"],
        "heap_bytes": result["heap_bytes"], "failures": failures[:10],
    }, ensure_ascii=False))
    raise SystemExit(0 if result["status"] == "PASS" else 1)


if __name__ == "__main__":
    main()
