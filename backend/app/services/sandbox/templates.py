"""Sandbox 运行环境模板（任务书 §5.1）。

模板把「资源规格」与「运行环境」分离：资源档位决定 CPU/内存，模板决定镜像、
浏览器、桌面和容器安全配置。模板由服务端按配置选择，Agent / 用户不能传入镜像。
"""
from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.sandbox import SandboxRuntimeTemplate

logger = logging.getLogger("ai_plat.sandbox.templates")

TEMPLATE_BASIC = "workspace-basic"
TEMPLATE_BROWSER = "computer-browser"
TEMPLATE_FULL = "computer-full"

# 第一阶段固定三档；后续新增模板只需在 DEFAULT_TEMPLATES 注册并保持版本化。
DEFAULT_TEMPLATES = (
    {
        "name": TEMPLATE_BASIC,
        "version": 1,
        "display_name": "基础工作区（Shell / Files）",
        "description": "不启动桌面与项目内浏览器，保持现有轻量 Sandbox 行为。",
        "image_setting": "SANDBOX_IMAGE",
        "capabilities": {"shell": True, "files": True},
        "browser_enabled": False,
        "desktop_enabled": False,
        "computer_use_enabled": False,
        "shm_size_bytes": 64 * 1024 * 1024,
        "security_profile": {
            "read_only_rootfs": True,
            "tmpfs_exec_paths": [
                "/home/sandbox/.npm", "/home/sandbox/.npm-global",
                "/home/sandbox/.cache", "/home/sandbox/.local",
            ],
        },
    },
    {
        "name": TEMPLATE_BROWSER,
        "version": 1,
        "display_name": "Computer（Browser / CDP / Browser UI）",
        "description": "项目内 Chromium + CDP + Browser UI，不启动完整桌面。",
        "image_setting": "COMPUTER_IMAGE",
        "capabilities": {
            "shell": True, "files": True, "browser": True,
            "browser_ui": True, "cdp": True,
        },
        "browser_enabled": True,
        "desktop_enabled": False,
        "computer_use_enabled": False,
        "shm_size_bytes_setting": "COMPUTER_BROWSER_SHM_BYTES",
        "security_profile": {
            "read_only_rootfs": False,
            "writable_paths": [
                "/home/gem/.config", "/home/gem/.cache",
                "/home/gem/.local", "/tmp",
            ],
            "browser_profile_mount": "/home/gem/.config",
            "aio_port": 8080,
            "env": {
                "HOME": "/home/gem",
                "NPM_CONFIG_PREFIX": "/home/gem/.npm-global",
                "BROWSER_DOWNLOAD_DIR": "/workspace/browser-downloads",
            },
        },
    },
    {
        "name": TEMPLATE_FULL,
        "version": 1,
        "display_name": "Computer Full（Browser + Desktop + Computer Use）",
        "description": "在 Browser 模板上增加 Xvnc / XFCE / noVNC / Computer Use。",
        "image_setting": "COMPUTER_IMAGE",
        "capabilities": {
            "shell": True, "files": True, "browser": True, "browser_ui": True,
            "cdp": True, "desktop": True, "vnc": True, "computer_use": True,
        },
        "browser_enabled": True,
        "desktop_enabled": True,
        "computer_use_enabled": True,
        "shm_size_bytes_setting": "COMPUTER_FULL_SHM_BYTES",
        "security_profile": {
            "read_only_rootfs": False,
            "writable_paths": [
                "/home/gem/.config", "/home/gem/.cache",
                "/home/gem/.local", "/tmp", "/run",
            ],
            "browser_profile_mount": "/home/gem/.config",
            "aio_port": 8080,
            "desktop": True,
            "env": {
                "HOME": "/home/gem",
                "NPM_CONFIG_PREFIX": "/home/gem/.npm-global",
                "BROWSER_DOWNLOAD_DIR": "/workspace/browser-downloads",
            },
        },
    },
)


