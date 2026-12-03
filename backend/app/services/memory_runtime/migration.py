"""AGENTS.md → 结构化长期记忆迁移（任务书 §5.3.5）。

设计约束：

- 只读取调用者自己的 Store 记忆文件（``user_memory/<user_id>``），不跨用户；
- 迁移结果一律为 Candidate，需人工确认后才成为权威事实；
- ``dry_run`` 不落库，返回逐条对账（新建 / 重复 / 跳过原因）；
- 真实导入生成 ``batch_id``，可按批次回滚（软删除 + 派生向量清理）；
- 明显凭据、过短 / 过长条目拒绝导入，规则与提取器一致。
"""
from __future__ import annotations

import hashlib
import logging
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.long_term_memory import LongTermMemory

from . import repository
from .models import (
    SCOPE_PROJECT,
    SCOPE_USER,
    STATUS_EXPIRED,
    STATUS_REJECTED,
    TYPE_PREFERENCE,
    TYPE_PROJECT_FACT,
    MemoryCandidate,
    contains_secret,
)
from .retrieval import remove_memory_vector
from .writer import write_candidate

logger = logging.getLogger("ai_plat.memory_runtime")

AGENTS_MEMORY_PATH = "/memory/AGENTS.md"
MIGRATION_SOURCE = "agents_md"
MIGRATION_SOURCE_KIND = "migration"

_BATCH_RE = re.compile(r"^[0-9a-f]{32}$")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.*)$")
_BULLET_RE = re.compile(r"^(?:[-*+]|\d+[.)])\s+(.*)$")
_FENCE_RE = re.compile(r"^```")
_MIN_CONTENT_CHARS = 8
_MAX_CONTENT_CHARS = 2000


def agents_md_text_from_item(item: Any) -> str:
    """兼容 StoreBackend 的字符串 / 旧版 list[str] 内容。"""
    value = getattr(item, "value", None)
    if isinstance(value, dict):
        value = value.get("content")
    if isinstance(value, list) and all(isinstance(line, str) for line in value):
        return "\n".join(value)
    return str(value or "")


def parse_agents_md(
    text: str, *, max_items: int = 100,
) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    """把自由文本记忆拆成可独立理解的条目（标题上下文 + 去重）。

    返回 ``(items, skipped)``；``skipped`` 记录原因与内容片段，供 dry-run 对账。
    """
    max_items = max(1, min(200, int(max_items)))
    items: List[Dict[str, str]] = []
    skipped: List[Dict[str, str]] = []
    seen: set[str] = set()
    heading = ""
    in_fence = False

    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence or not line:
            continue
        heading_match = _HEADING_RE.match(line)
        if heading_match:
            heading = heading_match.group(1).strip()[:120]
            continue
        bullet_match = _BULLET_RE.match(line)
        content = " ".join((bullet_match.group(1) if bullet_match else line).split())
        if len(content) < _MIN_CONTENT_CHARS:
            skipped.append({"reason": "too_short", "content": content[:120]})
            continue
        if len(content) > _MAX_CONTENT_CHARS:
            skipped.append({"reason": "too_long", "content": content[:120]})
            continue
        if contains_secret(content):
            skipped.append({"reason": "secret", "content": content[:120]})
            continue
        if heading and not content.startswith(heading):
            content = f"{heading}：{content}"[:_MAX_CONTENT_CHARS]
        key = content.casefold()
        if key in seen:
            skipped.append({"reason": "duplicate_in_source", "content": content[:200]})
            continue
        seen.add(key)
        items.append({"content": content, "title": heading[:200]})
        if len(items) >= max_items:
            break
    return items, skipped


async def _existing_memory_id(
    db: AsyncSession, digest: str,
) -> Optional[int]:
    row = await db.scalar(
        select(LongTermMemory.id).where(
            LongTermMemory.content_hash == digest,
            LongTermMemory.deleted_at.is_(None),
            LongTermMemory.status.notin_((STATUS_REJECTED, STATUS_EXPIRED)),
        ).limit(1)
    )
    return int(row) if row is not None else None


