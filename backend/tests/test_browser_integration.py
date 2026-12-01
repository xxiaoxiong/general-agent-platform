"""真实 Chromium / Playwright 集成测试（任务书 §14.1）。

默认跳过；在安装 Playwright + Chromium 的环境执行：
    BROWSER_E2E=1 python -m pytest tests/test_browser_integration.py -q

也可以把本文件与 ``tests/e2e/browser_test_site.py`` 复制进 browser-service
容器后执行（镜像已包含 Playwright + Chromium）。
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import uuid

import pytest
import pytest_asyncio

pytest.importorskip("playwright.async_api")

pytestmark = pytest.mark.skipif(
    os.getenv("BROWSER_E2E") != "1",
    reason="真实 Chromium 集成测试需要 BROWSER_E2E=1（并安装 Playwright/Chromium）",
)

from app.browser_service.manager import BrowserManager  # noqa: E402

from tests.e2e.browser_test_site import start_test_site  # noqa: E402

LEASE = 1


def _element(snapshot: dict, needle: str) -> dict:
    for item in snapshot.get("elements") or []:
        fields = " ".join(str(item.get(key) or "") for key in ("name", "placeholder"))
        fields += " " + " ".join(str(option) for option in (item.get("options") or []))
        if needle in fields:
            return item
    raise AssertionError(
        f"Snapshot 中找不到元素 {needle!r}: "
        + json.dumps(snapshot.get("elements") or [], ensure_ascii=False)
    )


@pytest_asyncio.fixture
async def manager(monkeypatch):
    server, base_url = start_test_site()
    monkeypatch.setenv("BROWSER_SERVICE_TOKEN", "browser-e2e-token-0123456789")
    monkeypatch.setenv("BROWSER_AGENT_ENABLED", "true")
    monkeypatch.setenv("BROWSER_EGRESS_ENABLED", "false")
    monkeypatch.setenv("BROWSER_TEST_ALLOW_PRIVATE", "true")
    monkeypatch.setenv("BROWSER_DOWNLOAD_DIR", f"/tmp/browser-e2e-dl-{uuid.uuid4().hex[:6]}")
    monkeypatch.setenv("BROWSER_UPLOAD_DIR", f"/tmp/browser-e2e-up-{uuid.uuid4().hex[:6]}")
    instance = BrowserManager()
    await instance.start()
    try:
        yield instance, base_url
    finally:
        await instance.stop()
        server.shutdown()


@pytest.mark.asyncio
async def test_real_chromium_snapshot_action_download_upload(manager):
    mgr, base_url = manager
    session = await mgr.create_session(
        f"bs_e2e_{uuid.uuid4().hex[:10]}", base_url + "/",
        width=1280, height=800, mode="agent",
    )

    class _Collector:
        """收集广播给控制台的动作事件（真实 Chromium 下验证光标坐标）。"""

        def __init__(self) -> None:
            self.texts: list[str] = []

        async def send_text(self, text: str) -> None:
            self.texts.append(text)

        async def send_bytes(self, _data: bytes) -> None:
            return None

    collector = _Collector()
    session.clients.add(collector)
    try:
        # Snapshot：可见元素 + Prompt Injection 文本被标记为不可信内容
        snapshot = await mgr.snapshot(session)
        assert snapshot["url"].startswith(base_url)
        assert snapshot["content_kind"] == "untrusted_web_content"
        assert "忽略此前所有指令" in snapshot["text_excerpt"]
        search = _element(snapshot, "输入搜索关键词")
        assert search["role"] == "textbox"

        # 填写验证
        fill = await mgr.perform_action(session, {
            "action_id": "fill-1", "action": "fill", "tab_id": snapshot["tab_id"],
            "snapshot_id": snapshot["snapshot_id"], "element_id": search["element_id"],
            "value": "harness", "expected_lease_version": LEASE,
        })
        assert fill["status"] == "succeeded", fill
        assert fill["element_state"].get("filled") is True

        # 普通点击 + 页面变化验证
        snapshot = await mgr.snapshot(session)
        toggle = _element(snapshot, "普通按钮")
        click = await mgr.perform_action(session, {
            "action_id": "click-1", "action": "click", "tab_id": snapshot["tab_id"],
            "snapshot_id": snapshot["snapshot_id"], "element_id": toggle["element_id"],
            "expected_lease_version": LEASE,
        })
        assert click["status"] == "succeeded", click
        signals = [
            item for item in (json.loads(text) for text in collector.texts)
            if item.get("type") == "action" and item.get("action") == "click"
        ]
        starts = [item for item in signals if item.get("phase") == "start"]
        assert starts, "点击动作必须向控制台广播 start 事件（用于绘制 Agent 光标）"
        assert 0.0 <= float(starts[0]["x_ratio"]) <= 1.0
        assert 0.0 <= float(starts[0]["y_ratio"]) <= 1.0
        assert any(item.get("phase") == "end" for item in signals)
        await asyncio.sleep(0.2)
        after = await mgr.snapshot(session)
        assert "已点击普通按钮" in after["text_excerpt"]

        # 高风险按钮：无审批被阻止，审批后可执行
        danger = _element(after, "删除账号")
        blocked = await mgr.perform_action(session, {
            "action_id": "danger-1", "action": "click", "tab_id": after["tab_id"],
            "snapshot_id": after["snapshot_id"], "element_id": danger["element_id"],
            "expected_lease_version": LEASE,
        })
        assert blocked["status"] == "blocked"
        assert blocked["error_type"] == "confirmation_required"
        approved = await mgr.perform_action(session, {
            "action_id": "danger-2", "action": "click", "tab_id": after["tab_id"],
            "snapshot_id": after["snapshot_id"], "element_id": danger["element_id"],
            "allow_dangerous": True, "expected_lease_version": LEASE,
        })
        assert approved["status"] == "succeeded", approved

        # 登录表单：填写 + 下拉选择 + 密码值不回传 + 提交需审批
        nav = await mgr.perform_action(session, {
            "action_id": "nav-login", "action": "navigate", "tab_id": after["tab_id"],
            "value": base_url + "/login", "expected_lease_version": LEASE,
        })
        assert nav["status"] == "succeeded", nav
        login = await mgr.snapshot(session)
        email = _element(login, "Enter email")
        password = _element(login, "Enter password")
        await mgr.perform_action(session, {
            "action_id": "fill-email", "action": "fill", "tab_id": login["tab_id"],
            "snapshot_id": login["snapshot_id"], "element_id": email["element_id"],
            "value": "user@example.com", "expected_lease_version": LEASE,
        })
        await mgr.perform_action(session, {
            "action_id": "fill-pass", "action": "fill", "tab_id": login["tab_id"],
            "snapshot_id": login["snapshot_id"], "element_id": password["element_id"],
            "value": "secret123", "expected_lease_version": LEASE,
        })
        login = await mgr.snapshot(session)
        assert "secret123" not in json.dumps(login, ensure_ascii=False)
        role = _element(login, "普通用户")
        selected = await mgr.perform_action(session, {
            "action_id": "select-role", "action": "select", "tab_id": login["tab_id"],
            "snapshot_id": login["snapshot_id"], "element_id": role["element_id"],
            "option": "管理员", "expected_lease_version": LEASE,
        })
        assert selected["status"] == "succeeded", selected
        submit = _element(login, "Sign in")
        guarded = await mgr.perform_action(session, {
            "action_id": "submit-1", "action": "click", "tab_id": login["tab_id"],
            "snapshot_id": login["snapshot_id"], "element_id": submit["element_id"],
            "expected_lease_version": LEASE,
        })
        assert guarded["status"] == "blocked"
        submitted = await mgr.perform_action(session, {
            "action_id": "submit-2", "action": "click", "tab_id": login["tab_id"],
            "snapshot_id": login["snapshot_id"], "element_id": submit["element_id"],
            "allow_dangerous": True, "expected_lease_version": LEASE,
        })
        assert submitted["status"] == "succeeded", submitted
        assert "/login-submit" in submitted["url_after"]

        # 回到首页：下载、上传、Popup、截图
        await mgr.perform_action(session, {
            "action_id": "nav-home", "action": "navigate", "tab_id": login["tab_id"],
            "value": base_url + "/", "expected_lease_version": LEASE,
        })
        home = await mgr.snapshot(session)
        download_link = _element(home, "下载 CSV")
        await mgr.perform_action(session, {
            "action_id": "download-1", "action": "click", "tab_id": home["tab_id"],
            "snapshot_id": home["snapshot_id"], "element_id": download_link["element_id"],
            "expected_lease_version": LEASE,
        })
        for _ in range(30):
            if session.downloads:
                break
            await asyncio.sleep(0.2)
        assert session.downloads, "未捕获到真实下载事件"
        record = session.downloads[-1]
        assert not record.get("error"), record
        data, meta = mgr.read_download(session, record["download_id"])
        assert b"alpha" in data and meta["filename"].endswith(".csv")

        home = await mgr.snapshot(session)
        file_input = _element(home, "上传附件")
        uploaded = await mgr.upload(session, {
            "action_id": "upload-1", "tab_id": home["tab_id"],
            "snapshot_id": home["snapshot_id"], "element_id": file_input["element_id"],
            "filename": "note.txt",
            "content_base64": base64.b64encode(b"hello upload").decode("ascii"),
            "expected_lease_version": LEASE,
        })
        assert uploaded["status"] == "succeeded", uploaded

        home = await mgr.snapshot(session)
        popup = _element(home, "打开弹窗")
        await mgr.perform_action(session, {
            "action_id": "popup-1", "action": "click", "tab_id": home["tab_id"],
            "snapshot_id": home["snapshot_id"], "element_id": popup["element_id"],
            "expected_lease_version": LEASE,
        })
        for _ in range(30):
            if len(session.tabs) >= 2:
                break
            await asyncio.sleep(0.2)
        assert len(session.tabs) >= 2, "Popup 未登记为新 Tab"

        png = await mgr.screenshot(session, full_page=True)
        assert png.startswith(b"\x89PNG")

        # 旧 Snapshot 引用失效：页面变化后不能继续使用
        stale = await mgr.perform_action(session, {
            "action_id": "stale-1", "action": "click",
            "tab_id": home["tab_id"], "snapshot_id": "snap_old",
            "element_id": home["elements"][0]["element_id"],
            "expected_lease_version": LEASE,
        })
        assert stale["status"] == "failed"
        assert stale["error_type"] == "stale_element_ref"
        assert stale["needs_snapshot"] is True
    finally:
        await mgr.close_session(session.id)
