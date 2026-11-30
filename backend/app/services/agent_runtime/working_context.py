"""平台级结构化 Working Context（任务书 §6）。

Checkpoint 恢复的是执行状态，不一定恢复模型对任务的理解。本模块把长任务
上下文拆成固定结构并持久化到 Run summary：

- Goal / Constraints：原始目标与不可变约束（永不压缩掉）；
- Plan：当前计划与完成状态；
- Verified Facts：已核验事实及证据引用；
- Decisions：关键决策/轮次结论；
- Progress：已完成工作与资源消耗；
- Failures：失败尝试与未通过验收项；
- Next Actions：下一步与优先级；
- Artifacts：产物路径与校验信息。

每次重建递增 ``version`` 并记录与上一版的摘要差异，历史过程只保留可回溯引用，
不把完整会话再塞回模型上下文。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Iterable, List, Mapping, Sequence

SCHEMA_VERSION = 1
_MAX_ITEMS = 16


def _clip(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


def _dicts(items: Iterable[Any], *, fields: Mapping[str, int], limit: int = _MAX_ITEMS) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for item in items:
        if isinstance(item, Mapping):
            entry: Dict[str, str] = {}
            for key, size in fields.items():
                value = item.get(key)
                if value in (None, "", [], {}):
                    continue
                if isinstance(value, (list, tuple)):
                    entry[key] = "、".join(str(part) for part in value[:6])[:size]
                else:
                    entry[key] = _clip(value, size)
        else:
            entry = {"text": _clip(item, next(iter(fields.values())))}
        if entry and entry not in out:
            out.append(entry)
        if len(out) >= limit:
            break
    return out


def _strings(items: Iterable[Any], limit: int = _MAX_ITEMS, size: int = 300) -> List[str]:
    out: List[str] = []
    for item in items:
        text = _clip(item, size)
        if text and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def _canonical(data: Dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, default=str)


def digest_of(data: Dict[str, Any]) -> str:
    payload = {
        key: value for key, value in data.items()
        if key not in {"version", "digest", "previous_digest", "changes"}
    }
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def diff_context(previous: Dict[str, Any] | None, current: Dict[str, Any]) -> List[str]:
    """压缩前后摘要差异（只描述结构性变化，不复制全文）。"""
    if not previous:
        return ["首次生成结构化工作上下文"]
    changes: List[str] = []
    if str(previous.get("goal") or "") != str(current.get("goal") or ""):
        changes.append("目标文本发生变化")
    for key, label in (
        ("plan", "计划项"), ("verified_facts", "已核验事实"),
        ("decisions", "关键决策"), ("artifacts", "产物"),
    ):
        before = len(previous.get(key) or [])
        after = len(current.get(key) or [])
        if before != after:
            changes.append(f"{label} {before}→{after}")
    previous_actions = {str(item) for item in previous.get("next_actions") or []}
    current_actions = {str(item) for item in current.get("next_actions") or []}
    if current_actions - previous_actions:
        changes.append(f"新增待办 {len(current_actions - previous_actions)} 项")
    if previous_actions - current_actions:
        changes.append(f"完成/移除待办 {len(previous_actions - current_actions)} 项")
    before_failures = len(previous.get("failures") or [])
    after_failures = len(current.get("failures") or [])
    if before_failures != after_failures:
        changes.append(f"失败/缺口 {before_failures}→{after_failures}")
    return changes[:12] or ["结构未变化，仅更新版本"]


def build_context(
    *,
    goal: str,
    constraints: Sequence[Any] = (),
    plan: Sequence[Any] = (),
    verified_facts: Sequence[Any] = (),
    decisions: Sequence[Any] = (),
    progress: Dict[str, Any] | None = None,
    failures: Sequence[Any] = (),
    next_actions: Sequence[Any] = (),
    artifacts: Sequence[Any] = (),
    previous: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    context: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "goal": _clip(goal, 2000),
        "constraints": _strings(constraints),
        "plan": _dicts(plan, fields={"content": 300, "status": 40}),
        "verified_facts": _dicts(
            verified_facts,
            fields={"claim_id": 40, "statement": 400, "status": 40,
                    "evidence_refs": 240},
        ),
        "decisions": _dicts(
            decisions, fields={"iteration": 20, "status": 40, "reason": 300},
        ),
        "progress": dict(progress or {}),
        "failures": _strings(failures),
        "next_actions": _strings(next_actions),
        "artifacts": _dicts(
            artifacts, fields={"path": 400, "sha256": 64, "download_url": 400},
        ),
    }
    previous = previous if isinstance(previous, dict) else None
    context["version"] = int(previous.get("version") or 0) + 1 if previous else 1
    context["previous_digest"] = str(previous.get("digest") or "") if previous else ""
    context["changes"] = diff_context(previous, context)
    context["digest"] = digest_of(context)
    return context


def render_context(context: Dict[str, Any] | None, *, max_chars: int = 6000) -> str:
    """把结构化上下文渲染为可注入模型的文本块（顺序固定）。"""
    if not isinstance(context, dict) or not context.get("goal"):
        return ""
    lines = [
        f"（Working Context v{context.get('version', 1)}，"
        f"schema {context.get('schema_version', SCHEMA_VERSION)}）",
    ]
    if changes := context.get("changes"):
        lines.append("压缩差异：" + "；".join(str(item) for item in changes[:8]))

    lines.append("### Goal（原始目标与不可变约束）")
    lines.append(f"- 目标：{context.get('goal')}")
    for item in context.get("constraints") or []:
        lines.append(f"- 约束：{item}")

    plan = context.get("plan") or []
    if plan:
        lines.append("### Plan（当前计划与状态）")
        for item in plan:
            lines.append(f"- {item.get('content')}（{item.get('status') or 'pending'}）")

    facts = context.get("verified_facts") or []
    if facts:
        lines.append("### Verified Facts（已核验事实及证据）")
        for item in facts:
            suffix = f"；证据 {item.get('evidence_refs')}" if item.get("evidence_refs") else ""
            lines.append(f"- [{item.get('status') or 'unknown'}] {item.get('statement')}{suffix}")

    decisions = context.get("decisions") or []
    if decisions:
        lines.append("### Decisions（关键决策/轮次结论）")
        for item in decisions:
            lines.append(
                f"- 第 {item.get('iteration') or '?'} 轮 {item.get('status') or ''}："
                f"{item.get('reason') or ''}"
            )

    progress = context.get("progress") or {}
    if progress:
        lines.append("### Progress（已完成工作与资源消耗）")
        for key, label in (
            ("tool_calls", "工具调用"), ("model_calls", "模型调用"),
            ("tokens", "Token"), ("elapsed_seconds", "耗时(秒)"),
            ("completed", "已完成"), ("running", "进行中"),
            ("files", "已写入文件"), ("commands", "已执行命令"),
        ):
            value = progress.get(key)
            if value in (None, "", [], {}):
                continue
            rendered = "；".join(str(item) for item in value[:8]) if isinstance(value, list) else value
            lines.append(f"- {label}：{rendered}")

    failures = context.get("failures") or []
    if failures:
        lines.append("### Failures（失败尝试与未通过项，避免重复）")
        lines.extend(f"- {item}" for item in failures)

    actions = context.get("next_actions") or []
    if actions:
        lines.append("### Next Actions（下一步与优先级）")
        lines.extend(f"- {item}" for item in actions)

    artifacts = context.get("artifacts") or []
    if artifacts:
        lines.append("### Artifacts（产物与校验）")
        for item in artifacts:
            digest = item.get("sha256") or ""
            lines.append(
                f"- {item.get('path')}"
                + (f"（sha256 {digest[:12]}…）" if digest else "")
            )
    return "\n".join(lines)[:max_chars]
