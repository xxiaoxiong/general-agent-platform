"""运行验收失败 → 结构化 DefectRecord（任务书 §3.4）。

只把平台完成门禁判定为 ``failed`` 的阻塞性验收项转为候选缺陷：

- 中断/取消/预算暂停（verification.status=partial）不转缺陷，避免把环境或
  执行中断误记为产品缺陷；
- 按检查 ID/描述做粗分类（浏览器 / API / 数据库 / 权限 / 环境 / 测试 / 后端），
  根因与疑似文件留空，由后续复现与源码定位填写，不凭模型猜测；
- 证据引用 Run ID、Session ID、失败检查与验收产物，便于回放；
- defect_id 由 Run ID + 序号确定性生成，重复收尾不会重复落库。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.acceptance import AcceptanceContract, DefectRecord

logger = logging.getLogger(__name__)

MAX_DEFECTS_PER_RUN = 10


def _classify(check: Dict[str, Any]) -> str:
    """按失败检查的 ID/描述粗分类，分类未知时归为 backend。"""
    text = f"{check.get('id') or ''} {check.get('detail') or ''}".lower()
    if any(key in text for key in ("browser", "console", "screenshot", "page", "viewport", "页面")):
        return "browser_compat"
    if any(key in text for key in ("api", "openapi", "response", "接口")):
        return "api_contract"
    if any(key in text for key in ("database", "db_", "sql", "数据库", "事务")):
        return "database"
    if any(key in text for key in ("permission", "auth", "acl", "权限", "未授权")):
        return "permission"
    if any(key in text for key in ("test", "coverage", "测试")):
        return "test"
    if any(key in text for key in ("environment", "sandbox", "service", "build", "install",
                                   "环境", "构建", "服务")):
        return "environment"
    return "backend"


def build_defect_candidates(
    *, run_id: str, project_id: int, session_id: Optional[int] = None,
    verification: Optional[Dict[str, Any]] = None, error: str = "",
) -> List[Dict[str, Any]]:
    """从 Run 的验收结果构建缺陷候选（纯函数，不接触数据库）。"""
    if not isinstance(verification, dict):
        return []
    if str(verification.get("status") or "") != "failed":
        return []
    checks = [item for item in verification.get("checks") or [] if isinstance(item, dict)]
    failed = [
        item for item in checks
        if item.get("passed") is False
        and str(item.get("severity") or "blocking") == "blocking"
    ][:MAX_DEFECTS_PER_RUN]
    artifacts = [
        {"path": item.get("path"), "size": item.get("size"), "sha256": item.get("sha256")}
        for item in (verification.get("artifacts") or [])[:20]
        if isinstance(item, dict) and item.get("path")
    ]
    missing = [str(item) for item in (verification.get("missing_items") or [])[:20]]
    candidates: List[Dict[str, Any]] = []
    for index, check in enumerate(failed):
        check_id = str(check.get("id") or f"check_{index}")
        detail = str(check.get("detail") or "").strip()
        candidates.append({
            "defect_id": f"AUTO-{run_id[:12]}-{index:02d}",
            "project_id": int(project_id),
            "requirement_id": None,
            "test_case_id": check_id[:120],
            "severity": "major",
            "category": _classify(check),
            "title": f"[{check_id}] {detail or '验收未通过'}"[:300],
            "expected": "该验收项在完成门禁中通过",
            "actual": detail or "验收未通过",
            "reproduction_steps": (
                f"1. 通过平台真实入口提交同一任务\n"
                f"2. 复现 Run {run_id}\n"
                f"3. 查看 verification.checks[{check_id}] 与证据引用"
            ),
            "evidence": {
                "source": "runtime_verification",
                "run_id": run_id,
                "session_id": session_id,
                "check": check,
                "artifacts": artifacts,
                "missing_items": missing,
                "verification_version": verification.get("version"),
                "verifier_version": verification.get("verifier_version"),
                "stop_reason": verification.get("stop_reason") or "",
                "error": (error or "")[:2000],
            },
            "suspected_files": [],
            "root_cause": "",
            "repair_plan": "复现失败场景 → 结合浏览器/日志/耗时证据定位根因 → 修复后重跑该验收与相关回归",
            "status": "open",
            "introduced_by": "agent_run",
            "source_digest": str(verification.get("source_digest") or ""),
        })
    return candidates


async def record_run_failures(
    *, run_id: str, project_id: int, session_id: Optional[int] = None,
    user_id: Optional[int] = None,
    verification: Optional[Dict[str, Any]] = None, error: str = "",
) -> int:
    """把一次失败 Run 的阻塞性验收失败写入 DefectRecord，返回新增条数。"""
    candidates = build_defect_candidates(
        run_id=run_id, project_id=project_id, session_id=session_id,
        verification=verification, error=error,
    )
    if not candidates:
        return 0
    async with AsyncSessionLocal() as db:
        # 先按 Run 精确关联契约；历史 Run 没有契约绑定再回退到项目最新契约
        contract = await db.scalar(
            select(AcceptanceContract)
            .where(
                AcceptanceContract.project_id == int(project_id),
                AcceptanceContract.run_id == run_id,
            )
            .order_by(AcceptanceContract.id.desc())
            .limit(1)
        )
        if contract is None:
            contract = await db.scalar(
                select(AcceptanceContract)
                .where(AcceptanceContract.project_id == int(project_id))
                .order_by(AcceptanceContract.id.desc())
                .limit(1)
            )
        existing = set(await db.scalars(
            select(DefectRecord.defect_id).where(
                DefectRecord.defect_id.in_([item["defect_id"] for item in candidates])
            )
        ))
        created = 0
        for item in candidates:
            if item["defect_id"] in existing:
                continue
            db.add(DefectRecord(
                defect_id=item["defect_id"],
                project_id=item["project_id"],
                contract_id=contract.id if contract else None,
                requirement_id=item["requirement_id"],
                test_case_id=item["test_case_id"],
                severity=item["severity"],
                category=item["category"],
                title=item["title"],
                expected=item["expected"],
                actual=item["actual"],
                reproduction_steps=item["reproduction_steps"],
                evidence=item["evidence"],
                suspected_files=item["suspected_files"],
                root_cause=item["root_cause"],
                repair_plan=item["repair_plan"],
                status=item["status"],
                repair_attempts=0,
                introduced_by=item["introduced_by"],
                source_digest=(item["source_digest"] or
                               (contract.source_digest if contract else None)),
                created_by=user_id,
            ))
            created += 1
        if created:
            await db.commit()
    if created:
        logger.info("run %s 自动登记 %d 条验收缺陷", run_id, created)
    return created
