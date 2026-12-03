"""长期记忆检索：Dense + Lexical + RRF，先 ACL 再相关性（任务书 §5.3.4）。

- 结构化主记录在 SQL（MySQL/SQLite），向量是派生索引；
- Dense 复用现有 Embedding Provider 与 Qdrant，独立 Collection，不污染知识库；
- 关键词检索用轻量 BM25 近似（CJK 二元组 + 拉丁词），Embedding 故障时降级；
- 每条命中携带 memory_id / scope / type / confidence / status / source_refs。
"""
from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.long_term_memory import LongTermMemory

from .models import SCOPE_PROJECT, SCOPE_USER, STATUS_ACTIVE
from .repository import acl_condition, accessible_project_ids

logger = logging.getLogger("ai_plat.memory_runtime")

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_WORD_RE = re.compile(r"[A-Za-z0-9_]{2,}")


@dataclass
class MemoryHit:
    memory: LongTermMemory
    score: float = 0.0
    dense_score: Optional[float] = None
    lexical_score: float = 0.0

    def as_source(self) -> Dict[str, Any]:
        memory = self.memory
        return {
            "kind": "long_term",
            "memory_id": int(memory.id),
            "scope": memory.scope,
            "type": memory.memory_type,
            "status": memory.status,
            "confidence": round(float(memory.confidence or 0.0), 3),
            "project_id": memory.project_id,
            "source_run_id": memory.source_run_id,
            "source_conversation_id": memory.source_conversation_id,
            "evidence_refs": list(memory.evidence_refs or [])[:4],
            "updated_at": (
                memory.updated_at.isoformat()
                if isinstance(getattr(memory, "updated_at", None), datetime) else None
            ),
            "needs_review": bool((getattr(memory, "extra", None) or {}).get("needs_review")),
            "score": round(float(self.score), 4),
        }


@dataclass
class MemorySearchResult:
    items: List[MemoryHit] = field(default_factory=list)
    candidates: int = 0
    degraded: List[str] = field(default_factory=list)
    scopes: List[str] = field(default_factory=list)

    def telemetry(self) -> Dict[str, Any]:
        return {
            "hits": len(self.items),
            "candidates": self.candidates,
            "degraded": self.degraded[:4],
            "scopes": self.scopes,
            "memory_ids": [int(item.memory.id) for item in self.items[:12]],
        }


def _terms(text: str) -> List[str]:
    text = (text or "").lower()
    cjk = _CJK_RE.findall(text)
    terms: set[str] = set()
    # CJK 二元组提升短语匹配质量；单字（的/了/在等）区分度低，不作为检索词
    for index in range(len(cjk) - 1):
        terms.add(cjk[index] + cjk[index + 1])
    terms.update(_WORD_RE.findall(text))
    if not terms:
        terms.update(cjk)
    return [term for term in terms if term]


def _term_weight(term: str) -> float:
    """长词/拉丁词更有区分度，单字权重最低（减少“任务/使用”等泛词误命中）。"""
    if re.search(r"[A-Za-z0-9]", term):
        return 3.0
    if len(term) >= 2:
        return 2.0
    return 0.3


def lexical_score(query_terms: Sequence[str], text: str) -> float:
    if not query_terms or not text:
        return 0.0
    haystack = (text or "").lower()
    hits = sum(
        haystack.count(term) * _term_weight(term) for term in query_terms
    )
    if hits <= 0:
        return 0.0
    # 长度归一的 BM25 近似（不引入额外依赖）
    return hits / math.sqrt(max(1, len(haystack) / 80.0) + 1.0)


def memory_collection_name() -> str:
    from app.services.knowledge.embedding import embedding_signature

    signature = embedding_signature()
    prefix = str(getattr(
        settings, "LONG_TERM_MEMORY_QDRANT_COLLECTION", "long_term_memories",
    ) or "long_term_memories")
    slug = re.sub(r"[^a-z0-9]+", "_", str(signature.get("model") or "model").lower())[:48]
    return f"{prefix.strip('_')}_{slug}_{int(signature.get('dimension') or 0)}"


