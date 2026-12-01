"""Browser 安全边界：ToolPolicy / 风险登记 / 工具注入收敛 / Egress / 控制权。"""
from __future__ import annotations

import socket

import pytest

from app.browser_service.egress import EgressPolicy, EgressPolicyError
from app.browser_service.manager import (
    BrowserManager, BrowserPolicyBlocked, BrowserSession,
)
from app.services.agent_runtime.tools.adapter import _NET_TARGET_PARAMS
from app.services.agent_runtime.tools.classification import (
    CLASS_READ_ONLY, get_side_effect_contract,
)
from app.services.agent_runtime.tools.policy import ToolPolicy, get_tool_risk
from app.services.tools import BROWSER_TOOL_NAMES, get_tool_by_name
from app.services.tools.browser_tools import BROWSER_HITL_TOOLS


def test_all_browser_tools_are_risk_registered():
    for name in BROWSER_TOOL_NAMES:
        assert get_tool_risk(name) is not None, f"{name} 未登记风险"


def test_high_risk_browser_tools_require_approval():
    for name in BROWSER_HITL_TOOLS:
        assert get_tool_risk(name).requires_approval is True


def test_browser_read_tools_are_read_only_contract():
    for name in ("browser_search", "browser_snapshot", "browser_screenshot", "browser_tabs",
                 "browser_wait", "browser_scroll", "browser_navigate", "browser_download"):
        assert get_side_effect_contract(name).side_effect_class == CLASS_READ_ONLY


def test_browser_write_tools_are_non_idempotent():
    for name in ("browser_click", "browser_fill", "browser_press", "browser_select",
                 "browser_upload", "browser_confirm_action"):
        assert get_side_effect_contract(name).side_effect_class != CLASS_READ_ONLY


def test_net_target_params_cover_browser_navigation():
    assert _NET_TARGET_PARAMS["browser_open"] == ("url",)
    assert _NET_TARGET_PARAMS["browser_navigate"] == ("url",)


def test_get_tool_by_name_finds_browser_tools():
    spec = get_tool_by_name("browser_open")
    assert spec is not None and "url" in spec["parameters"]


def test_tool_policy_blocks_internal_browser_url():
    policy = ToolPolicy(allowed_tools=set(BROWSER_TOOL_NAMES), network_allowlist=[])
    with pytest.raises(Exception):
        policy.check_url("http://127.0.0.1:8080/")


def test_browser_tools_are_not_injected_when_disabled():
    from app.services.agent_runtime.service.config import ConfigMixin

    base = {"tools": ["browser_open", "browser_click", "calculator"]}
    specs = ConfigMixin._resolve_tool_specs(None, base)  # type: ignore[arg-type]
    names = {item["name"] for item in specs}
    assert "browser_open" not in names and "browser_click" not in names
    assert "calculator" in names


def test_browser_tools_injected_when_enabled():
    from app.services.agent_runtime.service.config import ConfigMixin

    specs = ConfigMixin._resolve_tool_specs(
        None, {"browser_enabled": True, "tools": ["calculator"]},  # type: ignore[arg-type]
    )
    names = {item["name"] for item in specs}
    assert "browser_open" in names and "browser_confirm_action" in names


def test_confirm_action_is_interrupt_tool_in_policy():
    policy = ToolPolicy(allowed_tools=set(BROWSER_TOOL_NAMES))
    policy.hitl_tools.update(BROWSER_HITL_TOOLS)
    assert policy.requires_approval("browser_confirm_action") is True
    assert policy.requires_approval("browser_upload") is True
    assert policy.requires_approval("browser_snapshot") is False


# ── Browser Service 进程内策略（不启动 Chromium）────────────────────────────

def test_manager_static_policy_blocks_private_targets(monkeypatch):
    monkeypatch.delenv("BROWSER_TEST_ALLOW_PRIVATE", raising=False)
    manager = BrowserManager()
    for url in ("http://127.0.0.1/", "http://localhost/", "http://10.1.2.3/",
                "http://169.254.169.254/", "http://mysql:3306/", "file:///etc/passwd"):
        with pytest.raises(BrowserPolicyBlocked):
            manager._check_agent_static(url)


def test_manager_allows_public_https(monkeypatch):
    monkeypatch.delenv("BROWSER_TEST_ALLOW_PRIVATE", raising=False)
    manager = BrowserManager()
    manager._check_agent_static("https://example.com/path")


def test_manager_preview_domain_only():
    manager = BrowserManager()
    assert manager._allowed_url("http://abc.preview.internal:8081/")
    assert not manager._allowed_url("https://example.com/")
    assert not manager._allowed_url("file:///tmp/x")


def test_agent_control_requires_lease_and_user_priority():
    manager = BrowserManager()
    session = BrowserSession(
        id="bs1", mode="agent", url="", viewport={"width": 800, "height": 600},
        context=None, tabs={}, active_tab_id="",
    )
    with pytest.raises(BrowserPolicyBlocked):
        manager._apply_agent_control(session, {})
    manager._apply_agent_control(session, {"expected_lease_version": 2})
    assert session.control_owner == "agent" and session.lease_version == 2
    with pytest.raises(BrowserPolicyBlocked):
        manager._apply_agent_control(session, {"expected_lease_version": 1})
    session.control_owner = "user"
    with pytest.raises(BrowserPolicyBlocked):
        manager._apply_agent_control(session, {"expected_lease_version": 3})


