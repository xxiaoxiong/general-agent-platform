"""Computer 切换静态架构门禁（可一键执行，机器可读）。

用法：
    python backend/tests/e2e/static_architecture_gate.py \
        --output docs/computer-cutover/evidence/static-architecture-gate.json

检查生产代码、Compose、Nginx、环境默认值与 Computer 镜像启动脚本中
是否仍存在旧全局浏览器服务或宿主浏览器回退的有效依赖。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[3]


def read(path: str) -> str:
    file = ROOT / path
    return file.read_text(encoding="utf-8", errors="replace") if file.exists() else ""


def code_lines(text: str) -> list[str]:
    """去掉空行与纯注释行，避免把历史说明误判为有效依赖。"""
    return [
        line for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def check(name: str, ok: bool, evidence: str) -> dict[str, Any]:
    return {"name": name, "status": "PASS" if ok else "FAIL", "evidence": evidence}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="")
    args = parser.parse_args()

    compose = read("docker/docker-compose.yml")
    compose_lines = code_lines(compose)
    nginx = read("frontend/nginx.conf")
    env = read("docker/.env")
    app_files = list((ROOT / "backend/app").rglob("*.py"))
    entrypoint = read("docker/sandbox/computer/entrypoint.py")
    templates = read("backend/app/services/sandbox/templates.py")

    checks: list[dict[str, Any]] = []

    checks.append(check(
        "compose_no_browser_service",
        not any(re.search(r"^\s{2}browser-service\s*:", line) for line in compose_lines),
        "docker/docker-compose.yml 无 browser-service 服务定义",
    ))
    checks.append(check(
        "compose_no_browser_service_env",
        "BROWSER_SERVICE_URL" not in compose and "browser_api:" not in compose
        and "browser_preview:" not in compose,
        "Compose 无 BROWSER_SERVICE_URL / browser_api / browser_preview",
    ))
    checks.append(check(
        "nginx_no_legacy_browser_route",
        "browser-service" not in nginx and "browser_service" not in nginx,
        "frontend/nginx.conf 无旧浏览器服务路由",
    ))

    service_url_hits = [
        str(path.relative_to(ROOT))
        for path in app_files
        if "BROWSER_SERVICE_URL" in path.read_text(encoding="utf-8", errors="replace")
    ]
    checks.append(check(
        "production_code_no_global_browser_url",
        not service_url_hits,
        "backend/app 无 BROWSER_SERVICE_URL 引用" if not service_url_hits
        else f"命中: {', '.join(service_url_hits[:5])}",
    ))

    fallback = read("backend/app/services/browser/browser_client.py")
    checks.append(check(
        "browser_client_no_legacy_fallback",
        "BROWSER_SERVICE_URL" not in fallback and "不再回落到全局 browser-service" in fallback,
        "browser_client 只经 Runner Gateway，不含全局服务回退",
    ))

    manager = read("backend/app/browser_service/manager.py")
    checks.append(check(
        "backend_host_chromium_fallback_removed",
        "拒绝回退到 Backend 本机启动浏览器" in manager
        and "subprocess.Popen" not in manager,
        "browser_service 未配置 CDP 时明确拒绝，不在 Backend 宿主启动 Chromium",
    ))

    checks.append(check(
        "computer_runtime_default_on",
        re.search(r"^COMPUTER_RUNTIME_ENABLED=true$", env, re.M) is not None,
        "docker/.env COMPUTER_RUNTIME_ENABLED=true",
    ))
    checks.append(check(
        "default_template_not_workspace_basic",
        re.search(r"^SANDBOX_RUNTIME_TEMPLATE=computer-browser$", env, re.M) is not None,
        "docker/.env SANDBOX_RUNTIME_TEMPLATE=computer-browser",
    ))
    checks.append(check(
        "image_digest_pinned",
        re.search(r"^COMPUTER_IMAGE=.*@sha256:[0-9a-f]{64}$", env, re.M) is not None
        and re.search(r"^COMPUTER_REQUIRE_IMAGE_DIGEST=true$", env, re.M) is not None,
        "COMPUTER_IMAGE 使用 @sha256 且 REQUIRE_IMAGE_DIGEST=true",
    ))
    checks.append(check(
        "chromium_sandbox_enabled",
        re.search(r"^COMPUTER_BROWSER_NO_SANDBOX=false$", env, re.M) is not None,
        "COMPUTER_BROWSER_NO_SANDBOX=false",
    ))
    checks.append(check(
        "entrypoint_no_no_sandbox_flag",
        "--no-sandbox" not in entrypoint,
        "docker/sandbox/computer/entrypoint.py 不含 --no-sandbox",
    ))
    checks.append(check(
        "workspace_basic_disabled",
        'TEMPLATE_BASIC = "workspace-basic"' in templates
        and re.search(r'"name": TEMPLATE_BASIC,[\s\S]{0,800}?"enabled": False', templates)
        is not None,
        "workspace-basic 模板播种为 enabled=false",
    ))

    # 工具注册与 API 入口（任务书：不仅检查文件删除，还要检查注册链）
    browser_tools = read("backend/app/services/tools/browser_tools.py")
    tools_init = read("backend/app/services/tools/__init__.py")
    required_tools = (
        "browser_open", "browser_snapshot", "browser_click", "browser_download",
        "browser_upload", "browser_tabs",
    )
    checks.append(check(
        "browser_tools_registered",
        all(f'"{name}"' in browser_tools for name in required_tools)
        and "BROWSER_TOOLS: List[Dict[str, Any]] = browser_tools.TOOLS" in tools_init
        and "BROWSER_TOOL_NAMES = browser_tools.BROWSER_TOOL_NAMES" in tools_init
        and "**browser_tools.HANDLERS" in tools_init,
        "browser_* 工具仍注册在 services/tools 并由 HANDLERS 执行",
    ))
    checks.append(check(
        "browser_tools_computer_backed",
        "from app.services.browser import session_service" in browser_tools
        and "BROWSER_SERVICE_URL" not in browser_tools
        and "import playwright" not in browser_tools,
        "browser_tools 只经 Browser Session Service，不直连 Playwright/旧服务",
    ))
    browser_api = read("backend/app/api/browser/__init__.py")
    checks.append(check(
        "browser_api_computer_backed",
        "browser_client" in browser_api and "BROWSER_SERVICE_URL" not in browser_api,
        "api/browser 入口经 Computer Browser Client，无旧服务依赖",
    ))
    sandbox_browser_api = read("backend/app/api/sandbox/browser.py")
    sandbox_browser_service = read("backend/app/services/sandbox/browser.py")
    checks.append(check(
        "sandbox_browser_api_computer_backed",
        "browser as browser_service" in sandbox_browser_api
        and "BROWSER_SERVICE_URL" not in sandbox_browser_api
        and "computer_upstream" in sandbox_browser_service
        and "Runner Gateway" in sandbox_browser_service
        and "BROWSER_SERVICE_URL" not in sandbox_browser_service,
        "api/sandbox/browser 项目预览入口经 Runner Gateway Computer 浏览器",
    ))

    services: list[str] = []
    compose_ok = True
    try:
        proc = subprocess.run(
            ["docker", "compose", "--env-file", "docker/.env", "-f",
             "docker/docker-compose.yml", "config", "--services"],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        services = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        compose_ok = proc.returncode == 0 and "browser-service" not in services
    except Exception as exc:  # noqa: BLE001
        services = [f"docker compose 不可用: {exc}"]
        compose_ok = False
    checks.append(check(
        "compose_render_has_no_browser_service",
        compose_ok,
        f"services={','.join(services)}",
    ))

    result = {
        "root": str(ROOT),
        "checks": checks,
        "passed": sum(1 for item in checks if item["status"] == "PASS"),
        "failed": sum(1 for item in checks if item["status"] == "FAIL"),
    }
    result["status"] = "PASS" if result["failed"] == 0 else "FAIL"
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.output:
        path = ROOT / args.output
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    raise SystemExit(0 if result["status"] == "PASS" else 1)


if __name__ == "__main__":
    main()
