"""改造前后同条件评测对比（任务书 §9.3）。

读取两份由确定性评测脚本生成的 JSON 指标（例如
``scripts/goal_research_eval.py --json`` 或 EvaluationRun.aggregate），
逐个数值指标计算差值，输出 Markdown 对照表。不调用模型、不写业务数据。

使用：
    python -m scripts.harness_compare --before before.json --after after.json \
        --report docs/harness-compare.md
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, Iterable, Tuple

_NUMERIC = (int, float)


def flatten(value: Any, prefix: str = "") -> Dict[str, Any]:
    """把嵌套指标展平为点分路径；只保留可比较的标量。"""
    out: Dict[str, Any] = {}
    if isinstance(value, dict):
        for key, item in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            out.update(flatten(item, path))
    elif isinstance(value, list):
        # 列表中数值按位置独立比较（如分层指标）
        for index, item in enumerate(value):
            path = f"{prefix}[{index}]"
            out.update(flatten(item, path))
    elif isinstance(value, _NUMERIC) and not isinstance(value, bool):
        out[prefix] = value
    return out


def compare(before: Dict[str, Any], after: Dict[str, Any]) -> list[Dict[str, Any]]:
    """逐指标比较；缺失值明确标记，不把缺失当成提升。"""
    left = flatten(before)
    right = flatten(after)
    rows: list[Dict[str, Any]] = []
    for key in sorted(set(left) | set(right)):
        before_value = left.get(key)
        after_value = right.get(key)
        delta = None
        if isinstance(before_value, _NUMERIC) and isinstance(after_value, _NUMERIC):
            delta = round(float(after_value) - float(before_value), 6)
        rows.append({
            "metric": key,
            "before": before_value,
            "after": after_value,
            "delta": delta,
            "status": (
                "both" if before_value is not None and after_value is not None
                else "before_only" if before_value is not None
                else "after_only"
            ),
        })
    return rows


def render(rows: Iterable[Dict[str, Any]], *, before_name: str = "before",
           after_name: str = "after") -> str:
    lines = [
        "# Harness 改造前后对照",
        "",
        f"- 基线：{before_name}",
        f"- 对比：{after_name}",
        "- 口径：只比较两份 JSON 中同名的数值指标；缺失值不参与差值。",
        "",
        "| 指标 | 基线 | 对比 | 变化 |",
        "| --- | --- | --- | --- |",
    ]
    for row in rows:
        before = "缺失" if row["before"] is None else row["before"]
        after = "缺失" if row["after"] is None else row["after"]
        delta = "—" if row["delta"] is None else f"{row['delta']:+g}"
        lines.append(f"| {row['metric']} | {before} | {after} | {delta} |")
    return "\n".join(lines)


def _load(path: str) -> Tuple[str, Dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"指标文件必须是 JSON 对象：{path}")
    return Path(path).stem, data


def main() -> int:
    parser = argparse.ArgumentParser(description="Harness 改造前后同条件指标对比")
    parser.add_argument("--before", required=True, help="改造前 JSON 指标")
    parser.add_argument("--after", required=True, help="改造后 JSON 指标")
    parser.add_argument("--report", default="", help="Markdown 对照报告输出路径")
    args = parser.parse_args()

    before_name, before = _load(args.before)
    after_name, after = _load(args.after)
    text = render(compare(before, after), before_name=before_name, after_name=after_name)
    print(text)
    if args.report:
        path = Path(args.report)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")
        print(f"对照报告已写入 {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
