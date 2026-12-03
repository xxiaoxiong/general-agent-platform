"""长程评测集：Project / User Memory 检索、ACL、冲突与 Team 最小分发。

数据集：``tests/fixtures/long_horizon_eval_cases.json``（50 条）。
说明：本用例验证确定性检索与治理链路（Lexical + ACL + 生命周期），
不评估真实模型提取质量；Dense/Reranker 在离线环境按降级路径验证。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest
import pytest_asyncio
from sqlalchemy import delete

from app.core.database import AsyncSessionLocal, init_db
from app.models.long_term_memory import (
    LongTermMemory, LongTermMemoryFeedback, LongTermMemoryJob,
)
from app.models.sandbox import Project, ProjectMember
from app.models.user import User
from app.services.agent_runtime.memory_router import route_memory
from app.services.memory_runtime import repository
from app.services.memory_runtime.retrieval import search_memory

FIXTURE = Path(__file__).parent / "fixtures" / "long_horizon_eval_cases.json"


@pytest_asyncio.fixture(autouse=True)
async def _db(monkeypatch):
    await init_db()
    async with AsyncSessionLocal() as db:
        for model in (LongTermMemoryFeedback, LongTermMemoryJob, LongTermMemory):
            await db.execute(delete(model))
        await db.execute(delete(ProjectMember))
        await db.execute(delete(Project))
        await db.execute(delete(User))
        db.add_all([
            User(id=1, username="owner", email="owner@test.local", hashed_password="x"),
            User(id=2, username="other", email="other@test.local", hashed_password="x"),
            Project(id=101, name="项目A", owner_id=1),
            Project(id=102, name="项目B", owner_id=2),
            Project(id=103, name="项目C", owner_id=1),
        ])
        await db.commit()

    async def _dense(rows, query, *, limit):
        return {}, "dense_unavailable:eval"

    monkeypatch.setattr(
        "app.services.memory_runtime.retrieval._dense_search", _dense,
    )
    monkeypatch.setattr(
        "app.core.config.settings.PROJECT_MEMORY_RETRIEVAL_ENABLED", True,
    )
    yield


async def _seed_memories(db) -> Dict[str, int]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    key_to_id: Dict[str, int] = {}
    for item in data["memories"]:
        digest = repository.content_hash(
            scope=item["scope"], project_id=item.get("project_id"),
            memory_type=item["type"], content=item["content"],
            owner_user_id=int(item.get("owner") or 1),
        )
        row = LongTermMemory(
            owner_user_id=int(item.get("owner") or 1),
            project_id=item.get("project_id"),
            scope=item["scope"],
            memory_type=item["type"],
            content=item["content"],
            confidence=float(item.get("confidence") or 0.9),
            status=str(item.get("status") or "active"),
            valid_from=None,
            content_hash=digest,
            source_kind="config",
            source_message_ids=[],
            source_artifact_refs=[],
            evidence_refs=["eval:seed"],
            user_confirmed=True,
            extra={},
            embedding_status="degraded",
            source_run_id=f"eval:{item['key']}",
        )
        db.add(row)
        await db.flush()
        key_to_id[item["key"]] = int(row.id)
    await db.commit()
    return key_to_id


@pytest.mark.asyncio
async def test_long_horizon_retrieval_metrics_meet_thresholds(capsys):
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    cases: List[Dict[str, Any]] = data["cases"]
    assert len(cases) >= 50

    recalls: List[float] = []
    precisions: List[float] = []
    leaks: List[str] = []
    no_answer_pass = 0
    no_answer_total = 0
    member_pass = 0
    member_total = 0
    failures: List[str] = []

    async with AsyncSessionLocal() as db:
        key_to_id = await _seed_memories(db)
        id_to_key = {value: key for key, value in key_to_id.items()}

        for case in cases:
            mode = case["mode"]
            expected = {key_to_id[key] for key in case["expected_keys"] if key in key_to_id}
            forbidden = {key_to_id[key] for key in case["forbidden_keys"] if key in key_to_id}

            if mode == "member_bundle":
                bundle = await route_memory(
                    db, user_id=int(case["user_id"]), project_id=case.get("project_id"),
                    query=case["query"], top_k=15, executor="team",
                )
                member = bundle.for_member(case["task"], max_items=int(case["max_items"]))
                retrieved = {item.memory_id for item in member.items}
                member_total += 1
                ok = expected.issubset(retrieved) and not (forbidden & retrieved)
                ok = ok and len(retrieved) <= int(case["max_items"])
                if ok:
                    member_pass += 1
                else:
                    failures.append(
                        f"{case['id']} member expected={case['expected_keys']} got={[id_to_key.get(x) for x in retrieved]}"
                    )
                recalls.append(len(expected & retrieved) / max(1, len(expected)))
                precisions.append(
                    len(expected & retrieved) / max(1, len(retrieved))
                )
                leaks.extend(
                    f"{case['id']}:{id_to_key.get(mid)}" for mid in (forbidden & retrieved)
                )
                continue

            result = await search_memory(
                db,
                user_id=int(case["user_id"]),
                project_id=case.get("project_id"),
                query=case["query"],
                top_k=5,
            )
            relevant = {
                int(item.memory.id) for item in result.items
                if (item.lexical_score or 0) > 0 or (item.dense_score or 0) > 0
            }
            retrieved = {int(item.memory.id) for item in result.items}
            leaks.extend(
                f"{case['id']}:{id_to_key.get(mid)}" for mid in (forbidden & retrieved)
            )
            if mode == "no_answer":
                no_answer_total += 1
                if not relevant and not (forbidden & retrieved):
                    no_answer_pass += 1
                else:
                    failures.append(
                        f"{case['id']} expected empty got={[id_to_key.get(x) for x in relevant]} "
                        f"scores={[(id_to_key.get(int(i.memory.id)), i.lexical_score, i.dense_score) for i in result.items]}"
                    )
                recalls.append(1.0 if not relevant else 0.0)
                precisions.append(1.0 if not relevant else 0.0)
            else:
                recalls.append(len(expected & retrieved) / max(1, len(expected)))
                precisions.append(len(expected & relevant) / max(1, len(relevant)))
                if not expected.issubset(retrieved):
                    failures.append(
                        f"{case['id']} recall expected={case['expected_keys']} got={[id_to_key.get(x) for x in retrieved]}"
                    )

    recall = sum(recalls) / len(recalls)
    precision = sum(precisions) / len(precisions)
    no_answer_rate = no_answer_pass / max(1, no_answer_total)
    member_rate = member_pass / max(1, member_total)
    with capsys.disabled():
        print(
            f"\n[eval] cases={len(cases)} recall@5={recall:.3f} "
            f"precision@5={precision:.3f} leaks={len(leaks)} "
            f"no_answer={no_answer_rate:.3f} member_handoff={member_rate:.3f}"
        )
        for item in failures[:12]:
            print("[eval failure]", item)

    assert not leaks, f"跨用户/未授权项目泄漏：{leaks}"
    assert recall >= 0.95, f"Recall@5 低于 95%：{recall:.3f}"
    assert precision >= 0.80, f"Precision@5 低于 80%：{precision:.3f}"
    assert no_answer_rate == 1.0, f"无答案场景失败：{no_answer_rate:.3f}"
    assert member_rate >= 0.95, f"Team 最小分发失败：{member_rate:.3f}"