async def migrate_agents_md(
    db: AsyncSession,
    *,
    user_id: int,
    text: str,
    project_id: Optional[int] = None,
    dry_run: bool = True,
    max_items: int = 100,
) -> Dict[str, Any]:
    """解析并（按需）导入 AGENTS.md；返回完整对账结果。"""
    scope = SCOPE_PROJECT if project_id else SCOPE_USER
    memory_type = TYPE_PROJECT_FACT if scope == SCOPE_PROJECT else TYPE_PREFERENCE
    batch_id = uuid.uuid4().hex
    source_digest = hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()
    items, skipped = parse_agents_md(text, max_items=max_items)

    results: List[Dict[str, Any]] = []
    created_ids: List[int] = []
    duplicates = 0
    would_create = 0

    for item in items:
        content = item["content"]
        title = item["title"]
        digest = repository.content_hash(
            scope=scope,
            project_id=project_id if scope == SCOPE_PROJECT else None,
            memory_type=memory_type,
            content=content,
            owner_user_id=user_id,
        )
        existing_id = await _existing_memory_id(db, digest)
        entry: Dict[str, Any] = {
            "title": title,
            "content": content[:300],
            "scope": scope,
            "type": memory_type,
            "duplicate": existing_id is not None,
            "memory_id": existing_id,
        }
        if existing_id is not None:
            duplicates += 1
            results.append(entry)
            continue
        would_create += 1
        if not dry_run:
            candidate = MemoryCandidate(
                scope=scope,
                memory_type=memory_type,
                content=content,
                title=title,
                # 迁移内容未经验证：固定 Candidate，等待人工确认
                confidence=0.55,
                source_kind=MIGRATION_SOURCE_KIND,
                evidence_refs=[f"agents_md:{source_digest[:16]}"],
                extra={
                    "migration_batch": batch_id,
                    "migration_source": MIGRATION_SOURCE,
                    "migration_digest": source_digest,
                },
            )
            result = await write_candidate(
                db, candidate,
                owner_user_id=user_id,
                project_id=project_id if scope == SCOPE_PROJECT else None,
                source_run_id=batch_id,
            )
            entry.update(result)
            entry["duplicate"] = not bool(result.get("created"))
            if result.get("created"):
                created_ids.append(int(result["memory_id"]))
            else:
                duplicates += 1
                would_create -= 1
        results.append(entry)

    return {
        "dry_run": bool(dry_run),
        "source": AGENTS_MEMORY_PATH,
        "source_found": bool(str(text or "").strip()),
        "source_digest": source_digest[:32],
        "source_chars": len(str(text or "")),
        "batch_id": None if dry_run else batch_id,
        "scope": scope,
        "project_id": project_id if scope == SCOPE_PROJECT else None,
        "parsed": len(items),
        "created": len(created_ids),
        "would_create": would_create,
        "duplicates": duplicates,
        "skipped": skipped[:30],
        "items": results[:max_items],
        "rollback": (
            None if dry_run else {
                "method": "POST",
                "path": "/api/v2/memory/long-term/migration/agents-md/rollback",
                "batch_id": batch_id,
            }
        ),
    }


async def rollback_migration(
    db: AsyncSession, *, user_id: int, batch_id: str,
) -> Dict[str, Any]:
    """按批次回滚迁移：软删除记忆并清理派生向量索引。"""
    batch_id = str(batch_id or "").strip().lower()
    if not _BATCH_RE.fullmatch(batch_id):
        raise ValueError("batch_id 非法")
    rows = (await db.execute(
        select(LongTermMemory).where(
            LongTermMemory.owner_user_id == int(user_id),
            LongTermMemory.source_run_id == batch_id,
            LongTermMemory.source_kind == MIGRATION_SOURCE_KIND,
            LongTermMemory.deleted_at.is_(None),
        )
    )).scalars().all()
    rolled_back: List[int] = []
    for row in rows:
        if await repository.soft_delete(db, int(row.id)):
            rolled_back.append(int(row.id))
        try:
            await remove_memory_vector(int(row.id))
        except Exception:  # noqa: BLE001 索引清理失败不阻断回滚
            logger.warning("迁移批次 %s 记忆 %s 向量清理失败", batch_id, row.id)
    return {
        "batch_id": batch_id,
        "rolled_back": len(rolled_back),
        "memory_ids": rolled_back,
    }
