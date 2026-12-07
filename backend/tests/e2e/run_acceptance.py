"""一键端到端验收：静态架构门禁 + 真实前端画面/点击/终端/文件/接管。

前置（与 03-acceptance.md 一致）：
- Compose 已启动，目标项目 Computer 为 ready；
- 目标会话已有活动 BrowserSession，且页面 Origin 允许访问项目服务端口；
- 宿主可运行 Playwright Chromium；backend 容器名可执行 docker exec。

用法：
    python backend/tests/e2e/run_acceptance.py --conversation 506 \
        --workspace 70 --project 72 --service-port 18081 \
        --output docs/computer-cutover/evidence/acceptance-report.json

说明：
- 每步都保留独立原始证据（acceptance-*.json），最终报告汇总命令、退出码与关键指标；
- 任一必需步骤失败则以非零码退出，报告 status=FAIL，不把未执行/失败写成通过；
- E07 并发与弱网属于可选重型步骤（--with-concurrency / --with-weak-net），
  默认不执行，避免一键验收干扰正在观察的 Computer。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
E2E = Path(__file__).resolve().parent
EVIDENCE = ROOT / "docs" / "computer-cutover" / "evidence"


def http_json(url: str, method: str = "GET", token: str = "", payload: Any = None,
              timeout: float = 60) -> Any:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"{method} {url} -> {exc.code}: {body[:400]}") from exc


def run(cmd: list[str], timeout: float, cwd: Path = ROOT) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, cwd=str(cwd), capture_output=True, text=True, timeout=timeout,
    )


def load(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {}


def navigate(session_id: str, url: str, container: str) -> dict[str, Any]:
    code = (
        "import asyncio\n"
        "from app.services.browser import browser_client\n"
        f"result = asyncio.run(browser_client.action({session_id!r}, "
        f"{{'action': 'navigate', 'value': {url!r}}}))\n"
        "print(result)\n"
    )
    proc = run(
        ["docker", "exec", "-w", "/app", "-e", "PYTHONPATH=/app", container,
         "python", "-c", code],
        timeout=180,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"导航失败 {url}: {proc.stderr.strip()[-400:] or proc.stdout.strip()[-400:]}"
        )
    return {"url": url, "output": proc.stdout.strip()[-400:]}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1")
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--username", default="admin")
    parser.add_argument("--password", default="123456")
    parser.add_argument("--conversation", type=int, required=True)
    parser.add_argument("--workspace", type=int, required=True)
    parser.add_argument("--project", type=int, required=True)
    parser.add_argument("--service-port", type=int, default=18081)
    parser.add_argument("--session", default="", help="指定 BrowserSession；默认取会话内活动会话")
    parser.add_argument("--backend-container", default="ai_plat_backend")
    parser.add_argument("--dynamic-seconds", type=float, default=60)
    parser.add_argument("--first-frame-samples", type=int, default=50,
                        help="首帧采样次数（关闭/重开面板计一次；≥2 时报告中给出 P95）")
    parser.add_argument("--click-samples", type=int, default=100)
    parser.add_argument("--terminal-samples", type=int, default=100)
    parser.add_argument("--skip", default="", help="逗号分隔的步骤名：static,network,dynamic,click,scroll,terminal,file,takeover")
    parser.add_argument("--with-concurrency", action="store_true")
    parser.add_argument("--with-weak-net", action="store_true")
    parser.add_argument("--with-runner-failure", action="store_true",
                        help="最后执行 E10：停止/恢复 Runner，验证结构化错误与同一会话恢复")
    parser.add_argument("--weak-net-kbps", type=float, default=2000)
    parser.add_argument("--weak-net-delay-ms", type=float, default=25)
    parser.add_argument("--output", default=str(EVIDENCE / "acceptance-report.json"))
    args = parser.parse_args()
    skip = {item.strip() for item in args.skip.split(",") if item.strip()}

    started = time.time()
    report: dict[str, Any] = {
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "conversation": args.conversation,
        "workspace": args.workspace,
        "project": args.project,
        "steps": [],
        "preflight": {},
        "status": "FAIL",
    }
    failures: list[str] = []

    def add_step(name: str, status: str, detail: dict[str, Any]) -> None:
        report["steps"].append({"name": name, "status": status, **detail})
        if status != "PASS":
            failures.append(name)

    login = http_json(
        f"{args.api}/api/v1/auth/login", "POST",
        payload={"username": args.username, "password": args.password},
    )
    access = login["access_token"]

    # ── 预检 ─────────────────────────────────────────────────────────────
    health = http_json(f"{args.api}/api/health")
    sandbox = http_json(
        f"{args.api}/api/v2/workspaces/{args.workspace}/sandbox", token=access,
    ).get("sandbox") or {}
    sessions = http_json(
        f"{args.api}/api/v2/browser/sessions?conversation_id={args.conversation}",
        token=access,
    ).get("sessions") or []
    # interrupted 可能是上一代 Computer 的旧会话，不能用于本次验收；
    # 没有 live 会话时由下面的 helper 新建一个。
    live_status = ("created", "starting", "ready", "agent_running",
                   "user_takeover", "waiting_approval")
    active = [row for row in sessions if row.get("status") in live_status]
    if args.session:
        active = [row for row in active if row.get("id") == args.session] or active
    if not active:
        # 一键验收可在没有活动会话时创建一个 local 模式会话（Computer 内服务页）。
        helper = E2E / "create_local_browser_session.py"
        target = f"{args.backend_container}:/tmp/gap_create_session.py"
        copied = run(["docker", "cp", str(helper), target], timeout=120)
        if copied.returncode != 0:
            raise SystemExit(f"预检失败：创建会话脚本复制失败 {copied.stderr[-300:]}")
        origin = base = f"http://127.0.0.1:{args.service_port}"
        created = run([
            "docker", "exec", "-w", "/app", "-e", "PYTHONPATH=/app",
            args.backend_container, "python", "/tmp/gap_create_session.py",
            "--conversation", str(args.conversation),
            "--workspace", str(args.workspace),
            "--project", str(args.project),
            "--url", f"{base}/dynamic.html", "--origin", origin,
            "--ttl-seconds", "86400",
        ], timeout=180)
        if created.returncode != 0:
            raise SystemExit(f"预检失败：{created.stderr.strip()[-400:]}")
        session_id = created.stdout.strip().splitlines()[-1].strip()
        sessions = http_json(
            f"{args.api}/api/v2/browser/sessions?conversation_id={args.conversation}",
            token=access,
        ).get("sessions") or []
        active = [row for row in sessions if row.get("id") == session_id]
    if not active:
        raise SystemExit("预检失败：会话内没有活动 BrowserSession")
    session = active[0]
    session_id = str(session["id"])
    if session.get("control_owner") == "user":
        http_json(
            f"{args.api}/api/v2/browser/sessions/{session_id}/control", "POST", access,
            {"action": "release", "lease_version": int(session.get("control_lease_version") or 0)},
        )
    containers = run(["docker", "ps", "--format", "{{.Names}}"], timeout=60).stdout.split()
    container = str(sandbox.get("container_name") or "")
    if not container and sandbox.get("id"):
        container = (
            f"general-agent-platform-sbx-{sandbox.get('id')}"
            f"-g{sandbox.get('generation')}"
        )
    container_id = ""
    if container and container in containers:
        inspected = run(
            ["docker", "inspect", container, "--format", "{{.Id}}"], timeout=60,
        )
        container_id = inspected.stdout.strip() if inspected.returncode == 0 else ""
    env_text = (ROOT / "docker" / ".env").read_text(encoding="utf-8", errors="replace") \
        if (ROOT / "docker" / ".env").exists() else ""
    image = next(
        (line.split("=", 1)[1].strip() for line in env_text.splitlines()
         if line.startswith("COMPUTER_IMAGE=")), "",
    )
    report["preflight"] = {
        "health": health.get("status"),
        "sandbox": {
            "id": sandbox.get("id"), "generation": sandbox.get("generation"),
            "observed_state": sandbox.get("observed_state"),
        },
        "container": container,
        "container_id": container_id,
        "container_running": container in containers,
        "no_legacy_browser_service": not any("browser-service" in name for name in containers),
        "session_id": session_id,
        "session_status": session.get("status"),
        "session_mode": session.get("mode"),
        "computer_image": image,
    }
    preflight_ok = (
        health.get("status") == "ok"
        and sandbox.get("observed_state") == "ready"
        and container in containers
        and report["preflight"]["no_legacy_browser_service"]
        and session.get("status") in ("ready", "agent_running", "user_takeover")
    )
    if not preflight_ok:
        add_step("preflight", "FAIL", {"detail": report["preflight"]})
        report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        report["duration_s"] = round(time.time() - started, 1)
        report["failures"] = failures
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8",
        )
        raise SystemExit(1)
    add_step("preflight", "PASS", {"detail": report["preflight"]})

    generated: dict[str, Path] = {}

    def probe(name: str, script: str, cli: list[str], out_name: str,
              timeout: float, check) -> None:
        out = EVIDENCE / out_name
        cmd = [sys.executable, str(E2E / script), *cli, "--output", str(out)]
        proc = run(cmd, timeout=timeout)
        data = load(out)
        ok = proc.returncode == 0 and bool(check(data))
        generated[name] = out
        add_step(name, "PASS" if ok else "FAIL", {
            "command": " ".join(cmd),
            "returncode": proc.returncode,
            "report": str(out),
            "check": check(data) if data else None,
            "stderr": proc.stderr.strip()[-400:] if proc.returncode else "",
        })

    # ── 静态架构门禁 ─────────────────────────────────────────────────────
    if "static" not in skip:
        out = EVIDENCE / "static-architecture-gate.json"
        cmd = [sys.executable, str(E2E / "static_architecture_gate.py"), "--output", str(out)]
        proc = run(cmd, timeout=300)
        data = load(out)
        add_step("static", "PASS" if proc.returncode == 0
                 and data.get("status") == "PASS" else "FAIL", {
                     "command": " ".join(cmd), "returncode": proc.returncode,
                     "report": str(out),
                     "checks": {key: data.get(key) for key in ("passed", "failed", "status")},
                 })

    # ── E09 网络边界对抗（Shell 直连 / Egress / DNS Rebinding）──────────────
    if "network" not in skip:
        out = EVIDENCE / "acceptance-e09.json"
        cmd = [sys.executable, str(E2E / "network_boundary_probe.py"),
               "--container", container, "--output", str(out)]
        proc = run(cmd, timeout=300)
        data = load(out)
        add_step("network", "PASS" if proc.returncode == 0
                 and data.get("status") == "PASS" else "FAIL", {
                     "command": " ".join(cmd), "returncode": proc.returncode,
                     "report": str(out),
                     "assertions": data.get("assertions"),
                     "stderr": proc.stderr.strip()[-400:] if proc.returncode else "",
                 })

    # ── 画面流：动态页 ───────────────────────────────────────────────────
    base = f"http://127.0.0.1:{args.service_port}"
    if "dynamic" not in skip:
        nav = navigate(session_id, f"{base}/dynamic.html", args.backend_container)
        probe("dynamic", "frontend_stream_probe.py", [
            "--base", args.base, "--api", args.api, "--conversation", str(args.conversation),
            "--dynamic-seconds", str(args.dynamic_seconds),
            "--first-frame-samples", str(args.first_frame_samples),
            "--click-samples", "0", "--skip-weak",
        ], "acceptance-dynamic.json", 420, lambda data: (
            float((data.get("dynamic") or {}).get("fps") or 0) >= 20
            and float((data.get("first_frame_samples_ms") or {}).get("p95") or 9999) <= 1000
        ))
        report["steps"][-1]["navigate"] = nav

    # ── 画面流：点击页（点击→绘制的因果测量）──────────────────────────────
    if "click" not in skip:
        nav = navigate(session_id, f"{base}/clickcount.html", args.backend_container)
        probe("click", "frontend_stream_probe.py", [
            "--base", args.base, "--api", args.api, "--conversation", str(args.conversation),
            "--skip-dynamic", "--click-samples", str(args.click_samples), "--skip-weak",
        ], "acceptance-click.json", 360, lambda data: (
            (data.get("click_to_paint") or {}).get("missing") == 0
            and float(((data.get("click_to_paint") or {}).get("ms") or {}).get("p95") or 9999) <= 250
        ))
        report["steps"][-1]["navigate"] = nav

    # ── 画面流：滚动（动态内容 + 滚动，任务书 SLO 要求）────────────────────
    if "scroll" not in skip:
        nav = navigate(session_id, f"{base}/scroll.html", args.backend_container)
        probe("scroll", "frontend_stream_probe.py", [
            "--base", args.base, "--api", args.api, "--conversation", str(args.conversation),
            "--skip-dynamic", "--click-samples", "0", "--skip-weak",
            "--scroll-steps", "20", "--scroll-delta", "600",
        ], "acceptance-scroll.json", 300, lambda data: (
            int((data.get("scroll") or {}).get("frames") or 0)
            >= int((data.get("scroll") or {}).get("steps") or 9999)
            and float(((data.get("scroll") or {}).get("frame_age_ms") or {}).get("p95") or 9999)
            <= 450
        ))
        report["steps"][-1]["navigate"] = nav

    # ── 终端交互 ─────────────────────────────────────────────────────────
    if "terminal" not in skip:
        probe("terminal", "terminal_stream_probe.py", [
            "--base", args.base, "--api", args.api, "--conversation", str(args.conversation),
            "--samples", str(args.terminal_samples),
        ], "acceptance-terminal.json", 420, lambda data: (
            float(((data.get("input_to_output_ms") or {}).get("p95")) or 9999) <= 150
            and int(data.get("missing") or 0) == 0
        ))

    # ── 文件面板（终端写入 → UI/API 可见）───────────────────────────────
    if "file" not in skip:
        probe("file", "terminal_file_panel_probe.py", [
            "--base", args.base, "--api", args.api, "--conversation", str(args.conversation),
            "--project", str(args.project),
        ], "acceptance-file-panel.json", 300, lambda data: data.get("status") == "PASS")

    # ── 用户接管 / 交还 ──────────────────────────────────────────────────
    if "takeover" not in skip:
        probe("takeover", "browser_takeover_probe.py", [
            "--base", args.base, "--api", args.api, "--conversation", str(args.conversation),
        ], "acceptance-takeover.json", 300, lambda data: (
            data.get("owner_after_click") == "user"
            and data.get("owner_after_release") == "none"
        ))

    # 恢复动态页，避免后续观察停留在点击页
    try:
        report["restore_navigation"] = navigate(
            session_id, f"{base}/dynamic.html", args.backend_container,
        )
    except Exception as exc:  # noqa: BLE001 恢复失败不掩盖前面的通过证据
        report["restore_navigation"] = {"error": str(exc)[:300]}

    # ── 可选：8 并发准入 ─────────────────────────────────────────────────
    if args.with_concurrency:
        def concurrency_ok(data: dict[str, Any]) -> bool:
            assertions = data.get("assertions") or {}
            provision = data.get("provision") or []
            ready = int(assertions.get("ready") or 0)
            rejected = sum(
                1 for row in provision
                if row.get("http") == "error" and "429" in str(row.get("error") or "")
            )
            return (
                ready >= 4
                and bool(assertions.get("unique_sandbox_ids"))
                and bool(assertions.get("no_orphan_containers"))
                and ready + rejected >= len(provision)
            )

        probe("concurrency", "computer_concurrency_probe.py", ["--count", "8"],
              "acceptance-concurrency-8.json", 1200, concurrency_ok)

    # ── 可选：真实 TCP 限速弱网（动态帧率 + 点击延迟分开测）──────────────
    if args.with_weak_net:
        proxy = subprocess.Popen(
            [sys.executable, str(ROOT / "backend" / "scripts" / "tcp_proxy_perf.py"),
             "--listen", "127.0.0.1:8088", "--target", "127.0.0.1:80",
             "--delay-ms", str(args.weak_net_delay_ms),
             "--rate-kbps", str(args.weak_net_kbps)],
            cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            time.sleep(2)
            navigate(session_id, f"{base}/dynamic.html", args.backend_container)
            probe("weak_net_dynamic", "frontend_stream_probe.py", [
                "--base", "http://127.0.0.1:8088", "--api", "http://127.0.0.1:8088",
                "--conversation", str(args.conversation),
                "--dynamic-seconds", str(args.dynamic_seconds),
                "--click-samples", "0", "--skip-weak",
            ], "acceptance-weak-net-dynamic.json", 480,
                lambda data: float((data.get("dynamic") or {}).get("fps") or 0) >= 10)
            navigate(session_id, f"{base}/clickcount.html", args.backend_container)
            probe("weak_net_click", "frontend_stream_probe.py", [
                "--base", "http://127.0.0.1:8088", "--api", "http://127.0.0.1:8088",
                "--conversation", str(args.conversation),
                "--skip-dynamic", "--click-samples", str(args.click_samples),
                "--skip-weak",
            ], "acceptance-weak-net-click.json", 480,
                lambda data: (
                    (data.get("click_to_paint") or {}).get("missing") == 0
                    and float(((data.get("click_to_paint") or {}).get("ms") or {})
                              .get("p95") or 9999) <= 450
                ))
            for step in report["steps"]:
                if step["name"].startswith("weak_net"):
                    step["conditions"] = {
                        "bandwidth_mbps": args.weak_net_kbps / 1000,
                        "rtt_ms": args.weak_net_delay_ms * 2,
                        "path": "真实 TCP 代理（127.0.0.1:8088 → :80）",
                    }
        finally:
            proxy.terminate()
            try:
                proxy.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proxy.kill()
            try:
                navigate(session_id, f"{base}/dynamic.html", args.backend_container)
            except Exception:  # noqa: BLE001 恢复导航失败不影响弱网证据
                pass

    # ── 可选：E10 Runner 停止/恢复（必须最后执行）────────────────────────
    if args.with_runner_failure:
        probe("runner_failure", "runner_failure_probe.py", [
            "--api", args.api, "--username", args.username,
            "--password", args.password,
            "--conversation", str(args.conversation), "--session", session_id,
            "--workspace", str(args.workspace), "--project", str(args.project),
            "--service-port", str(args.service_port),
            "--backend-container", args.backend_container,
        ], "acceptance-e10.json", 600, lambda data: (
            data.get("status") == "PASS"
            and (data.get("assertions") or {}).get("runner_stopped_structured_error") is True
            and (data.get("assertions") or {}).get("same_session_recovered") is True
        ))

    report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    report["duration_s"] = round(time.time() - started, 1)
    report["failures"] = failures
    report["evidence"] = {name: str(path) for name, path in generated.items()}
    report["status"] = "PASS" if not failures else "FAIL"
    text = json.dumps(report, ensure_ascii=False, indent=2)
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.output).write_text(text, encoding="utf-8")
    print(json.dumps({
        "status": report["status"],
        "steps": [{item["name"]: item["status"]} for item in report["steps"]],
        "failures": failures,
        "report": str(Path(args.output)),
    }, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report["status"] == "PASS" else 1)


if __name__ == "__main__":
    main()
