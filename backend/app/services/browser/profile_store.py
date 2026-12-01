"""用户级 Browser Profile 存储接口（第一阶段预留，fail-closed）。

任务书 §5.2：第一阶段允许只使用临时 BrowserContext，不强制完成跨重启登录态
恢复，但数据模型与接口必须预留。这里明确 fail-closed：

- 未配置加密密钥时，任何“保存/恢复登录态”请求都被拒绝，不产生伪持久化；
- 接口只接受服务端传入的加密引用，模型永远拿不到 Cookie / Token；
- Profile 与用户强绑定，读取前必须重新校验 user_id。
"""
from __future__ import annotations

import os


class BrowserProfileDisabled(Exception):
    code = "browser_profile_disabled"


def profiles_enabled() -> bool:
    """是否启用 Profile 持久化（需要独立加密密钥，不能复用 SECRET_KEY）。"""
    return bool((os.getenv("BROWSER_PROFILE_ENCRYPTION_KEY") or "").strip())


def ensure_profiles_enabled() -> None:
    if not profiles_enabled():
        raise BrowserProfileDisabled(
            "浏览器 Profile 登录态持久化未启用：请配置独立的 "
            "BROWSER_PROFILE_ENCRYPTION_KEY 后再使用（当前只支持临时 Context）"
        )


def storage_state_ref(user_id: int, profile_id: str) -> str:
    """Profile 加密状态的存储引用（不含明文；路径按用户隔离）。"""
    ensure_profiles_enabled()
    base = os.path.abspath(
        os.getenv("BROWSER_PROFILE_STORAGE_DIR") or "./data/browser_profiles"
    )
    return os.path.join(base, str(int(user_id)), f"{profile_id}.enc")
