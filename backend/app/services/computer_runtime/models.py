"""Computer Runtime 对外 DTO（不依赖具体 Daemon 实现）。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional


@dataclass
class CapabilityState:
    """单个能力状态（任务书 §5.3）。"""

    name: str
    status: str = "unknown"          # available / unavailable / unknown
    version: str = ""
    error: str = ""
    probed_at: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "status": self.status,
            "version": self.version,
            "error": self.error[:500] if self.error else "",
            "probed_at": self.probed_at,
        }


@dataclass
class ComputerSnapshot:
    """一台 Computer 的状态视图。"""

    workspace_id: int
    sandbox_id: Optional[int] = None
    sandbox_generation: Optional[int] = None
    template_name: str = ""
    template_version: Optional[int] = None
    image: str = ""
    image_digest: str = ""
    observed_state: str = ""
    runtime_health: str = "unknown"
    capabilities: dict = field(default_factory=dict)
    last_probe_at: Optional[str] = None
    container_ready: bool = False

    def to_dict(self) -> dict:
        return {
            "workspace_id": self.workspace_id,
            "sandbox_id": self.sandbox_id,
            "sandbox_generation": self.sandbox_generation,
            "template": {
                "name": self.template_name,
                "version": self.template_version,
                "image": self.image,
                "image_digest": self.image_digest,
            },
            "observed_state": self.observed_state,
            "runtime_health": self.runtime_health,
            "container_ready": self.container_ready,
            "capabilities": self.capabilities,
            "last_probe_at": self.last_probe_at,
        }


@dataclass
class CommandResult:
    operation_id: str = ""
    status: str = "succeeded"
    exit_code: Optional[int] = None
    stdout: str = ""
    stderr: str = ""
    truncated: bool = False
    duration_ms: int = 0

    def to_dict(self) -> dict:
        return {
            "operation_id": self.operation_id,
            "status": self.status,
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "truncated": self.truncated,
            "duration_ms": self.duration_ms,
        }


def iso_now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


def as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}
