"""Dataset Adapter：把 Dataset / Trial 元数据归一化为评测证据字段。

优先使用现有 metadata / snap_meta，稳定后再结构化；不改变历史快照语义。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return list(value)
    if isinstance(value, tuple):
        return list(value)
    return [value]


def _as_str_list(value: Any) -> List[str]:
    out: List[str] = []
    for item in _as_list(value):
        if isinstance(item, dict):
            text = item.get("name") or item.get("tool") or item.get("key")
        else:
            text = item
        if str(text or "").strip():
            out.append(str(text).strip())
    return out


def normalize_dataset_metadata(snap_meta: Dict[str, Any]) -> Dict[str, Any]:
    """从 Trial 的 snap_meta 提取评测增强元数据（缺省空值）。"""
    meta = dict(snap_meta or {})
    extra = dict(meta.get("metadata") or {})
    merged: Dict[str, Any] = {**extra, **{
        key: value for key, value in meta.items() if key != "metadata"
    }}
    expected_tools = _as_str_list(
        merged.get("expected_tools") or merged.get("required_tools"))
    available_tools = _as_str_list(merged.get("available_tools"))
    retrieval = [str(item) for item in _as_list(
        merged.get("retrieval_context") or merged.get("retrieval_contexts"))
        if str(item).strip()]
    turns = [str(item) for item in _as_list(merged.get("turns"))
             if str(item).strip()]
    requirements = _as_list(
        merged.get("requirements") or merged.get("requirement_list"))
    forbidden = _as_str_list(
        merged.get("forbidden_actions") or merged.get("forbidden_tools"))
    expected_memory = _as_list(merged.get("expected_memory_facts"))
    return {
        "expected_tools": expected_tools,
        "available_tools": available_tools,
        "expected_tool_arguments": dict(
            merged.get("expected_tool_arguments") or {}),
        "retrieval_context": retrieval,
        "turns": turns,
        "requirements": requirements,
        "forbidden_actions": forbidden,
        "expected_memory_facts": expected_memory,
        "expected_state": merged.get("expected_state") or {},
        "conversation_scenario": merged.get("conversation_scenario") or {},
        "expected_conversation_outcome": merged.get(
            "expected_conversation_outcome") or "",
        "artifact_expectations": merged.get("artifact_expectations") or {},
        "raw": merged,
    }


def dataset_ids_from_suite_snapshot(snapshot: Dict[str, Any]) -> List[int]:
    return [int(item["dataset_id"]) for item in (snapshot or {}).get("datasets") or []
            if item.get("dataset_id") is not None]


def count_suite_items(snapshot: Dict[str, Any]) -> int:
    total = 0
    for dataset in (snapshot or {}).get("datasets") or []:
        total += len(dataset.get("items") or [])
    return total


def iter_suite_items(snapshot: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
    for dataset in (snapshot or {}).get("datasets") or []:
        for item in dataset.get("items") or []:
            yield item
