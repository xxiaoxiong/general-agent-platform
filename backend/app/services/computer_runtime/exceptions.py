"""Computer Runtime 异常（API / Tool / Reconciler 统一映射）。"""
from __future__ import annotations


class ComputerRuntimeError(Exception):
    """Computer Runtime 基础异常。"""

    status_code = 400
    code = "computer_runtime_error"


class ComputerDisabled(ComputerRuntimeError):
    status_code = 403
    code = "computer_runtime_disabled"


class ComputerNotFound(ComputerRuntimeError):
    status_code = 404
    code = "computer_not_found"


class ComputerNotReady(ComputerRuntimeError):
    status_code = 409
    code = "computer_not_ready"


class ComputerCapabilityUnavailable(ComputerRuntimeError):
    status_code = 409
    code = "computer_capability_unavailable"


class ComputerGenerationStale(ComputerRuntimeError):
    """Run / 会话绑定的 Generation 已过期（容器已重建）。"""

    status_code = 409
    code = "computer_generation_stale"


class ComputerAccessDenied(ComputerRuntimeError):
    status_code = 403
    code = "computer_access_denied"