def test_set_control_clears_user_owner_on_release():
    """交还必须显式同步 Browser Service，否则 Agent 动作会被永久拒绝。"""
    manager = BrowserManager()
    session = BrowserSession(
        id="bs3", mode="agent", url="", viewport={"width": 800, "height": 600},
        context=None, tabs={}, active_tab_id="", control_owner="user",
        lease_version=4,
    )
    info = manager.set_control(session, owner="none", version=5)
    assert info["control_owner"] == "none"
    assert info["control_lease_version"] == 5
    with pytest.raises(BrowserPolicyBlocked):
        manager._apply_agent_control(session, {"expected_lease_version": 4})

    manager._apply_agent_control(session, {"expected_lease_version": 5})
    assert session.control_owner == "agent"
    # 旧版本同步不能把版本号回退（租约版本单调递增）
    info = manager.set_control(session, owner="none", version=3)
    assert info["control_lease_version"] == 5


def test_agent_session_not_reaped_by_short_idle():
    """Agent 会话在模型长时间写作（无浏览器动作、无观看客户端）时不能被短空闲回收。"""
    manager = BrowserManager()
    now = 10_000.0
    agent = BrowserSession(
        id="bs-agent", mode="agent", url="", viewport={"width": 800, "height": 600},
        context=None, tabs={}, active_tab_id="", created_at=now - 600,
        last_active=now - 900,
    )
    assert manager._should_reap(agent, now) is False
    agent.created_at = now - manager.session_ttl - 1
    assert manager._should_reap(agent, now) is True

    preview = BrowserSession(
        id="bs-preview", mode="preview", url="", viewport={"width": 800, "height": 600},
        context=None, tabs={}, active_tab_id="", created_at=now - 600,
        last_active=now - 900,
    )
    assert manager._should_reap(preview, now) is True
    preview.clients = {object()}
    assert manager._should_reap(preview, now) is False


def test_user_input_requires_user_lease():
    manager = BrowserManager()
    session = BrowserSession(
        id="bs2", mode="agent", url="", viewport={"width": 800, "height": 600},
        context=None, tabs={}, active_tab_id="", lease_version=5,
    )
    with pytest.raises(BrowserPolicyBlocked):
        manager._apply_user_input(session, {"type": "mouse", "control_owner": "user",
                                            "lease_version": 4})
    manager._apply_user_input(session, {"type": "mouse", "control_owner": "user",
                                        "lease_version": 5})
    assert session.control_owner == "user"


def test_screencast_captures_at_device_scale_and_quality():
    """画面按设备像素倍率采集，避免高分屏上把低分辨率帧放大发虚。"""
    import asyncio
    from types import SimpleNamespace

    manager = BrowserManager()
    manager.frame_quality = 80
    manager.device_scale_factor = 1.5
    calls: list[tuple[str, dict]] = []

    class FakeCdp:
        async def send(self, method: str, params: dict) -> None:
            calls.append((method, params))

    tab = SimpleNamespace(tab_id="tab_1", cdp=FakeCdp())
    session = BrowserSession(
        id="bs3", mode="agent", url="", viewport={"width": 800, "height": 600},
        context=None, tabs={"tab_1": tab}, active_tab_id="tab_1",
    )
    asyncio.run(manager._start_screencast(session))
    method, params = calls[-1]
    assert method == "Page.startScreencast"
    assert params["maxWidth"] == 1200
    assert params["maxHeight"] == 900
    assert params["quality"] == 80


# ── Egress Proxy 策略 ─────────────────────────────────────────────────────

def test_egress_blocks_internal_and_metadata(monkeypatch):
    monkeypatch.delenv("BROWSER_INTERNAL_ALLOWLIST", raising=False)
    policy = EgressPolicy()
    for host, port in (("127.0.0.1", 80), ("localhost", 443), ("10.0.0.1", 80),
                       ("169.254.169.254", 80), ("redis", 6379),
                       ("preview-proxy", 8081), ("service.internal", 443)):
        with pytest.raises(EgressPolicyError):
            policy.static_check(host, port)


def test_egress_allows_public(monkeypatch):
    policy = EgressPolicy()
    policy.static_check("example.com", 443)


@pytest.mark.asyncio
async def test_egress_dns_rebinding_is_rejected(monkeypatch):
    def _fake_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.0.10", port or 443))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    policy = EgressPolicy()
    with pytest.raises(EgressPolicyError):
        await policy.resolve("rebind.example.com", 443)


def test_egress_internal_allowlist_scoped(monkeypatch):
    monkeypatch.setenv("BROWSER_INTERNAL_ALLOWLIST", "intranet.local:8443")
    policy = EgressPolicy()
    policy.static_check("intranet.local", 8443)
    with pytest.raises(EgressPolicyError):
        policy.static_check("intranet.local", 443)
