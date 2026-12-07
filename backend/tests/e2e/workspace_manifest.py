"""E08 工作区文件哈希清单（迁移/换代后项目文件保留的机器可读证据）。

在宿主执行，只读扫描目标 Computer 的 `/workspace`（默认两层），记录文件
SHA-256、大小与关键文件断言；用于证明升级/重建后项目文件未被删除或改写。

用法：
    python backend/tests/e2e/workspace_manifest.py --container gap-sbx-164-g8 \
        --sandbox-id 164 --generation 8 \
        --output docs/computer-cutover/evidence/e08-workspace-manifest-g8.json
"""
from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path
from typing import Any

# 换代过程中必须保留的关键文件与期望值（与 02/03 文档一致）
EXPECTED = {
    "./goal-e11-report.md": "ade02c201cb789bd40bf9393c1115442a52b0aa7f1ab0923ff5e033193197639",
    "./e2e-fixture/data.csv": "b9485148546419a0f6a85e8d708c923557c15d7f3c7d078ef1fa7f7c0f57d5a5",
    "./e2e-webapp/app.py": "5d81f565a15ea2bdf874dfd1b1670fbd744fce6e40417b51909650126120f8c2",
}


def docker(*args: str, timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True,
                          timeout=timeout)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--container", required=True)
    parser.add_argument("--sandbox-id", type=int, default=0)
    parser.add_argument("--generation", type=int, default=0)
    parser.add_argument("--max-depth", type=int, default=2)
    parser.add_argument("--output", default="")
    args = parser.parse_args()

    scan = docker(
        "exec", args.container, "sh", "-c",
        "cd /workspace && find . -maxdepth %d -type f "
        "-not -path './.cache/*' -not -path './browser-profile/*' "
        "-not -path './browser-downloads/*' -exec sha256sum {} + | sort"
        % args.max_depth,
        timeout=240,
    )
    if scan.returncode != 0:
        raise SystemExit(f"扫描失败：{scan.stderr[-400:]}")
    files: list[dict[str, Any]] = []
    for line in scan.stdout.splitlines():
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        digest, path = parts[0].strip(), parts[1].strip()
        relative = path[2:] if path.startswith("./") else path.lstrip("/")
        size_proc = docker("exec", args.container, "stat", "-c", "%s",
                           f"/workspace/{relative}", timeout=60)
        size = int(size_proc.stdout.strip()) if size_proc.returncode == 0 \
            and size_proc.stdout.strip().isdigit() else None
        files.append({"path": path, "sha256": digest, "size": size})
    by_path = {row["path"]: row for row in files}

    once = docker("exec", args.container, "sh", "-c",
                  "wc -l < /workspace/e06-once.txt 2>/dev/null || echo -1",
                  timeout=60)
    once_lines = int(once.stdout.strip() or -1) if once.returncode == 0 else None

    inspect = docker(
        "inspect", args.container, "--format",
        "{{.Config.Image}}|{{.Image}}|{{.State.Status}}", timeout=60,
    )
    image_parts = inspect.stdout.strip().split("|") if inspect.returncode == 0 else []

    assertions: dict[str, Any] = {}
    for path, expected in EXPECTED.items():
        row = by_path.get(path) or {}
        assertions[path] = {
            "present": bool(row),
            "sha256_matches": row.get("sha256") == expected,
            "expected": expected,
            "actual": row.get("sha256"),
        }
    assertions["e06_once_lines"] = once_lines
    assertions["e06_once_single_line"] = once_lines == 1
    status = (
        all(item.get("sha256_matches") for item in assertions.values()
            if isinstance(item, dict))
        and assertions["e06_once_single_line"]
    )
    result = {
        "container": args.container,
        "sandbox_id": args.sandbox_id or None,
        "generation": args.generation or None,
        "container_image": image_parts[0] if image_parts else "",
        "container_image_id": image_parts[1] if len(image_parts) > 1 else "",
        "container_state": image_parts[2] if len(image_parts) > 2 else "",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "scan_root": "/workspace",
        "max_depth": args.max_depth,
        "file_count": len(files),
        "files": files,
        "assertions": assertions,
        "status": "PASS" if status else "FAIL",
    }
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    raise SystemExit(0 if status else 1)


if __name__ == "__main__":
    main()
