"""Browser URL / 网络安全策略（SSRF / Scheme / 端口 / 内网授权）。"""
from __future__ import annotations

import socket

import pytest

from app.services.browser.policy import (
    BrowserPolicyError, BrowserUrlPolicy, check_preview_url, is_dangerous_action_text,
    browser_required,
    looks_like_browser_task, preview_token, preview_verification_required,
)


def _policy(**kwargs) -> BrowserUrlPolicy:
    return BrowserUrlPolicy(
        allowed_domains=kwargs.get("allowed_domains"),
        blocked_domains=kwargs.get("blocked_domains"),
        allowed_ports=kwargs.get("allowed_ports"),
        internal_allowlist=kwargs.get("internal_allowlist"),
    )


@pytest.mark.parametrize("url", [
    "file:///etc/passwd",
    "chrome://settings",
    "devtools://devtools/bundled/inspector.html",
    "ftp://example.com/file.txt",
    "javascript:alert(1)",
    "data:text/html,hello",
])
def test_non_http_schemes_are_rejected(url):
    with pytest.raises(BrowserPolicyError):
        _policy().check_static(url)


@pytest.mark.parametrize("url", [
    "https://user:pass@example.com/login",
    "https://example.com@127.0.0.1/",
])
def test_userinfo_is_rejected(url):
    with pytest.raises(BrowserPolicyError):
        _policy().check_static(url)


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/admin",
    "http://localhost:8080/",
    "http://[::1]/",
    "http://169.254.169.254/latest/meta-data/",
    "http://10.0.0.8/",
    "http://192.168.1.4/",
    "http://172.16.0.9/",
    "http://[fc00::1]/",
    "http://[fe80::1]/",
    "http://mysql:3306/",
    "http://backend:8000/",
    "http://preview-proxy:8081/",
    "http://metadata.google.internal/computeMetadata/v1/",
    "http://service.internal/",
    "http://intranet/",
])
def test_internal_targets_are_rejected(url):
    with pytest.raises(BrowserPolicyError):
        _policy().check_static(url)


def test_public_url_is_allowed():
    _policy().check_static("https://example.com/docs?q=1")


def test_allowed_domains_enforced():
    policy = _policy(allowed_domains=["example.com"])
    policy.check_static("https://docs.example.com/a")
    with pytest.raises(BrowserPolicyError):
        policy.check_static("https://example.org/a")


def test_blocked_domains_take_priority():
    policy = _policy(blocked_domains=["evil.com"])
    with pytest.raises(BrowserPolicyError):
        policy.check_static("https://sub.evil.com/path")


def test_port_allowlist():
    policy = _policy(allowed_ports={443})
    policy.check_static("https://example.com/a")
    with pytest.raises(BrowserPolicyError):
        policy.check_static("https://example.com:8443/a")


def test_internal_allowlist_is_exact_and_port_scoped():
    policy = _policy(internal_allowlist=["intranet.local:8443"], allowed_ports={443})
    policy.check_static("https://intranet.local:8443/")
    with pytest.raises(BrowserPolicyError):
        policy.check_static("https://intranet.local:9443/")
    with pytest.raises(BrowserPolicyError):
        policy.check_static("https://other.local:8443/")


@pytest.mark.asyncio
async def test_dns_rebinding_to_private_ip_is_rejected(monkeypatch):
    def _fake_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.9", port or 443))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    with pytest.raises(BrowserPolicyError) as exc:
        await _policy().check_navigation("https://rebind.example.com/a")
    assert "私网" in str(exc.value) or "内网" in str(exc.value)


@pytest.mark.asyncio
async def test_dns_failure_is_rejected(monkeypatch):
    def _fake_getaddrinfo(*args, **kwargs):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    with pytest.raises(BrowserPolicyError):
        await _policy().check_navigation("https://missing.example.com/")


@pytest.mark.asyncio
async def test_public_dns_result_is_allowed(monkeypatch):
    def _fake_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 443))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    await _policy().check_navigation("https://example.com/")


def test_preview_url_only_allows_preview_domain_and_port():
    check_preview_url("http://tok123.preview.internal:8081/", domain="preview.internal", port=8081)
    with pytest.raises(BrowserPolicyError):
        check_preview_url("https://example.com/", domain="preview.internal", port=8081)
    with pytest.raises(BrowserPolicyError):
        check_preview_url("http://tok.preview.internal:9999/", domain="preview.internal", port=8081)


@pytest.mark.parametrize("text", ["删除账号", "立即支付", "发送邮件", "Submit order", "Publish post"])
def test_dangerous_action_text(text):
    assert is_dangerous_action_text(text)


