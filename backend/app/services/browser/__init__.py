"""Browser Automation Runtime Control Plane（Backend）。

对外导出仅包含服务端入口；模型/前端不能直接调用 Browser Service。
"""
from .contracts import BrowserActionRequest, BrowserActionResult, BrowserSnapshot
from .session_service import (
    BrowserAccessDenied, BrowserAgentDisabled, BrowserConfirmationRequired,
    BrowserQuotaExceeded, BrowserSessionError, BrowserSessionExpired,
    BrowserSessionInterrupted, BrowserSessionNotFound, close_run_sessions,
    close_session, create_session, get_session, list_user_sessions,
    session_view,
)

__all__ = [
    "BrowserActionRequest", "BrowserActionResult", "BrowserSnapshot",
    "BrowserSessionError", "BrowserSessionNotFound", "BrowserSessionExpired",
    "BrowserSessionInterrupted", "BrowserAgentDisabled", "BrowserAccessDenied",
    "BrowserConfirmationRequired", "BrowserQuotaExceeded",
    "create_session", "get_session", "session_view", "list_user_sessions",
    "close_session", "close_run_sessions",
]