async def index_memory(memory: LongTermMemory) -> str:
    """写入/更新向量索引；失败时标记 degraded，不阻断主流程。"""
    from app.services.knowledge.embedding import embed_query, embedding_signature
    from app.services.knowledge.vector_store import get_vector_store

    text = f"{memory.title or ''}\n{memory.content}".strip()
    signature = embedding_signature()
    collection = memory_collection_name()
    try:
        vector = await embed_query(text)
        store = get_vector_store()
        await store.ensure_collection(collection, int(signature.get("dimension") or len(vector)))
        await store.upsert(collection, [{
            "chunk_id": f"memory:{int(memory.id)}",
            "vector": vector,
            "payload": {
                "memory_id": int(memory.id),
                "owner_user_id": int(memory.owner_user_id),
                "project_id": int(memory.project_id or 0),
                "scope": memory.scope,
                "memory_type": memory.memory_type,
                "status": memory.status,
                "content_hash": memory.content_hash,
                "content": memory.content[:2000],
            },
        }])
        memory.embedding_status = "indexed"
        memory.embedding_model = str(signature.get("model") or "")
        return "indexed"
    except Exception as exc:  # noqa: BLE001 Embedding/Qdrant 故障降级为关键词检索
        logger.warning("长期记忆 %s 向量索引失败（降级关键词）：%s", memory.id, exc)
        memory.embedding_status = "degraded"
        return "degraded"


async def remove_memory_vector(memory_id: int) -> None:
    from qdrant_client.http import models as qm

    from app.services.knowledge.vector_store import get_vector_store

    try:
        await get_vector_store().delete_points(
            memory_collection_name(),
            qm.Filter(must=[qm.FieldCondition(
                key="memory_id", match=qm.MatchValue(value=int(memory_id)),
            )]),
        )
    except Exception as exc:  # noqa: BLE001 删除失败由后续重建兜底
        logger.warning("长期记忆 %s 向量删除失败：%s", memory_id, exc)


async def _load_candidates(
    db: AsyncSession,
    *,
    user_id: int,
    project_id: Optional[int],
    limit: int,
    include_project: bool = True,
) -> List[LongTermMemory]:
    if not include_project:
        # 未绑定项目：只查用户级记忆，不扫描用户的其它项目
        conditions_scope = [
            LongTermMemory.scope == SCOPE_USER,
            LongTermMemory.owner_user_id == int(user_id),
            LongTermMemory.project_id.is_(None),
        ]
    else:
        project_ids = await accessible_project_ids(db, user_id)
        if project_id is not None:
            project_ids = [int(project_id)] if int(project_id) in project_ids else []
        conditions_scope = [acl_condition(user_id, project_ids)]
    conditions = [
        *conditions_scope,
        LongTermMemory.status == STATUS_ACTIVE,
        LongTermMemory.deleted_at.is_(None),
    ]
    now = datetime.utcnow()
    conditions.append(
        (LongTermMemory.valid_to.is_(None)) | (LongTermMemory.valid_to > now)
    )
    rows = (await db.execute(
        select(LongTermMemory).where(*conditions)
        .order_by(LongTermMemory.updated_at.desc())
        .limit(max(1, min(500, int(limit))))
    )).scalars().all()
    return list(rows)


async def _dense_search(
    rows: Sequence[LongTermMemory], query: str, *, limit: int,
) -> tuple[Dict[int, float], Optional[str]]:
    if not rows or not query.strip():
        return {}, None
    try:
        from qdrant_client.http import models as qm

        from app.services.knowledge.embedding import embed_query
        from app.services.knowledge.vector_store import get_vector_store

        vector = await embed_query(query)
        result = await get_vector_store().search(
            memory_collection_name(), vector, limit=max(1, int(limit)),
            flt=qm.Filter(must=[qm.FieldCondition(
                key="memory_id",
                match=qm.MatchAny(any=[int(row.id) for row in rows]),
            )]),
        )
        scores: Dict[int, float] = {}
        for _chunk_id, score, payload in result:
            memory_id = int(payload.get("memory_id") or 0)
            if memory_id:
                scores[memory_id] = max(scores.get(memory_id, 0.0), float(score))
        return scores, None
    except Exception as exc:  # noqa: BLE001 Dense 失败降级为关键词
        logger.info("长期记忆 Dense 检索降级：%s", exc)
        return {}, f"dense_unavailable:{type(exc).__name__}"