@pytest.mark.parametrize("text", ["上一页", "查看详情", "搜索", "Next page", "Sign in"])
def test_safe_action_text(text):
    assert not is_dangerous_action_text(text)


@pytest.mark.parametrize("text", [
    "帮我打开这个网站 https://example.com 看看价格",
    "登录网站后帮我填写表单",
    "点击按钮下载文件",
    "open the website and fill the form",
    # 直链 / 裸域名 + 交互动作（用户最常见表达）
    "打开 https://example.com 看看标题",
    "访问 example.com",
    "去 github.com 登录",
    "检查 https://example.com/path 的页面内容",
    # 只可能发生在网页的操作
    "帮我下单",
    "帮我订一张明天的火车票",
    "蹲一下这个商品，降价就抢购",
])
def test_browser_task_detection_positive(text):
    assert looks_like_browser_task(text)


@pytest.mark.parametrize("text", [
    "帮我总结一下这段文字",
    "写一个 Python 函数",
    "把这份 Word 转成 PDF",
    # 只贴链接但要求总结/转换：交给网页抓取或文档工具，不自动装配浏览器
    "总结 https://example.com 的核心观点",
    "把这个链接 https://example.com 转成 Markdown",
    "发送邮件给张三",
])
def test_browser_task_detection_negative(text):
    assert not looks_like_browser_task(text)


@pytest.mark.parametrize("text", [
    "帮我用内置浏览器查一下 agent swarm",
    "给我在浏览器中查查 agent swarm 相关资料",
    "我是说在内置浏览器中查找",
    "打开浏览器搜索一下",
    "use the browser to search agent swarm",
])
def test_browser_required_positive(text):
    assert browser_required(text)


@pytest.mark.parametrize("text", [
    "帮我搜索 agent swarm 相关资料",
    "总结一下这段文字",
    "浏览器自动化能力怎么配置",
])
def test_browser_required_negative(text):
    assert not browser_required(text)


@pytest.mark.parametrize("text", [
    "用内置浏览器验收项目首页",
    "打开项目页面并点击登录按钮验证",
    "在浏览器里预览 localhost:3000 的页面效果",
    "verify the project preview page in the browser",
])
def test_preview_verification_required_positive(text):
    assert preview_verification_required(text)


@pytest.mark.parametrize("text", [
    # 用浏览器做资料采集 + 用项目 shell 写文件，不是项目预览验收
    "请使用内置浏览器完成资料采集，用项目 shell 创建 research-notes.md",
    "用浏览器查一下 agent swarm",
    "帮我验证 example.com 是否可以访问",
])
def test_preview_verification_required_negative(text):
    assert not preview_verification_required(text)


def test_preview_token_recognizes_platform_preview_urls():
    """browser_open 的通用 URL 策略预检必须能识别平台项目预览地址。"""
    token = "4jcd9vqpr24syj6eegmoix2xwhi8okp6"
    assert preview_token(f"http://{token}.localhost:8081/todos") == token
    assert preview_token(f"http://{token}.preview.internal:8081/") == token
    assert preview_token(f"http://localhost:8081/p/{token}/index.html") == token
    assert preview_token("https://example.com/page") == ""
    assert preview_token("http://short.localhost:8081/") == ""


def test_preview_navigate_uses_preview_policy_not_agent_policy():
    """preview 会话的 navigate 必须走 Preview 白名单，不能被 Agent 内网策略拒绝。"""
    import asyncio
    from types import SimpleNamespace

    from app.browser_service.manager import BrowserManager, BrowserPolicyBlocked

    manager = BrowserManager.__new__(BrowserManager)
    manager.navigation_timeout = 5
    calls: list[tuple[str, str]] = []
    manager._check_agent_static = lambda url: calls.append(("agent", url))
    manager._allowed_url = lambda url: url.startswith("http://tok.preview.internal:8081")

    class _Page:
        async def goto(self, url, **_kwargs):
            calls.append(("goto", url))

    tab = SimpleNamespace(page=_Page(), invalidate=lambda: None)
    preview = SimpleNamespace(mode="preview")
    asyncio.run(manager._do_navigate(preview, tab, "http://tok.preview.internal:8081/"))
    assert calls == [("goto", "http://tok.preview.internal:8081/")]

    with pytest.raises(BrowserPolicyBlocked):
        asyncio.run(manager._do_navigate(preview, tab, "https://example.com/"))
    agent = SimpleNamespace(mode="agent")
    calls.clear()
    asyncio.run(manager._do_navigate(agent, tab, "https://example.com/"))
    assert calls[0] == ("agent", "https://example.com/")
