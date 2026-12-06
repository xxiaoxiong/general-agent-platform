"""长稳期间周期采集容器资源（任务书 §12.2：无会话失控和明显内存泄漏）。

用于对已在运行的 Computer 容器做外部旁路采样，输出 JSONL（每行一个样本）：

```bash
python -m scripts.computer_resource_sampler \
  --container gap-perf-123 --interval-seconds 300 --duration-seconds 7200 \
  --out ../docs/computer-runtime/perf-2h-resources.jsonl
```

``docker stats --no-stream`` 为瞬时采样；采样本身不修改容器状态。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

from scripts import computer_poc as poc


def _sample(container: str) -> dict:
    raw = poc.sample_resources(container)
    memory = str(raw.get("memory_usage") or "").split("/")[0].strip()
    memory_mib = 0.0
    if memory.endswith("MiB"):
        memory_mib = float(memory[:-3] or 0)
    elif memory.endswith("GiB"):
        memory_mib = float(memory[:-3] or 0) * 1024.0
    return {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cpu_percent": float(str(raw.get("cpu_percent") or "0").rstrip("%") or 0),
        "memory_mib": round(memory_mib, 1),
        "pids": int(str(raw.get("pids") or 0) or 0),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--container", required=True)
    parser.add_argument("--interval-seconds", type=float, default=300.0)
    parser.add_argument("--duration-seconds", type=float, default=7200.0)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    started = time.monotonic()
    with open(args.out, "w", encoding="utf-8") as handle:
        while time.monotonic() - started < args.duration_seconds:
            sample = _sample(args.container)
            handle.write(json.dumps(sample, ensure_ascii=False) + "\n")
            handle.flush()
            time.sleep(max(1.0, args.interval_seconds))
    return 0


if __name__ == "__main__":
    sys.exit(main())
