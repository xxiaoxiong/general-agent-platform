"""改造前后指标对比脚本：只做确定性差值，不调用模型。"""
from __future__ import annotations

from scripts.harness_compare import compare, flatten, render


def test_flatten_nested_metrics():
    data = {"quality": {"false_completion_rate": 0.2, "checks": {"passed": 3}},
            "p50": 1.5, "label": "x"}
    flat = flatten(data)
    assert flat["quality.false_completion_rate"] == 0.2
    assert flat["quality.checks.passed"] == 3
    assert flat["p50"] == 1.5
    assert "label" not in flat


def test_harness_behavior_benchmark_has_no_false_completions():
    from scripts.harness_behavior_eval import evaluate

    metrics = evaluate()
    assert metrics["scenarios"] == 6
    assert metrics["false_completions"] == 0
    assert metrics["false_completion_rate"] == 0.0
    assert metrics["success_accuracy"] == 1.0
    assert metrics["missed_success"] == 0


def test_compare_reports_delta_and_missing_values():
    rows = compare(
        {"quality": {"false_completion_rate": 0.2}, "old_only": 1},
        {"quality": {"false_completion_rate": 0.1}, "new_only": 2},
    )
    by_metric = {row["metric"]: row for row in rows}
    assert by_metric["quality.false_completion_rate"]["delta"] == -0.1
    assert by_metric["old_only"]["status"] == "before_only"
    assert by_metric["new_only"]["delta"] is None

    text = render(rows)
    assert "false_completion_rate" in text
    assert "缺失" in text
    assert "-0.1" in text
