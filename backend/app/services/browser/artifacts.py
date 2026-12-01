"""浏览器下载 / 截图 / 上传文件的平台交付物管理（任务书 §10）。

- 下载文件写入平台受控目录：项目会话写 ``/workspace/browser-downloads/``，
  存量会话写会话工作区 ``browser-downloads/``（文件面板可见）；
- 文件大小 / 数量受限，文件名清洗（禁止路径穿越、控制字符）；
- 不自动执行下载文件；
- 上传只读取当前用户有权限的会话工作区文件，禁止任意宿主机路径。
"""
from __future__ import annotations

import hashlib
import logging
import mimetypes
import os
import re
import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.browser import BrowserDownload

logger = logging.getLogger("ai_plat.browser.artifacts")

_UNSAFE_NAME = re.compile(r"[^\w.\-\u4e00-\u9fff]+", re.UNICODE)


class BrowserArtifactError(Exception):
    code = "browser_artifact_error"


def safe_filename(name: str) -> str:
    """清洗下载/上传文件名：只保留基名与安全字符。"""
    base = os.path.basename((name or "").replace("\\", "/")).strip()
    base = _UNSAFE_NAME.sub("_", base).strip("._")
    if not base:
        base = f"download-{uuid.uuid4().hex[:8]}"
    return base[:180]


def max_download_bytes() -> int:
    return max(1, int(settings.BROWSER_MAX_DOWNLOAD_MB)) * 1024 * 1024


def max_upload_bytes() -> int:
    return max(1, int(settings.BROWSER_MAX_UPLOAD_MB)) * 1024 * 1024


def session_workspace_root(user_id: int, agent_id: Optional[int], session_id: Optional[int]) -> str:
    from app.services.agent_runtime.backends import workspace_root

    return workspace_root(user_id, int(agent_id or 0), session_id)


def artifact_dir(user_id: int, run_id: str) -> str:
    base = os.path.abspath(settings.BROWSER_ARTIFACT_DIR or "./data/browser_artifacts")
    path = os.path.join(base, str(user_id), safe_filename(run_id or "standalone"))
    os.makedirs(path, exist_ok=True)
    return path


def save_screenshot(user_id: int, run_id: str, data: bytes) -> dict[str, Any]:
    """保存截图到受控目录，返回路径 / 大小 / SHA256（不返回 Base64）。"""
    if not data:
        raise BrowserArtifactError("截图为空")
    if len(data) > max_download_bytes():
        raise BrowserArtifactError("截图超过大小限制")
    filename = f"screenshot-{datetime.utcnow().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}.png"
    path = os.path.join(artifact_dir(user_id, run_id), filename)
    with open(path, "wb") as handle:
        handle.write(data)
    return {
        "path": path,
        "name": filename,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "mime": "image/png",
    }


