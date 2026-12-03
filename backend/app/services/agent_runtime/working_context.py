"""平台级结构化 Working Context（任务书 §5.2）。

Checkpoint 恢复的是执行状态，不一定恢复模型对任务的理解。本模块把长任务
上下文拆成固定结构并持久化到 Run summary：

- Goal / Constraints / Acceptance Criteria：原始目标与不可变约束（永不压缩掉）；
- Plan：当前计划与完成状态（稳定 ID + 证据引用）；
- Verified Facts：已核验事实及证据引用；
- Decisions：关键决策/轮次结论（可标记替代关系）；
- Progress：已完成工作与资源消耗；
- Failures / Blockers：失败尝试、未通过项与阻塞；
- Pending Side Effects：结果未知、必须先核对的外部副作用；
- Next Actions：下一步与优先级；
- Artifacts：产物路径与校验信息；
- Source Watermarks：各权威来源的水位，用于恢复时判断快照是否过期。

Schema v2 起所有条目具备稳定 ID，``diff_context`` 按 ID / 内容 Hash 比较
新增、删除、状态变化与内容变化，不再只比较列表数量。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Sequence

SCHEMA_VERSION = 2
_MAX_ITEMS = 24


def _clip(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


def _stable_id(prefix: str, *parts: Any) -> str:
    digest = hashlib.sha1(
        "|".join(str(part or "") for part in parts).encode("utf-8")
    ).hexdigest()[:16]
    return f"{prefix}-{digest}"


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _strings(items: Iterable[Any], limit: int = _MAX_ITEMS, size: int = 300) -> List[str]:
    out: List[str] = []
    for item in items or []:
        text = _clip(item, size)
        if text and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def _items(
    items: Iterable[Any],
    *,
    fields: Mapping[str, int],
    prefix: str,
    id_keys: Sequence[str],
    limit: int = _MAX_ITEMS,
) -> List[Dict[str, Any]]:
    """规范化条目：计算稳定 ID，保留证据引用等结构化字段。"""
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for item in items or []:
        if isinstance(item, Mapping):
            entry: Dict[str, Any] = {}
            for key, size in fields.items():
                value = item.get(key)
                if value in (None, "", [], {}):
                    continue
                if isinstance(value, (list, tuple)):
                    entry[key] = [_clip(part, size) for part in list(value)[:8] if str(part).strip()]
                else:
                    entry[key] = _clip(value, size)
            identity_parts = [str(item.get(key) or "") for key in id_keys]
            if not any(identity_parts):
                identity_parts = [entry.get("content") or entry.get("text") or ""]
            entry["id"] = _clip(item.get("id"), 80) or _stable_id(prefix, *identity_parts)
        else:
            text = _clip(item, max(fields.values()))
            if not text:
                continue
            entry = {"id": _stable_id(prefix, text), "content": text}
        key = entry.get("id") or _canonical(entry)
        if key in seen:
            continue
        seen.add(key)
        if len(entry) > 1:
            out.append(entry)
        if len(out) >= limit:
            break
    return out


def _canonical(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, default=str)


def digest_of(data: Dict[str, Any]) -> str:
    payload = {
        key: value for key, value in data.items()
        if key not in {
            "version", "digest", "previous_digest", "changes", "updated_at",
            "source_watermarks",
        }
    }
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def _index_by_id(items: Any) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for item in items or []:
        if isinstance(item, Mapping):
            key = str(item.get("id") or item.get("path") or item.get("content") or _canonical(item))
            out[key] = dict(item)
        else:
            key = _clip(item, 300)
            out[key] = {"content": key}
    return out


def _semantic_change(
    previous: Any, current: Any,
) -> List[str]:
    """按稳定 ID 比较条目集合：新增 / 删除 / 状态变化 / 内容变化。"""
    before = _index_by_id(previous)
    after = _index_by_id(current)
    added = [key for key in after.keys() - before.keys()]
    removed = [key for key in before.keys() - after.keys()]
    status_changed = 0
    content_changed = 0
    for key in before.keys() & after.keys():
        left, right = before[key], after[key]
        left_status = left.get("status")
        right_status = right.get("status")
        if left_status != right_status:
            status_changed += 1
            continue
        left_body = {k: v for k, v in left.items() if k not in {"id", "status", "evidence_refs", "download_url"}}
        right_body = {k: v for k, v in right.items() if k not in {"id", "status", "evidence_refs", "download_url"}}
        if _canonical(left_body) != _canonical(right_body):
            content_changed += 1
    changes: List[str] = []
    if added:
        changes.append(f"新增 {len(added)} 项")
    if removed:
        changes.append(f"移除 {len(removed)} 项")
    if status_changed:
        changes.append(f"状态变化 {status_changed} 项")
    if content_changed:
        changes.append(f"内容变化 {content_changed} 项")
    return changes


def _string_changes(previous: Any, current: Any) -> str:
    """字符串列表的语义变化（集合比较，避免只比较数量）。"""
    before = {str(item) for item in previous or [] if str(item).strip()}
    after = {str(item) for item in current or [] if str(item).strip()}
    added = len(after - before)
    removed = len(before - after)
    parts: List[str] = []
    if added:
        parts.append(f"新增 {added} 项")
    if removed:
        parts.append(f"移除 {removed} 项")
    return "，".join(parts)


def diff_context(previous: Dict[str, Any] | None, current: Dict[str, Any]) -> List[str]:
    """压缩前后摘要差异（按稳定 ID / 内容 Hash，不复制全文）。"""
    if not previous:
        return ["首次生成结构化工作上下文"]
    changes: List[str] = []
    if str(previous.get("goal") or "") != str(current.get("goal") or ""):
        changes.append("目标文本发生变化")
    for key, label in (
        ("constraints", "约束"),
        ("acceptance_criteria", "验收标准"),
    ):
        before = len(previous.get(key) or [])
        after = len(current.get(key) or [])
        semantic = _string_changes(previous.get(key), current.get(key))
        if before != after:
            changes.append(
                f"{label} {before}→{after}" + (f"（{semantic}）" if semantic else "")
            )
        elif semantic:
            changes.append(f"{label}内容变化：{semantic}")
    for key, label in (
        ("plan", "计划项"), ("verified_facts", "已核验事实"),
        ("decisions", "关键决策"), ("artifacts", "产物"),
        ("pending_side_effects", "未决副作用"),
    ):
        before_items = previous.get(key) or []
        after_items = current.get(key) or []
        semantic = _semantic_change(before_items, after_items)
        if len(before_items) != len(after_items):
            changes.append(f"{label} {len(before_items)}→{len(after_items)}")
            if semantic:
                changes.extend(f"{label}{part}" for part in semantic)
        elif semantic:
            changes.append(f"{label}" + "，".join(semantic))
    previous_actions = {str(item) for item in previous.get("next_actions") or []}
    current_actions = {str(item) for item in current.get("next_actions") or []}
    if current_actions - previous_actions:
        changes.append(f"新增待办 {len(current_actions - previous_actions)} 项")
    if previous_actions - current_actions:
        changes.append(f"完成/移除待办 {len(previous_actions - current_actions)} 项")
    for key, label in (("failures", "失败/缺口"), ("blockers", "阻塞项")):
        before = len(previous.get(key) or [])
        after = len(current.get(key) or [])
        semantic = _string_changes(previous.get(key), current.get(key))
        if before != after:
            changes.append(
                f"{label} {before}→{after}" + (f"（{semantic}）" if semantic else "")
            )
        elif semantic:
            changes.append(f"{label}内容变化：{semantic}")
    return changes[:16] or ["结构未变化，仅更新版本"]


def build_context(
    *,
    goal: str,
    constraints: Sequence[Any] = (),
    acceptance_criteria: Sequence[Any] = (),
    plan: Sequence[Any] = (),
    verified_facts: Sequence[Any] = (),
    decisions: Sequence[Any] = (),
    progress: Dict[str, Any] | None = None,
    failures: Sequence[Any] = (),
    blockers: Sequence[Any] = (),
    pending_side_effects: Sequence[Any] = (),
    next_actions: Sequence[Any] = (),
    artifacts: Sequence[Any] = (),
    source_watermarks: Dict[str, Any] | None = None,
    previous: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    context: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "goal": _clip(goal, 2000),
        "constraints": _strings(constraints),
        "acceptance_criteria": _strings(acceptance_criteria),
        "plan": _items(
            plan,
            fields={"content": 300, "status": 40, "evidence_refs": 160},
            prefix="plan", id_keys=("content",),
        ),
        "verified_facts": _items(
            verified_facts,
            fields={
                "claim_id": 60, "statement": 400, "status": 40,
                "evidence_refs": 240,
            },
            prefix="fact", id_keys=("claim_id", "statement"),
        ),
        "decisions": _items(
            decisions,
            fields={
                "iteration": 20, "status": 40, "reason": 300,
                "supersedes": 80,
            },
            prefix="decision", id_keys=("iteration", "reason"),
        ),
        "progress": dict(progress or {}),
        "failures": _strings(failures),
        "blockers": _strings(blockers),
        "pending_side_effects": _items(
            pending_side_effects,
            fields={
                "tool": 80, "action": 300, "status": 40,
                "evidence_refs": 240, "error": 200,
            },
            prefix="side-effect", id_keys=("tool", "action"),
        ),
        "next_actions": _strings(next_actions),
        "artifacts": _items(
            artifacts,
            fields={
                "path": 400, "sha256": 64, "download_url": 400,
                "verified": 20, "commit": 64,
            },
            prefix="artifact", id_keys=("path",),
        ),
        "source_watermarks": dict(source_watermarks or {}),
    }
    previous = previous if isinstance(previous, dict) else None
    context["version"] = int(previous.get("version") or 0) + 1 if previous else 1
    context["previous_digest"] = str(previous.get("digest") or "") if previous else ""
    context["changes"] = diff_context(previous, context)
    context["digest"] = digest_of(context)
    context["updated_at"] = datetime.now(timezone.utc).isoformat()
    return context


def render_context(context: Dict[str, Any] | None, *, max_chars: int = 8000) -> str:
    """把结构化上下文渲染为可注入模型的文本块（顺序固定）。"""
    if not isinstance(context, dict) or not context.get("goal"):
        return ""
    lines = [
        f"（Working Context v{context.get('version', 1)}，"
        f"schema {context.get('schema_version', SCHEMA_VERSION)}）",
    ]
    if changes := context.get("changes"):
        lines.append("压缩差异：" + "；".join(str(item) for item in changes[:12]))

    lines.append("### Goal（原始目标与不可变约束）")
    lines.append(f"- 目标：{context.get('goal')}")
    for item in context.get("constraints") or []:
        lines.append(f"- 约束：{item}")
    for item in context.get("acceptance_criteria") or []:
        lines.append(f"- 验收：{item}")

    plan = context.get("plan") or []
    if plan:
        lines.append("### Plan（当前计划与状态）")
        for item in plan:
            lines.append(f"- {item.get('content')}（{item.get('status') or 'pending'}）")

    facts = context.get("verified_facts") or []
    if facts:
        lines.append("### Verified Facts（已核验事实及证据）")
        for item in facts:
            refs = item.get("evidence_refs")
            suffix = f"；证据 {'、'.join(refs[:4])}" if isinstance(refs, list) and refs else ""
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
            ("tokens", "Token"), ("input_tokens", "输入 Token"),
            ("elapsed_seconds", "耗时(秒)"),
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

    blockers = context.get("blockers") or []
    if blockers:
        lines.append("### Blockers（阻塞项）")
        lines.extend(f"- {item}" for item in blockers)

    side_effects = context.get("pending_side_effects") or []
    if side_effects:
        lines.append("### Pending Side Effects（未决外部副作用，先核对回执，禁止直接重试）")
        for item in side_effects:
            lines.append(
                f"- {item.get('tool') or '工具'}：{item.get('action') or ''}"
                f"（{item.get('status') or 'unknown'}）"
                + (f"；错误 {item.get('error')}" if item.get("error") else "")
            )

    actions = context.get("next_actions") or []
    if actions:
        lines.append("### Next Actions（下一步与优先级）")
        lines.extend(f"- {item}" for item in actions)

    artifacts = context.get("artifacts") or []
    if artifacts:
        lines.append("### Artifacts（产物与校验）")
        for item in artifacts:
            digest = str(item.get("sha256") or "")
            verified = "已验证" if item.get("verified") else ""
            lines.append(
                f"- {item.get('path')}"
                + (f"（sha256 {digest[:12]}…）" if digest else "")
                + (f" {verified}" if verified else "")
            )
    return "\n".join(lines)[:max_chars]
