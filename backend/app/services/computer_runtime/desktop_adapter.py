"""Desktop 适配：noVNC / 桌面状态与键鼠操作（任务书 §7.4 / §7.5）。"""
from __future__ import annotations

import base64
import re
import shlex
import uuid

from . import aio_client
from .exceptions import ComputerCapabilityUnavailable, ComputerNotReady, ComputerRuntimeError

DISPLAY = ":99"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_KEY_RE = re.compile(r"^[A-Za-z0-9+_\-]{1,40}$")
_ACTIONS = {"click", "double_click", "move", "type", "key", "scroll"}


def _int_in(value, name: str, low: int, high: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ComputerRuntimeError(f"桌面操作参数 {name} 必须是整数") from exc
    if not low <= parsed <= high:
        raise ComputerRuntimeError(f"桌面操作参数 {name} 超出范围 {low}..{high}")
    return parsed


def build_action_command(
    action: str, *,
    x: int | None = None, y: int | None = None, button: int = 1,
    text: str = "", key: str = "", amount: int = 3, direction: str = "down",
) -> str:
    """只生成白名单 xdotool 命令；任何参数都不直接拼进 shell。"""
    action = str(action or "")
    if action not in _ACTIONS:
        raise ComputerRuntimeError(f"不支持的桌面操作：{action}")
    if action in ("click", "double_click", "move"):
        pos_x = _int_in(x, "x", 0, 10000)
        pos_y = _int_in(y, "y", 0, 10000)
        if action == "move":
            return f"DISPLAY={DISPLAY} xdotool mousemove --sync {pos_x} {pos_y}"
        btn = _int_in(button, "button", 1, 3)
        if action == "double_click":
            return (
                f"DISPLAY={DISPLAY} xdotool mousemove --sync {pos_x} {pos_y} "
                f"click --repeat 2 --delay 100 {btn}"
            )
        return (
            f"DISPLAY={DISPLAY} xdotool mousemove --sync {pos_x} {pos_y} click {btn}"
        )
    if action == "type":
        value = str(text or "")
        if not value or len(value) > 2000:
            raise ComputerRuntimeError("桌面输入文本长度必须在 1..2000")
        if any(char in value for char in ("\x00", "\n", "\r")):
            raise ComputerRuntimeError("桌面输入文本不支持控制字符/换行")
        return f"DISPLAY={DISPLAY} xdotool type --delay 20 -- {shlex.quote(value)}"
    if action == "key":
        value = str(key or "")
        if not _KEY_RE.match(value):
            raise ComputerRuntimeError("桌面按键必须是字母/数字/+/-/_ 组合，长度 1..40")
        return f"DISPLAY={DISPLAY} xdotool key --clearmodifiers {shlex.quote(value)}"
    count = _int_in(amount, "amount", 1, 20)
    if direction not in ("up", "down"):
        raise ComputerRuntimeError("桌面滚动方向必须是 up 或 down")
    button_code = 4 if direction == "up" else 5
    prefix = ""
    if x is not None and y is not None:
        pos_x = _int_in(x, "x", 0, 10000)
        pos_y = _int_in(y, "y", 0, 10000)
        prefix = f"mousemove --sync {pos_x} {pos_y} "
    return f"DISPLAY={DISPLAY} xdotool {prefix}click --repeat {count} {button_code}"


async def _run(sandbox_id: int, command: str, timeout: float = 60.0) -> dict:
    data = await aio_client.exec_command(
        sandbox_id, command, cwd="/workspace", timeout=timeout,
    )
    return data if isinstance(data, dict) else {}


async def screenshot(sandbox_id: int) -> dict:
    # AIO /v1/bash/exec 会把 stdout 截断到 50KB，1280x1024 PNG 的 base64
    # 通常超过该上限。先把截图落盘，再用文件 API 读取完整 base64。
    token = uuid.uuid4().hex
    png_path = f"/tmp/gap-desktop-{token}.png"
    b64_path = f"/tmp/gap-desktop-{token}.b64"
    await _run(
        sandbox_id,
        f"DISPLAY={DISPLAY} import -window root {png_path} && "
        f"base64 -w0 {png_path} > {b64_path}",
        timeout=90.0,
    )
    try:
        data = await aio_client.read_file(sandbox_id, b64_path)
        encoded = str((data or {}).get("content") or "").strip()
    finally:
        try:
            await _run(
                sandbox_id, f"rm -f {png_path} {b64_path}", timeout=15.0)
        except Exception:  # noqa: BLE001 清理失败不影响截图
            pass
    if not encoded:
        raise ComputerRuntimeError("桌面截图失败：未返回图像数据")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise ComputerRuntimeError(f"桌面截图返回非法 base64：{exc}") from exc
    if raw[:8] != _PNG_MAGIC:
        raise ComputerRuntimeError("桌面截图不是 PNG")
    return {
        "mime": "image/png",
        "image_base64": encoded,
        "bytes": len(raw),
        "source": "computer_desktop",
    }


async def action(sandbox_id: int, action_name: str, **params) -> dict:
    command = build_action_command(action_name, **params)
    data = await _run(sandbox_id, command, timeout=60.0)
    exit_code = data.get("exit_code")
    if exit_code not in (0, None):
        raise ComputerRuntimeError(
            f"桌面操作失败（exit={exit_code}）："
            f"{str(data.get('stderr') or data.get('stdout') or '')[:300]}"
        )
    return {
        "action": action_name,
        "exit_code": exit_code,
        "stdout": str(data.get("stdout") or "")[:1000],
        "display": DISPLAY,
    }


async def status(sandbox_id: int) -> dict:
    try:
        html = await aio_client.vnc_index(sandbox_id)
    except (ComputerCapabilityUnavailable, ComputerNotReady) as exc:
        return {"available": False, "reason": str(exc)[:300]}
    except ComputerRuntimeError as exc:
        # 页面存在但要求票据时仍视为桌面可用
        return {"available": True, "healthy": False, "reason": str(exc)[:300]}
    text = (html or "").lower()
    healthy = "novnc" in text or "vnc" in text
    return {
        "available": True,
        "healthy": healthy,
        "protocol": "novnc",
        "reason": "" if healthy else "noVNC 页面内容异常",
    }


def desktop_ws_path() -> str:
    """平台网关中的桌面 WebSocket 相对路径（由访问票据保护）。"""
    return "vnc/websockify"
