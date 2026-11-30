# Harness 改造前后对照

- 基线：harness-behavior-before
- 对比：harness-behavior-after
- 口径：只比较两份 JSON 中同名的数值指标；缺失值不参与差值。

| 指标 | 基线 | 对比 | 变化 |
| --- | --- | --- | --- |
| correct | 2 | 6 | +4 |
| expected_failures | 5 | 5 | +0 |
| false_completion_rate | 0.8 | 0.0 | -0.8 |
| false_completions | 4 | 0 | -4 |
| missed_success | 0 | 0 | +0 |
| scenarios | 6 | 6 | +0 |
| success_accuracy | 0.3333 | 1.0 | +0.6667 |