def template_image() -> str:
    """模板镜像（Digest 固定时返回 ``image@sha256:...``）。"""
    image = (settings.COMPUTER_IMAGE or "").strip()
    digest = (settings.COMPUTER_IMAGE_DIGEST or "").strip()
    if digest and "@" not in image:
        return f"{image}@{digest}"
    return image


def _template_defaults(item: dict) -> dict:
    image = getattr(settings, item["image_setting"], "") or ""
    digest = (settings.COMPUTER_IMAGE_DIGEST or "").strip()
    if item["image_setting"] == "COMPUTER_IMAGE":
        image = template_image()
        if not digest and "@sha256:" in image:
            digest = "sha256:" + image.split("@sha256:", 1)[1]
    shm = item.get("shm_size_bytes")
    if item.get("shm_size_bytes_setting"):
        shm = int(getattr(settings, item["shm_size_bytes_setting"]))
    return {
        "name": item["name"],
        "version": int(item["version"]),
        "display_name": item["display_name"],
        "description": item["description"],
        "image": image,
        "image_digest": digest or None if item["image_setting"] == "COMPUTER_IMAGE" else None,
        "runtime_type": "docker",
        "capabilities_json": {"declared": dict(item["capabilities"])},
        "browser_enabled": bool(item["browser_enabled"]),
        "desktop_enabled": bool(item["desktop_enabled"]),
        "computer_use_enabled": bool(item["computer_use_enabled"]),
        "shm_size_bytes": int(shm or 64 * 1024 * 1024),
        "security_profile": dict(item["security_profile"]),
        "enabled": True,
    }


async def ensure_default_templates(db: AsyncSession) -> None:
    """幂等播种模板（不覆盖管理员已修改的镜像与安全配置）。"""
    existing = {
        (row.name, int(row.version))
        for row in (await db.execute(select(SandboxRuntimeTemplate))).scalars().all()
    }
    for item in DEFAULT_TEMPLATES:
        if (item["name"], int(item["version"])) in existing:
            continue
        try:
            async with db.begin_nested():
                db.add(SandboxRuntimeTemplate(**_template_defaults(item)))
                await db.flush()
        except IntegrityError:
            # 多 Worker 并发播种：其他进程已完成该模板
            continue


async def select_template(
    db: AsyncSession, name: Optional[str] = None,
) -> Optional[SandboxRuntimeTemplate]:
    """按名称取最高版本的启用模板；不存在返回 None（旧 Sandbox 兼容）。"""
    target = (name or settings.SANDBOX_RUNTIME_TEMPLATE or TEMPLATE_BASIC).strip()
    if not target:
        return None
    return (await db.execute(
        select(SandboxRuntimeTemplate)
        .where(
            SandboxRuntimeTemplate.name == target,
            SandboxRuntimeTemplate.enabled.is_(True),
        )
        .order_by(SandboxRuntimeTemplate.version.desc())
        .limit(1)
    )).scalars().first()


def template_payload(template: Optional[SandboxRuntimeTemplate]) -> dict:
    """Job / Runner 使用的模板白名单字段（不接受前端覆盖）。"""
    if template is None:
        return {}
    return {
        "id": int(template.id),
        "name": template.name,
        "version": int(template.version),
        "image": template.image,
        "image_digest": template.image_digest,
        "runtime_type": template.runtime_type,
        "capabilities": dict((template.capabilities_json or {}).get("declared") or {}),
        "browser_enabled": bool(template.browser_enabled),
        "desktop_enabled": bool(template.desktop_enabled),
        "computer_use_enabled": bool(template.computer_use_enabled),
        "shm_size_bytes": int(template.shm_size_bytes or 0),
        "security_profile": dict(template.security_profile or {}),
    }


def declared_capabilities(template: Optional[SandboxRuntimeTemplate]) -> dict:
    if template is None:
        return {"shell": True, "files": True}
    return dict((template.capabilities_json or {}).get("declared") or {})
