"""能力探测：declared / available / healthy 三层（任务书 §5.3）。

- ``declared``：模板声明能力（数据库模板快照）；
- ``available``：Daemon 实际暴露的能力（HTTP 探测）；
- ``healthy``：通过健康检查的能力。

可选组件不可用时只降级对应能力，Basic Shell / Files 不整体失效。
"""
from __future__ import annotations

import logging
from typing import Optional

from app.models.sandbox import SandboxInstance
from app.services.sandbox import agent_client

from . import aio_client
from .exceptions import ComputerCapabilityUnavailable, ComputerNotReady, ComputerRuntimeError
from .models import iso_now

logger = logging.getLogger("ai_plat.computer.capabilities")


def _state(*, status: str, version: str = "", error: str = "") -> dict:
    return {
        "status": status,
        "version": version,
        "error": (error or "")[:500],
        "probed_at": iso_now(),
    }


async def _probe_agent(sandbox_id: int) -> tuple[bool, str]:
    try:
        data = await agent_client.health(sandbox_id)
        version = str((data or {}).get("version") or "")
        return True, version
    except Exception as exc:  # noqa: BLE001 探测失败只降级能力
        return False, str(exc)


async def _probe_browser(sandbox_id: int) -> tuple[bool, bool, str, str]:
    """返回 (available, healthy, version, error)。"""
    try:
        info = await aio_client.browser_info(sandbox_id)
    except (ComputerCapabilityUnavailable, ComputerNotReady) as exc:
        return False, False, "", str(exc)
    except ComputerRuntimeError as exc:
        return True, False, "", str(exc)
    cdp_url = str(
        (info or {}).get("cdp_url")
        or (info or {}).get("cdpUrl")
        or ((info or {}).get("data") or {}).get("cdp_url")
        or ""
    )
    version = str((info or {}).get("version") or "")
    if cdp_url:
        return True, True, version, ""
    return True, False, version, "CDP 地址不可用"


async def _probe_vnc(sandbox_id: int) -> tuple[bool, bool, str]:
    try:
        html = await aio_client.vnc_index(sandbox_id)
    except ComputerCapabilityUnavailable as exc:
        return False, False, str(exc)
    except ComputerNotReady as exc:
        return False, False, str(exc)
    except ComputerRuntimeError as exc:
        # 服务存在但可能要求票据：只要不是连接失败就按可用处理
        return True, False, str(exc)
    text = (html or "").lower()
    healthy = "novnc" in text or "vnc" in text
    return True, healthy, "" if healthy else "noVNC 页面内容异常"


def summarize_health(
    declared: dict, available: dict, healthy: dict,
) -> str:
    """将能力状态汇总为 runtime_health_status。"""
    basic = any(healthy.get(name, {}).get("status") == "available"
                for name in ("shell", "files"))
    if not basic:
        return "unhealthy"
    expected = [
        name for name, enabled in (declared or {}).items()
        if enabled and name not in ("shell", "files")
    ]
    if not expected:
        return "healthy"
    degraded = [
        name for name in expected
        if healthy.get(name, {}).get("status") != "available"
    ]
    return "degraded" if degraded else "healthy"


async def probe(sandbox: SandboxInstance, declared: Optional[dict] = None) -> dict:
    """探测能力并返回可持久化快照。"""
    declared = dict(declared or {})
    available: dict = {}
    healthy: dict = {}

    agent_ok, agent_error = await _probe_agent(int(sandbox.id))
    for name in ("shell", "files"):
        if not declared.get(name, True):
            continue
        state = _state(
            status="available" if agent_ok else "unavailable",
            error="" if agent_ok else agent_error,
        )
        available[name] = state
        healthy[name] = state

    if declared.get("browser") or declared.get("cdp") or declared.get("browser_ui"):
        ok, browser_healthy, version, error = await _probe_browser(int(sandbox.id))
        for name in ("browser", "browser_ui", "cdp"):
            if not declared.get(name):
                continue
            state = _state(
                status=("available" if browser_healthy else "unavailable")
                if ok else "unavailable",
                version=version,
                error=error,
            )
            available[name] = state
            healthy[name] = state

    if declared.get("desktop") or declared.get("vnc"):
        ok, vnc_healthy, error = await _probe_vnc(int(sandbox.id))
        for name in ("desktop", "vnc"):
            if not declared.get(name):
                continue
            state = _state(
                status="available" if (ok and vnc_healthy) else "unavailable",
                error=error,
            )
            available[name] = state
            healthy[name] = state

    if declared.get("computer_use"):
        # Computer Use 依赖桌面可用；没有独立 Daemon 接口时按桌面健康状态推导
        desktop = healthy.get("desktop") or {}
        state = _state(
            status="available" if desktop.get("status") == "available" else "unavailable",
            error="" if desktop.get("status") == "available" else "桌面不可用",
        )
        available["computer_use"] = state
        healthy["computer_use"] = state

    return {
        "declared": declared,
        "available": available,
        "healthy": healthy,
        "probed_at": iso_now(),
        "health": summarize_health(declared, available, healthy),
    }


def capability_enabled(snapshot: Optional[dict], name: str) -> bool:
    """从持久化快照判断能力是否可用（无快照时按未知=不可用）。"""
    if not snapshot:
        return False
    healthy = snapshot.get("healthy") or {}
    return (healthy.get(name) or {}).get("status") == "available"
