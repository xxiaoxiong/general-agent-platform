"""Metric Profile Resolver：内置 Profile 播种、版本解析与发布。"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.evaluation import EvalMetricProfile, EvalMetricProfileVersion

from .builtin import (
    DEFAULT_PROFILE_KEY, TASK_TYPE_PROFILE, build_builtin_snapshot,
    get_builtin_profile,
)
from .schema import MetricProfileSnapshot, parse_profile_snapshot


async def latest_profile_version(
    db: AsyncSession, profile_id: int,
) -> Optional[EvalMetricProfileVersion]:
    return (await db.execute(
        select(EvalMetricProfileVersion)
        .where(EvalMetricProfileVersion.profile_id == profile_id)
        .order_by(EvalMetricProfileVersion.version_no.desc())
        .limit(1)
    )).scalar_one_or_none()


async def get_profile_by_key(
    db: AsyncSession, key: str,
) -> Optional[EvalMetricProfile]:
    return (await db.execute(
        select(EvalMetricProfile).where(EvalMetricProfile.key == key)
    )).scalar_one_or_none()


async def ensure_builtin_profile_version(
    db: AsyncSession, key: str, *, created_by: Optional[int] = None,
) -> Tuple[EvalMetricProfile, EvalMetricProfileVersion]:
    """确保内置 Profile 存在且当前代码版本有对应快照版本。"""
    builtin = get_builtin_profile(key)
    if builtin is None:
        raise ValueError(f"未知内置 Profile: {key}")
    profile = await get_profile_by_key(db, key)
    if profile is None:
        profile = EvalMetricProfile(
            key=key,
            name=builtin.get("name") or key,
            description=builtin.get("description") or "",
            task_types=list(builtin.get("task_types") or []),
            is_active=True,
            builtin=True,
            created_by=created_by,
        )
        db.add(profile)
        await db.flush()
    latest = await latest_profile_version(db, profile.id)
    version_no = (latest.version_no + 1) if latest else 1
    desired = MetricProfileSnapshot.model_validate(
        build_builtin_snapshot(
            key, version=(latest.version_no if latest else 1)))
    if latest is not None:
        current = parse_profile_snapshot(dict(latest.snapshot or {}))
        compare_keys = {"key", "name", "description", "task_types", "metrics",
                        "hard_gates", "aggregation_policy"}
        if (current.model_dump(include=compare_keys)
                == desired.model_dump(include=compare_keys)):
            return profile, latest
    desired.version = version_no
    snapshot = desired.to_snapshot()
    row = EvalMetricProfileVersion(
        profile_id=profile.id,
        version_no=version_no,
        snapshot=snapshot,
        digest=snapshot["digest"],
        created_by=created_by,
    )
    db.add(row)
    await db.flush()
    return profile, row


async def resolve_profile_version(
    db: AsyncSession,
    *,
    profile_id: Optional[int] = None,
    version_id: Optional[int] = None,
    task_type: Optional[str] = None,
    created_by: Optional[int] = None,
) -> Tuple[EvalMetricProfile, EvalMetricProfileVersion, MetricProfileSnapshot]:
    """解析 Campaign 要固定的 Profile 版本。

    优先级：显式 version_id > 显式 profile_id 的最新版本 > task_type 映射的内置
    Profile > 默认通用 Profile。解析结果在 Campaign 创建时固定，执行期不再漂移。
    """
    if version_id:
        version = (await db.execute(
            select(EvalMetricProfileVersion)
            .where(EvalMetricProfileVersion.id == int(version_id))
        )).scalar_one_or_none()
        if version is None:
            raise ValueError("Metric Profile 版本不存在")
        profile = (await db.execute(
            select(EvalMetricProfile).where(
                EvalMetricProfile.id == version.profile_id)
        )).scalar_one_or_none()
        if profile is None:
            raise ValueError("Metric Profile 不存在")
        if profile_id and profile.id != int(profile_id):
            raise ValueError("Metric Profile 版本不属于指定 Profile")
        return profile, version, parse_profile_snapshot(dict(version.snapshot or {}))

    if profile_id:
        profile = (await db.execute(
            select(EvalMetricProfile).where(
                EvalMetricProfile.id == int(profile_id))
        )).scalar_one_or_none()
        if profile is None:
            raise ValueError("Metric Profile 不存在")
        version = await latest_profile_version(db, profile.id)
        if version is None:
            raise ValueError("Metric Profile 尚未发布版本")
        return profile, version, parse_profile_snapshot(dict(version.snapshot or {}))

    default_key = str(getattr(
        settings, "EVALUATION_DEFAULT_METRIC_PROFILE_KEY", "") or
        DEFAULT_PROFILE_KEY).strip()
    if get_builtin_profile(default_key) is None:
        default_key = DEFAULT_PROFILE_KEY
    key = TASK_TYPE_PROFILE.get((task_type or "").strip(), default_key)
    profile, version = await ensure_builtin_profile_version(
        db, key, created_by=created_by)
    return profile, version, parse_profile_snapshot(dict(version.snapshot or {}))


async def publish_profile_version(
    db: AsyncSession,
    profile: EvalMetricProfile,
    snapshot_payload: Dict[str, Any],
    *,
    created_by: Optional[int] = None,
) -> EvalMetricProfileVersion:
    """发布用户 Profile 版本：校验 Schema、计算 digest、追加历史版本。"""
    latest = await latest_profile_version(db, profile.id)
    version_no = (latest.version_no + 1) if latest else 1
    data = dict(snapshot_payload or {})
    data.update({
        "key": profile.key,
        "version": version_no,
        "name": data.get("name") or profile.name,
        "description": data.get("description") or profile.description or "",
    })
    parsed = MetricProfileSnapshot.model_validate(data)
    snapshot = parsed.to_snapshot()
    row = EvalMetricProfileVersion(
        profile_id=profile.id,
        version_no=version_no,
        snapshot=snapshot,
        digest=snapshot["digest"],
        created_by=created_by,
    )
    db.add(row)
    await db.flush()
    return row


def profile_dict(profile: EvalMetricProfile,
                 version: Optional[EvalMetricProfileVersion] = None) -> Dict[str, Any]:
    return {
        "id": profile.id,
        "key": profile.key,
        "name": profile.name,
        "description": profile.description or "",
        "task_types": list(profile.task_types or []),
        "is_active": bool(profile.is_active),
        "builtin": bool(profile.builtin),
        "latest_version": version_brief(version) if version else None,
        "created_at": profile.created_at.isoformat() if profile.created_at else None,
        "updated_at": profile.updated_at.isoformat() if profile.updated_at else None,
    }


def version_brief(version: EvalMetricProfileVersion) -> Dict[str, Any]:
    snapshot = dict(version.snapshot or {})
    return {
        "id": version.id,
        "profile_id": version.profile_id,
        "version_no": version.version_no,
        "digest": version.digest,
        "metrics_count": len(snapshot.get("metrics") or []),
        "published_at": (version.published_at.isoformat()
                         if version.published_at else None),
    }
