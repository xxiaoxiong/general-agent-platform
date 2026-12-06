"""Computer Gateway 策略与异常。"""
from __future__ import annotations

import re

COMPUTER_TICKET_PURPOSES = ("browser", "desktop", "terminal")

# 票据用途与可访问的 AIO 路径前缀（最小权限：票据不能跨用途访问其他 AIO API）
_PURPOSE_PATH_PREFIXES = {
    "browser": ("cdp/",),
    "desktop": ("vnc/",),
    "terminal": ("terminal", "static/", "v1/shell/ws"),
}

# 路径参数已由 ASGI 解码一次；这里拒绝二次编码的 ../ 与分隔符，避免上游再次解码
_ENCODED_TRAVERSAL = re.compile(r"%2e|%2f|%5c", re.IGNORECASE)


class ComputerGatewayError(Exception):
    status_code = 400
    code = "computer_gateway_error"


class ComputerTicketInvalid(ComputerGatewayError):
    status_code = 403
    code = "computer_ticket_invalid"


class ComputerControlConflict(ComputerGatewayError):
    status_code = 409
    code = "computer_control_conflict"


class ComputerLeaseStale(ComputerGatewayError):
    status_code = 409
    code = "computer_lease_stale"


def validate_purpose(purpose: str) -> None:
    if purpose not in COMPUTER_TICKET_PURPOSES:
        raise ComputerGatewayError(
            f"访问用途非法：{purpose}（允许 {', '.join(COMPUTER_TICKET_PURPOSES)}）"
        )


def _matches_prefix(normalized: str, prefix: str) -> bool:
    """按路径段匹配前缀，避免 ``terminalXYZ`` 命中 ``terminal``。"""
    if prefix.endswith("/"):
        base = prefix.rstrip("/")
        return normalized == base or normalized.startswith(prefix)
    return normalized == prefix or normalized.startswith(prefix + "/")


def validate_path(purpose: str, path: str) -> str:
    """票据用途只允许访问对应的 AIO 路径前缀（§9.1 最小权限）。"""
    raw = (path or "").replace("\\", "/")
    if _ENCODED_TRAVERSAL.search(raw):
        raise ComputerGatewayError(f"访问路径不允许编码的 ../ 或分隔符：/{raw}")
    segments = [item for item in raw.split("/") if item not in ("", ".")]
    if ".." in segments:
        raise ComputerGatewayError(f"访问路径不允许包含 ..：/{raw}")
    normalized = "/".join(segments)
    prefixes = _PURPOSE_PATH_PREFIXES.get(purpose, ())
    if not normalized or not any(
        _matches_prefix(normalized, prefix) for prefix in prefixes
    ):
        raise ComputerGatewayError(
            f"访问路径不属于用途 {purpose}：/{normalized}"
        )
    return normalized


def ticket_query_path(workspace_id: int, purpose: str) -> str:
    """平台网关路径（前端只访问该路径，不接触容器内部端口）。"""
    return f"/api/v2/computer/workspaces/{int(workspace_id)}/gateway/{purpose}"


def desktop_vnc_path() -> str:
    return "vnc/index.html"


def desktop_ws_path() -> str:
    return "vnc/websockify"
