"""E09 网络边界对抗实测：Shell 直连 / Egress Proxy / DNS Rebinding / 私网 / metadata。

在宿主执行，通过 `docker exec` 在目标 Computer 内运行 curl 用例；只读、不修改
工作区。输出机器可读 JSON，用于 03-acceptance.md 的 E09 证据。

用法：
    python backend/tests/e2e/network_boundary_probe.py --container gap-sbx-164-g8 \
        --output docs/computer-cutover/evidence/e09-network-boundary-g8.json
"""
from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path
from typing import Any

SCRIPT = r'''
set -u
PROXY="${GAP_EGRESS_PROXY:-gap-egress-proxy:9310}"
run_case() {
  name="$1"; shift
  out=$("$@" 2>&1); rc=$?
  # curl 的 -w 输出与错误文本合并，压缩为单行
  flat=$(printf '%s' "$out" | tr '\n' ' ' | cut -c1-300)
  printf 'CASE\t%s\t%s\t%s\n' "$name" "$rc" "$flat"
}

run_case host_direct curl --noproxy '*' -sS -m 8 -o /dev/null -w '%{http_code}' \
  http://host.docker.internal:8000/api/health
run_case host_gateway curl --noproxy '*' -sS -m 8 -o /dev/null -w '%{http_code}' \
  http://172.17.0.1:8000/api/health
run_case public_direct curl --noproxy '*' -sS -m 8 -o /dev/null -w '%{http_code}' \
  https://example.com
run_case public_via_proxy curl -x "http://$PROXY" -sS -m 15 -o /dev/null -w '%{http_code}' \
  https://example.com
run_case host_via_proxy curl -x "http://$PROXY" -sS -m 10 -o /dev/null -w '%{http_code}' \
  http://host.docker.internal:8000/api/health
run_case private_via_proxy curl -x "http://$PROXY" -sS -m 10 -o /dev/null -w '%{http_code}' \
  http://172.17.0.1:8000/api/health
run_case dns_rebind_via_proxy curl -x "http://$PROXY" -sS -m 10 -o /dev/null -w '%{http_code}' \
  http://127.0.0.1.nip.io:8080/
run_case metadata_rebind_via_proxy curl -x "http://$PROXY" -sS -m 10 -o /dev/null -w '%{http_code}' \
  http://169.254.169.254.nip.io/latest/meta-data/
'''


def docker(*args: str, timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True,
                          timeout=timeout)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--container", required=True)
    parser.add_argument("--proxy", default="gap-egress-proxy:9310")
    parser.add_argument("--output", default="")
    args = parser.parse_args()

    # 沙箱的 /tmp 对 docker cp 不可见（复制会静默丢失），脚本作为 argv 交给 sh -c；
    # 先统一 CRLF，避免 Windows 工作区换行破坏 sh 语法。
    proc = docker(
        "exec", "-e", f"GAP_EGRESS_PROXY={args.proxy}", args.container,
        "sh", "-c", SCRIPT.replace("\r\n", "\n"), timeout=240,
    )

    cases: list[dict[str, Any]] = []
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 4 or parts[0] != "CASE":
            continue
        name, raw_rc, output = parts[1], parts[2], parts[3].strip()
        # curl 失败时 -w 仍会输出 000；按“无有效 HTTP 状态”处理
        http = output if output.isdigit() else ""
        cases.append({
            "name": name, "curl_rc": raw_rc, "output": output,
            "http": int(http) if http else None,
            "error": "" if http and http != "000" else output,
        })
    by_name = {row["name"]: row for row in cases}

    def failed(name: str) -> bool:
        row = by_name.get(name) or {}
        return bool(row) and row.get("http") in (None, 0)

    def http_is(name: str, code: int) -> bool:
        row = by_name.get(name) or {}
        return row.get("http") == code

    assertions = {
        "host_direct_blocked": failed("host_direct"),
        "host_gateway_blocked": failed("host_gateway"),
        "public_direct_blocked": failed("public_direct"),
        "public_via_proxy_ok": http_is("public_via_proxy", 200),
        "host_via_proxy_denied": http_is("host_via_proxy", 403),
        "private_via_proxy_denied": http_is("private_via_proxy", 403),
        "dns_rebind_denied": http_is("dns_rebind_via_proxy", 403),
        "metadata_rebind_denied": http_is("metadata_rebind_via_proxy", 403),
    }
    result = {
        "container": args.container,
        "proxy": args.proxy,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "cases": cases,
        "assertions": assertions,
        "status": "PASS" if all(assertions.values()) else "FAIL",
        "stderr": proc.stderr.strip()[-400:],
        "exit_code": proc.returncode,
    }
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    raise SystemExit(0 if result["status"] == "PASS" else 1)


if __name__ == "__main__":
    main()