async def search_memory(
    db: AsyncSession,
    *,
    user_id: int,
    project_id: Optional[int],
    query: str,
    top_k: int = 6,
    candidate_limit: int = 200,
    rrf_k: int = 60,
    include_user_scope: bool = True,
    include_project_scope: bool = True,
    relative_floor: float = 0.6,
) -> MemorySearchResult:
    """ACL → 候选 → Dense + Lexical → RRF → Top-K。"""
    result = MemorySearchResult()
    if not include_user_scope and not include_project_scope:
        return result
    rows = await _load_candidates(
        db, user_id=user_id, project_id=project_id, limit=candidate_limit,
        include_project=bool(include_project_scope and project_id is not None),
    )
    if not include_user_scope:
        rows = [row for row in rows if row.scope != SCOPE_USER]
    if not include_project_scope:
        rows = [row for row in rows if row.scope != SCOPE_PROJECT]
    if not rows:
        return result
    result.candidates = len(rows)

    terms = _terms(query)
    # 轻量 IDF：跨大量记忆都出现的泛词（项目/使用/接口）自动降权，
    # 避免“相关但无区分度”的记忆挤占 Top-K（不引入 BM25 依赖）。
    haystacks = {
        int(row.id): f"{row.title or ''} {row.content}".lower() for row in rows
    }
    total = max(1, len(haystacks))
    idf = {
        term: math.log(1.0 + total / (1.0 + sum(
            1 for text in haystacks.values() if term in text
        )))
        for term in terms
    }
    lexical: Dict[int, float] = {}
    for memory_id, text in haystacks.items():
        hits = sum(
            text.count(term) * _term_weight(term) * idf.get(term, 1.0)
            for term in terms
        )
        lexical[memory_id] = (
            hits / math.sqrt(max(1, len(text) / 80.0) + 1.0) if hits > 0 else 0.0
        )
    dense, degraded = await _dense_search(rows, query, limit=max(top_k * 4, 20))
    if degraded:
        result.degraded.append(degraded)

    # 相对分数阈值：只保留与最强命中同一量级的候选，过滤“只含泛词”的弱命中。
    # （Top-K 精度优先；弱命中不会因为凑数进入上下文）
    max_lexical = max(lexical.values() or [0.0])
    floor_ratio = max(0.0, min(1.0, float(relative_floor)))
    lexical_floor = max_lexical * floor_ratio if max_lexical > 0 else 0.0
    max_dense = max(dense.values() or [0.0])
    dense_floor = max_dense * max(0.4, floor_ratio) if max_dense > 0 else 0.0

    # RRF：两路（关键词 / 向量）按各自排名融合，避免比较不可比的绝对分数
    lexical_rank = sorted(
        (mid for mid, score in lexical.items() if score > 0 and score >= lexical_floor),
        key=lambda mid: lexical[mid], reverse=True,
    )
    dense_rank = sorted(
        (mid for mid in dense.keys() if dense[mid] >= dense_floor),
        key=lambda mid: dense[mid], reverse=True,
    )
    fused: Dict[int, float] = {}
    for rank, memory_id in enumerate(lexical_rank):
        fused[memory_id] = fused.get(memory_id, 0.0) + 1.0 / (rrf_k + rank + 1)
    for rank, memory_id in enumerate(dense_rank):
        fused[memory_id] = fused.get(memory_id, 0.0) + 1.0 / (rrf_k + rank + 1)
    if not fused:
        # 无任何路命中：保留最近更新的 Active 记忆（只作为背景，不冒充相关证据）
        result.degraded.append("no_relevance_signal")
        epoch = datetime.utcfromtimestamp(0)
        ordered = sorted(
            rows, key=lambda row: getattr(row, "updated_at", None) or epoch, reverse=True,
        )
        result.items = [MemoryHit(memory=row, score=0.0) for row in ordered[:top_k]]
        result.scopes = sorted({item.memory.scope for item in result.items})
        return result

    by_id = {int(row.id): row for row in rows}
    ordered_ids = sorted(fused.keys(), key=lambda mid: fused[mid], reverse=True)
    min_confidence = float(getattr(
        settings, "LONG_TERM_MEMORY_MIN_CONFIDENCE", 0.55) or 0.55)
    items: List[MemoryHit] = []
    for memory_id in ordered_ids:
        row = by_id.get(memory_id)
        if row is None:
            continue
        # Candidate 不作为权威事实注入；Active 且置信度达标的才进入上下文
        if float(row.confidence or 0.0) < min_confidence:
            continue
        items.append(MemoryHit(
            memory=row,
            score=fused[memory_id],
            dense_score=dense.get(memory_id),
            lexical_score=lexical.get(memory_id, 0.0),
        ))
        if len(items) >= max(1, int(top_k)):
            break
    result.items = items
    result.scopes = sorted({item.memory.scope for item in items})
    return result