async def save_download(
    db: AsyncSession,
    *,
    session_id: str,
    user_id: int,
    run_id: Optional[str],
    agent_id: Optional[int],
    chat_session_id: Optional[int],
    project_id: Optional[int],
    filename: str,
    mime: str,
    data: bytes,
) -> dict[str, Any]:
    """把 Browser Service 的真实下载写入会话工作区并登记交付物记录。"""
    if not data:
        raise BrowserArtifactError("下载文件为空")
    if len(data) > max_download_bytes():
        raise BrowserArtifactError(
            f"下载文件超过上限（{settings.BROWSER_MAX_DOWNLOAD_MB}MB）"
        )
    name = safe_filename(filename or "download.bin")
    content_type = (mime or mimetypes.guess_type(name)[0] or "application/octet-stream").split(";")[0]
    digest = hashlib.sha256(data).hexdigest()
    relative = f"browser-downloads/{name}"
    storage_path = ""
    if project_id and settings.SANDBOX_ENABLED:
        from app.services.sandbox import agent_client

        try:
            from app.services.tools.sandbox_tools import resolve_sandbox

            ref = await resolve_sandbox(
                int(project_id), user_id=user_id, min_role="viewer", wait_seconds=10.0,
            )
            import base64 as _b64

            await agent_client.write_file(
                ref.sandbox_id, f"/workspace/{relative}",
                _b64.b64encode(data).decode("ascii"), encoding="base64",
            )
            storage_path = relative
        except Exception as exc:  # noqa: BLE001 Sandbox 不可用时不冒充成功
            logger.info("浏览器下载写入 Sandbox 失败 session=%s: %s", session_id, exc)
            raise BrowserArtifactError("Sandbox 工作区不可用，下载文件未能保存") from exc
    else:
        root = session_workspace_root(user_id, agent_id, chat_session_id)
        target_dir = os.path.join(root, "browser-downloads")
        os.makedirs(target_dir, exist_ok=True)
        absolute = os.path.realpath(os.path.join(target_dir, name))
        if not absolute.startswith(os.path.realpath(target_dir) + os.sep):
            raise BrowserArtifactError("下载文件路径非法")
        with open(absolute, "wb") as handle:
            handle.write(data)
        storage_path = relative

    row = BrowserDownload(
        session_id=session_id,
        user_id=user_id,
        run_id=run_id,
        filename=name,
        mime=content_type,
        size=len(data),
        sha256=digest,
        storage_path=storage_path,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return {
        "id": row.id,
        "filename": name,
        "size": len(data),
        "mime": content_type,
        "sha256": digest,
        "path": relative,
        "download_url": f"/api/v2/browser/sessions/{session_id}/downloads/{row.id}",
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def resolve_upload_path(
    *, user_id: int, agent_id: Optional[int], chat_session_id: Optional[int],
    project_id: Optional[int], relative_path: str,
) -> tuple[str, str]:
    """校验上传来源路径（仅允许会话工作区内的相对路径）。

    返回 (kind, resolved)：kind = ``sandbox`` (返回虚拟路径) / ``host`` (返回绝对路径)。
    项目会话由调用方用 Sandbox 读取，此处只做路径规范化。
    """
    rel = str(relative_path or "").strip().replace("\\", "/")
    if rel.startswith("/workspace/"):
        rel = rel[len("/workspace/"):]
    if not rel or rel.startswith("/") or ".." in rel.split("/"):
        raise BrowserArtifactError("上传来源必须是会话工作区内的相对路径")
    if project_id and settings.SANDBOX_ENABLED:
        return "sandbox", rel
    root = os.path.realpath(session_workspace_root(user_id, agent_id, chat_session_id))
    target = os.path.realpath(os.path.join(root, rel))
    if not (target == root or target.startswith(root + os.sep)):
        raise BrowserArtifactError("上传来源路径越界")
    if not os.path.isfile(target):
        raise BrowserArtifactError(f"上传来源文件不存在：{rel}")
    if os.path.getsize(target) > max_upload_bytes():
        raise BrowserArtifactError(f"上传文件超过上限（{settings.BROWSER_MAX_UPLOAD_MB}MB）")
    return "host", target


async def read_upload_bytes(
    *, user_id: int, agent_id: Optional[int], chat_session_id: Optional[int],
    project_id: Optional[int], relative_path: str,
) -> tuple[bytes, str]:
    """读取授权工作区文件内容（项目会话走 Sandbox agent_client）。"""
    kind, resolved = resolve_upload_path(
        user_id=user_id, agent_id=agent_id, chat_session_id=chat_session_id,
        project_id=project_id, relative_path=relative_path,
    )
    name = os.path.basename(resolved)
    if kind == "sandbox":
        import base64 as _b64

        from app.services.sandbox import agent_client
        from app.services.tools.sandbox_tools import resolve_sandbox

        ref = await resolve_sandbox(
            int(project_id or 0), user_id=user_id, min_role="viewer", wait_seconds=10.0,
        )
        payload = await agent_client.read_raw(ref.sandbox_id, f"/workspace/{resolved}")
        content = str(payload.get("content_b64") or "")
        try:
            data = _b64.b64decode(content)
        except Exception as exc:  # noqa: BLE001 非法内容不得当作可用文件
            raise BrowserArtifactError("Sandbox 文件内容读取失败") from exc
        if len(data) > max_upload_bytes():
            raise BrowserArtifactError(f"上传文件超过上限（{settings.BROWSER_MAX_UPLOAD_MB}MB）")
        return data, name
    with open(resolved, "rb") as handle:
        data = handle.read(max_upload_bytes() + 1)
    if len(data) > max_upload_bytes():
        raise BrowserArtifactError(f"上传文件超过上限（{settings.BROWSER_MAX_UPLOAD_MB}MB）")
    return data, name
