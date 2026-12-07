"""Persistent Computer Runtime：模板 / 能力 / 控制租约 / 票据 / Generation 失效。"""
from __future__ import annotations

import base64
import uuid
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.config import settings
from app.core.database import AsyncSessionLocal, engine, init_db
from app.models.browser import BrowserSession
from app.models.computer import ComputerAccessTicket, ComputerControlLease
from app.models.sandbox import (
    Project, SandboxEvent, SandboxInstance, SandboxRuntimeTemplate, Workspace,
)
from app.models.user import User
from app.services.browser import browser_client
from app.services.computer_gateway import access_ticket, control_lease
from app.services.computer_gateway.policy import ComputerLeaseStale, ComputerTicketInvalid
from app.services.computer_runtime import capabilities, session_manager
from app.services.computer_runtime.facade import ComputerRuntimeFacade
from app.services.computer_runtime.workspace_adapter import safe_workspace_path
from app.services.sandbox import templates as template_service


async def _workspace(db) -> tuple[User, Project, Workspace]:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"computer_{suffix}", email=f"computer_{suffix}@example.com",
        hashed_password="x",
    )
    db.add(user)
    await db.flush()
    project = Project(name=f"computer-{suffix}", owner_id=user.id)
    db.add(project)
    await db.flush()
    workspace = Workspace(
        project_id=project.id, owner_user_id=user.id,
        volume_id=f"gap-ws-test-{suffix}", status="ready",
    )
    db.add(workspace)
    await db.commit()
    await db.refresh(workspace)
    return user, project, workspace


def _sandbox(workspace: Workspace, generation: int = 1, **kwargs) -> SandboxInstance:
    return SandboxInstance(
        workspace_id=workspace.id, generation=generation,
        desired_state="running", observed_state="ready",
        **kwargs,
    )


@pytest.mark.asyncio
async def test_runtime_templates_seed_and_select():
    await engine.dispose()
    await init_db()
    async with AsyncSessionLocal() as db:
        await template_service.ensure_default_templates(db)
        await db.commit()
        assert await template_service.select_template(db, "workspace-basic") is None
        basic = (await db.execute(
            select(SandboxRuntimeTemplate).where(
                SandboxRuntimeTemplate.name == "workspace-basic")
        )).scalars().first()
        assert basic is not None and basic.enabled is False
        browser = await template_service.select_template(db, "computer-browser")
        full = await template_service.select_template(db, "computer-full")
        assert browser is not None and browser.browser_enabled is True
        assert browser.version >= 2 and browser.desktop_enabled is True
        assert browser.capabilities_json["declared"]["computer_use"] is True
        assert full is not None and full.desktop_enabled is True
        payload = template_service.template_payload(full)
        assert payload["shm_size_bytes"] >= 1024 * 1024 * 1024
        assert payload["capabilities"]["vnc"] is True
        declared = template_service.declared_capabilities(full)
        assert declared["computer_use"] is True


def test_capability_health_summary_degrades_without_breaking_basic():
    declared = {"shell": True, "files": True, "browser": True}
    available = {
        "shell": {"status": "available"}, "files": {"status": "available"},
        "browser": {"status": "unavailable"},
    }
    assert capabilities.summarize_health(declared, available, available) == "degraded"
    healthy = {
        "shell": {"status": "available"}, "files": {"status": "available"},
        "browser": {"status": "available"},
    }
    assert capabilities.summarize_health(declared, available, healthy) == "healthy"
    broken = {"shell": {"status": "unavailable"}, "files": {"status": "unavailable"}}
    assert capabilities.summarize_health(declared, broken, broken) == "unhealthy"


def test_workspace_path_is_confined():
    assert safe_workspace_path("/workspace/app/main.py") == "/workspace/app/main.py"
    assert safe_workspace_path("app/main.py") == "/workspace/app/main.py"
    with pytest.raises(Exception):
        safe_workspace_path("/etc/passwd")
    with pytest.raises(Exception):
        safe_workspace_path("/workspace/../etc/passwd")


@pytest.mark.asyncio
async def test_access_ticket_binds_generation_and_expiry():
    await engine.dispose()
    await init_db()
    async with AsyncSessionLocal() as db:
        _user, _project, workspace = await _workspace(db)
        user_id = workspace.owner_user_id
        sandbox = _sandbox(workspace, 1)
        db.add(sandbox)
        await db.commit()
        await db.refresh(sandbox)

        issued = await access_ticket.issue(
            db, workspace_id=workspace.id, sandbox=sandbox,
            user_id=user_id, purpose="desktop", ttl_seconds=60,
        )
        await db.commit()
        row = await access_ticket.verify(db, issued["ticket"], purposes=("desktop",))
        assert row.workspace_id == workspace.id
        with pytest.raises(ComputerTicketInvalid):
            await access_ticket.verify(db, issued["ticket"], purposes=("browser",))

        # Generation 变化后旧票据失效
        sandbox.generation = 2
        await db.commit()
        with pytest.raises(ComputerTicketInvalid):
            await access_ticket.verify(db, issued["ticket"], purposes=("desktop",))

        # 过期票据拒绝
        issued2 = await access_ticket.issue(
            db, workspace_id=workspace.id, sandbox=sandbox,
            user_id=user_id, purpose="browser", ttl_seconds=30,
        )
        await db.commit()
        stored = await db.get(ComputerAccessTicket, issued2["ticket_id"])
        stored.expires_at = datetime.utcnow() - timedelta(seconds=1)
        await db.commit()
        with pytest.raises(ComputerTicketInvalid):
            await access_ticket.verify(db, issued2["ticket"])


@pytest.mark.asyncio
async def test_computer_control_lease_fencing_and_browser_sync(monkeypatch):
    await engine.dispose()
    await init_db()

    async def _no_control(*args, **kwargs):
        return {}

    monkeypatch.setattr(browser_client, "set_control", _no_control)
    async with AsyncSessionLocal() as db:
        user, _project, workspace = await _workspace(db)
        sandbox = _sandbox(workspace, 1)
        db.add(sandbox)
        await db.commit()
        await db.refresh(sandbox)
        session = BrowserSession(
            id=f"br{uuid.uuid4().hex[:30]}",
            browser_service_session_id="remote",
            user_id=user.id, workspace_id=workspace.id, project_id=workspace.project_id,
            sandbox_id=sandbox.id, sandbox_generation=sandbox.generation,
            mode="preview", status="ready", expires_at=datetime.utcnow() + timedelta(hours=1),
        )
        db.add(session)
        await db.commit()

        taken = await control_lease.takeover(
            db, workspace_id=workspace.id, sandbox=sandbox,
            controller_id=f"user:{user.id}", ttl_seconds=60,
        )
        assert taken["controller_type"] == "user" and taken["lease_token"] == 1
        await db.refresh(session)
        assert session.control_owner == "user"
        assert session.control_lease_version == 1

        with pytest.raises(Exception):
            await control_lease.acquire_agent(
                db, workspace_id=workspace.id, sandbox=sandbox,
                controller_id="agent:run-1",
            )

        with pytest.raises(Exception):
            await control_lease.release(
                db, workspace_id=workspace.id, controller_type="user",
                controller_id=f"user:{user.id}", lease_token=99,
            )

        released = await control_lease.release(
            db, workspace_id=workspace.id, controller_type="user",
            controller_id=f"user:{user.id}", lease_token=taken["lease_token"],
        )
        assert released["status"] == "idle" and released["lease_token"] == 2

        agent = await control_lease.acquire_agent(
            db, workspace_id=workspace.id, sandbox=sandbox,
            controller_id="agent:run-1", ttl_seconds=60,
        )
        assert agent["controller_type"] == "agent" and agent["lease_token"] == 3


@pytest.mark.asyncio
async def test_generation_change_invalidates_browser_sessions():
    await engine.dispose()
    await init_db()
    async with AsyncSessionLocal() as db:
        user, _project, workspace = await _workspace(db)
        first = _sandbox(workspace, 1)
        db.add(first)
        await db.commit()
        await db.refresh(first)
        session = BrowserSession(
            id=f"br{uuid.uuid4().hex[:30]}",
            browser_service_session_id="remote",
            user_id=user.id, workspace_id=workspace.id,
            sandbox_id=first.id, sandbox_generation=1,
            mode="preview", status="ready",
            expires_at=datetime.utcnow() + timedelta(hours=1),
        )
        db.add(session)
        await db.commit()
        second = _sandbox(workspace, 2)
        db.add(second)
        await db.commit()
        await db.refresh(second)

        stale = await session_manager.invalidate_stale_sessions(db, workspace.id, second)
        await db.commit()
        assert session.id in stale
        await db.refresh(session)
        assert session.status == "interrupted"
        assert session.connection_status == "generation_changed"


@pytest.mark.asyncio
async def test_facade_snapshot_exposes_template_and_health():
    await engine.dispose()
    await init_db()
    async with AsyncSessionLocal() as db:
        await template_service.ensure_default_templates(db)
        await db.commit()
        template = await template_service.select_template(db, "computer-full")
        _user, _project, workspace = await _workspace(db)
        sandbox = _sandbox(
            workspace, 3, runtime_template_id=template.id,
            runtime_template_version=template.version,
            image_digest="sha256:" + "a" * 64,
            runtime_health_status="degraded",
            capabilities_json={"declared": {"shell": True}, "available": {}, "healthy": {}},
        )
        db.add(sandbox)
        await db.commit()

        snapshot = await ComputerRuntimeFacade().snapshot(db, workspace.id)
        data = snapshot.to_dict()
        assert data["sandbox_generation"] == 3
        assert data["template"]["name"] == template.name
        assert data["runtime_health"] == "degraded"
        assert data["container_ready"] is True


def test_computer_runtime_requires_pinned_image_digest(monkeypatch):
    monkeypatch.setattr(settings, "SANDBOX_ENABLED", True)
    monkeypatch.setattr(settings, "SANDBOX_RUNNER_TOKEN", "t" * 24)
    monkeypatch.setattr(settings, "COMPUTER_RUNTIME_ENABLED", True)
    monkeypatch.setattr(settings, "COMPUTER_REQUIRE_IMAGE_DIGEST", True)
    monkeypatch.setattr(settings, "COMPUTER_IMAGE_DIGEST", "")
    monkeypatch.setattr(settings, "COMPUTER_IMAGE", "ghcr.io/agent-infra/sandbox:1.11.0")
    with pytest.raises(RuntimeError, match="Digest"):
        settings._validate_sandbox_settings()
    monkeypatch.setattr(settings, "COMPUTER_IMAGE_DIGEST", "sha256:" + "b" * 64)
    settings._validate_sandbox_settings()  # 固定 Digest 后通过


def test_runner_container_spec_uses_template_security(monkeypatch):
    from app.core.config import settings
    from app.sandbox_runner.executor import RunnerExecutor

    executor = RunnerExecutor(engine=None)  # _container_spec 不需要 Docker
    monkeypatch.setattr(settings, "COMPUTER_BROWSER_NO_SANDBOX", False)
    monkeypatch.setattr(settings, "SANDBOX_EGRESS_PROXY_ENABLED", True)
    monkeypatch.setattr(settings, "SANDBOX_EGRESS_PROXY_HOSTNAME", "gap-egress-proxy")
    monkeypatch.setattr(settings, "SANDBOX_EGRESS_PROXY_PORT", 9310)
    payload = {
        "sandbox_id": 11, "workspace_id": 22, "generation": 1,
        "volume_id": "gap-ws-test", "image": "computer:test",
        "browser_profile_volume_id": "gap-bp-test",
        "profile": {"cpu_limit_millis": 1000, "memory_limit_bytes": 1024},
        "template": {
            "name": "computer-full", "version": 1,
            "browser_enabled": True, "desktop_enabled": True,
            "computer_use_enabled": True,
            "shm_size_bytes": 2 * 1024 * 1024 * 1024,
            "security_profile": {
                "read_only_rootfs": False,
                "browser_profile_mount": "/home/gem/.config",
                "writable_paths": ["/tmp", "/run"],
            },
        },
    }
    spec = executor._container_spec(payload, network="gap-net-11-g1", token="t")
    host = spec["HostConfig"]
    assert host["ShmSize"] == 2 * 1024 * 1024 * 1024
    assert host["ReadonlyRootfs"] is False
    assert host["CapDrop"] == ["ALL"]
    assert host["CapAdd"] == ["SYS_CHROOT"]
    assert "SYS_ADMIN" not in host["CapAdd"] and "DOCKER" not in host["CapAdd"]
    assert host["Privileged"] is False
    assert "seccomp=unconfined" not in " ".join(host["SecurityOpt"])
    assert any(opt.startswith("seccomp={") for opt in host["SecurityOpt"])
    assert "clone3" in " ".join(host["SecurityOpt"])
    assert "gap-bp-test:/home/gem/.config" in host["Binds"]
    assert host["Tmpfs"]["/run"].endswith("mode=1777")
    assert any(env.startswith("SANDBOX_API_KEY=") for env in spec["Env"])
    assert not any(env.startswith("BROWSER_NO_SANDBOX=") for env in spec["Env"])
    assert "COMPUTER_EGRESS_PROXY_URL=http://gap-egress-proxy:9310" in spec["Env"]
    assert "HTTP_PROXY=http://gap-egress-proxy:9310" in spec["Env"]
    assert "NO_PROXY=127.0.0.1,localhost,::1,0.0.0.0" in spec["Env"]
    assert spec["Labels"]["platform.template"] == "computer-full"

    monkeypatch.setattr(settings, "COMPUTER_BROWSER_NO_SANDBOX", True, raising=False)
    spec_no_sandbox = executor._container_spec(payload, network="gap-net-11-g1", token="t")
    assert "BROWSER_NO_SANDBOX=--no-sandbox" in spec_no_sandbox["Env"]

    legacy = {
        "sandbox_id": 1, "workspace_id": 2, "generation": 1,
        "volume_id": "gap-ws-legacy", "image": "legacy:test",
        "profile": {},
    }
    legacy_spec = executor._container_spec(
        legacy, network="gap-net-1-g1", token="t")
    assert legacy_spec["HostConfig"]["ReadonlyRootfs"] is True
    assert legacy_spec["HostConfig"]["CapAdd"] == []
    assert legacy_spec["HostConfig"]["ShmSize"] == 64 * 1024 * 1024
    assert legacy_spec["HostConfig"]["Tmpfs"]["/run"].endswith("mode=755")
    assert len(legacy_spec["HostConfig"]["Binds"]) == 1


@pytest.mark.asyncio
async def test_browser_adapter_exposes_cdp_path_without_host(monkeypatch):
    from app.services.computer_runtime import aio_client as aio
    from app.services.computer_runtime import browser_adapter

    async def _browser_info(_sandbox_id: int) -> dict:
        return {
            "cdp_url": "ws://127.0.0.1:18080/cdp/devtools/browser/abc123?x=1",
            "viewport": {"width": 1280, "height": 1024},
            "page_viewport": {"width": 1280, "height": 885},
        }

    monkeypatch.setattr(aio, "browser_info", _browser_info)
    data = await browser_adapter.info(1)
    assert data["cdp_path"] == "/cdp/devtools/browser/abc123"
    assert data["cdp_url"] == "cdp://computer/{sandbox}/browser"
    assert "127.0.0.1" not in str(data)
    assert data["viewport"]["width"] == 1280
    assert data["page_viewport"]["height"] == 885


@pytest.mark.asyncio
async def test_terminal_session_returns_only_controlled_path(monkeypatch):
    from app.services.computer_runtime import aio_client as aio
    from app.services.computer_runtime import workspace_adapter
    from app.services.computer_runtime.exceptions import ComputerRuntimeError

    async def _terminal_url(_sandbox_id: int) -> str:
        return (
            "http://127.0.0.1:18080/terminal"
            "?session_id=abc-123&command=codex"
        )

    monkeypatch.setattr(aio, "shell_terminal_url", _terminal_url)
    data = await workspace_adapter.terminal_session(7)
    assert data == {
        "session_id": "abc-123",
        "terminal_path": "/terminal?session_id=abc-123",
    }
    assert "127.0.0.1" not in str(data)

    async def _invalid_url(_sandbox_id: int) -> str:
        return "http://10.0.0.1:8080/evil?session_id=abc"

    monkeypatch.setattr(aio, "shell_terminal_url", _invalid_url)
    with pytest.raises(ComputerRuntimeError):
        await workspace_adapter.terminal_session(7)


@pytest.mark.asyncio
async def test_wake_restarts_stopped_computer_and_invalidates_runtime_sessions(monkeypatch):
    from app.services.computer_runtime import facade as facade_module
    from app.services.sandbox import runtime as sandbox_runtime

    await engine.dispose()
    await init_db()
    monkeypatch.setattr(settings, "COMPUTER_RUNTIME_ENABLED", True, raising=False)

    async with AsyncSessionLocal() as db:
        user, _project, workspace = await _workspace(db)
        sandbox = SandboxInstance(
            workspace_id=workspace.id, generation=1,
            desired_state="stopped", observed_state="stopped",
        )
        db.add(sandbox)
        await db.commit()
        await db.refresh(sandbox)

        session = BrowserSession(
            id=f"bws-{uuid.uuid4().hex[:12]}",
            user_id=user.id, workspace_id=workspace.id,
            sandbox_id=sandbox.id, sandbox_generation=1,
            status="ready", connection_status="connected",
            control_owner="user",
            expires_at=datetime.utcnow() + timedelta(hours=1),
        )
        db.add(session)
        await db.commit()

        calls: dict = {}

        async def _provision(_db, _workspace, requested_by=None):
            calls["requested_by"] = requested_by
            sandbox.desired_state = "running"
            sandbox.observed_state = "starting"
            return sandbox

        monkeypatch.setattr(sandbox_runtime, "provision_workspace", _provision)
        data = await facade_module.ComputerRuntimeFacade().wake(
            db, workspace.id, user_id=user.id,
        )
        await db.commit()

        assert calls["requested_by"] == user.id
        assert data["woken"] is True
        assert session.id in data["invalidated_sessions"]
        await db.refresh(session)
        assert session.status == "interrupted"
        assert session.connection_status == "runtime_lost"
        assert session.control_owner == "none"


@pytest.mark.asyncio
async def test_container_recreation_invalidates_runtime_sessions():
    """同 Generation 容器被重建：旧 BrowserSession / 票据必须失效。"""
    from types import SimpleNamespace

    from app.services.sandbox import runtime as sandbox_runtime

    await engine.dispose()
    await init_db()
    async with AsyncSessionLocal() as db:
        user, _project, workspace = await _workspace(db)
        sandbox = _sandbox(
            workspace, container_id="old-container", container_name="gap-sbx-old",
        )
        db.add(sandbox)
        await db.commit()
        await db.refresh(sandbox)
        session = BrowserSession(
            id=f"bws-{uuid.uuid4().hex[:12]}",
            user_id=user.id, workspace_id=workspace.id,
            sandbox_id=sandbox.id, sandbox_generation=1,
            status="ready", connection_status="connected",
            control_owner="agent",
            expires_at=datetime.utcnow() + timedelta(hours=1),
        )
        db.add(session)
        await db.commit()

        result = await sandbox_runtime.report_sandbox_states(
            db, SimpleNamespace(id=1),
            [{
                "sandbox_id": sandbox.id, "workspace_id": workspace.id,
                "container_id": "new-container", "container_name": "gap-sbx-new",
                "observed_state": "ready",
            }],
        )
        await db.commit()
        await db.refresh(session)
        assert result["updated"] == 1
        assert session.status == "interrupted"
        assert session.connection_status == "runtime_lost"
        assert session.control_owner == "none"


def test_desktop_action_command_whitelist():
    from app.services.computer_runtime.desktop_adapter import build_action_command
    from app.services.computer_runtime.exceptions import ComputerRuntimeError

    assert build_action_command("click", x=10, y=20) == (
        "DISPLAY=:99 xdotool mousemove --sync 10 20 click 1"
    )
    assert "click --repeat 2 --delay 100 1" in build_action_command(
        "double_click", x=1, y=2)
    assert "type --delay 20 --" in build_action_command(
        "type", text="hello world")
    assert "key --clearmodifiers" in build_action_command(
        "key", key="ctrl+c")
    assert "click --repeat 4 5" in build_action_command(
        "scroll", amount=4, direction="down")
    for action, kwargs in (
        ("rm", {}),
        ("click", {}),
        ("type", {"text": "a\nb"}),
        ("key", {"key": "a; rm"}),
        ("scroll", {"amount": 0}),
        ("scroll", {"amount": 2, "direction": "left"}),
        ("click", {"x": 1, "y": 2, "button": 9}),
    ):
        with pytest.raises(ComputerRuntimeError):
            build_action_command(action, **kwargs)


@pytest.mark.asyncio
async def test_desktop_screenshot_reads_full_base64(monkeypatch):
    """AIO exec 截断 stdout 时，必须改读完整文件，不能解码截断的 base64。"""
    from app.services.computer_runtime import desktop_adapter

    png = b"\x89PNG\r\n\x1a\n" + b"x" * 120000
    encoded = base64.b64encode(png).decode()
    calls: list[str] = []

    async def fake_exec(sandbox_id, command, *, cwd="/workspace", timeout=120.0):
        calls.append(command)
        return {"stdout": encoded[:50000], "exit_code": 0}

    async def fake_read(sandbox_id, path):
        return {"content": encoded}

    monkeypatch.setattr(desktop_adapter.aio_client, "exec_command", fake_exec)
    monkeypatch.setattr(desktop_adapter.aio_client, "read_file", fake_read)
    shot = await desktop_adapter.screenshot(7)
    assert shot["bytes"] == len(png)
    assert shot["image_base64"] == encoded
    assert any("import -window root" in item for item in calls)
    assert any(item.startswith("rm -f") for item in calls)


@pytest.mark.asyncio
async def test_control_lease_audit_events_and_expiry():
    await engine.dispose()
    await init_db()
    async with AsyncSessionLocal() as db:
        user, _project, workspace = await _workspace(db)
        sandbox = _sandbox(workspace, 1)
        db.add(sandbox)
        await db.commit()
        await db.refresh(sandbox)
        controller = f"user:{user.id}"

        taken = await control_lease.takeover(
            db, workspace_id=workspace.id, sandbox=sandbox,
            controller_id=controller, ttl_seconds=60,
        )
        await control_lease.release(
            db, workspace_id=workspace.id, controller_type="user",
            controller_id=controller, lease_token=taken["lease_token"],
        )
        with pytest.raises(ComputerLeaseStale):
            await control_lease.release(
                db, workspace_id=workspace.id, controller_type="user",
                controller_id=controller, lease_token=taken["lease_token"],
            )

        taken = await control_lease.takeover(
            db, workspace_id=workspace.id, sandbox=sandbox,
            controller_id=controller, ttl_seconds=60,
        )
        row = (await db.execute(
            select(ComputerControlLease).where(
                ComputerControlLease.workspace_id == workspace.id)
        )).scalar_one()
        row.expires_at = datetime.utcnow() - timedelta(seconds=1)
        await db.commit()
        assert await control_lease.expire_stale(db) == 1
        await db.commit()

        events = (await db.execute(
            select(SandboxEvent.event_type).where(
                SandboxEvent.workspace_id == workspace.id)
        )).scalars().all()
        assert "computer.control.takeover" in events
        assert "computer.control.release" in events
        assert "computer.control.rejected" in events
        assert "computer.control.expired" in events

        row = (await db.execute(
            select(ComputerControlLease).where(
                ComputerControlLease.workspace_id == workspace.id)
        )).scalar_one()
        assert row.controller_type == "none"
        assert row.status == "expired"
        assert int(row.lease_token) > int(taken["lease_token"])


@pytest.mark.asyncio
async def test_computer_api_write_lease_blocks_other_writer():
    from app.api.computer import _acquire_computer_write
    from app.services.computer_runtime.exceptions import ComputerRuntimeError
    from app.services.sandbox.write_lease import release_write_lease

    await engine.dispose()
    await init_db()
    async with AsyncSessionLocal() as db:
        user, _project, workspace = await _workspace(db)
        token = await _acquire_computer_write(db, workspace.id, user.id)
        with pytest.raises(ComputerRuntimeError):
            await _acquire_computer_write(db, workspace.id, user.id + 1)
        await release_write_lease(
            db, workspace.id, f"computer-api:{user.id}", token)
        await db.commit()


@pytest.mark.asyncio
async def test_computer_api_audit_event_is_persisted():
    from app.api.computer import _audit

    await engine.dispose()
    await init_db()
    async with AsyncSessionLocal() as db:
        user, _project, workspace = await _workspace(db)
        await _audit(
            db, "computer.file.read", workspace.id, user.id,
            {"path": "/workspace/demo.txt"},
        )
        row = (await db.execute(
            select(SandboxEvent).where(
                SandboxEvent.workspace_id == workspace.id,
                SandboxEvent.event_type == "computer.file.read",
            )
        )).scalar_one()
        assert row.payload["path"] == "/workspace/demo.txt"
        assert row.user_id == user.id


def test_gateway_path_is_scoped_by_ticket_purpose():
    from app.services.computer_gateway import policy
    from app.services.computer_gateway.policy import ComputerGatewayError

    assert policy.validate_path(
        "browser", "/cdp//devtools/browser/abc") == "cdp/devtools/browser/abc"
    policy.validate_path("desktop", "vnc/index.html")
    policy.validate_path("terminal", "terminal")
    policy.validate_path("terminal", "static/sandbox/xterm.js")
    policy.validate_path("terminal", "v1/shell/ws")
    for purpose, path in (
        ("browser", "v1/shell/exec"),
        ("desktop", "cdp/devtools/browser/abc"),
        ("terminal", "v1/browser/info"),
        ("browser", ""),
        ("browser", "cdp/../../v1/shell/exec"),
        ("desktop", "vnc/../cdp/devtools/browser/abc"),
        ("terminal", "terminal/../../v1/browser/info"),
        ("terminal", "terminalXYZ"),
        ("terminal", "staticXYZ/xterm.js"),
        ("terminal", "%2e%2e/v1/shell/ws"),
        ("browser", "cdp/%2E%2E/v1/shell/exec"),
        ("browser", "cdp%2fdevtools"),
    ):
        with pytest.raises(ComputerGatewayError):
            policy.validate_path(purpose, path)


@pytest.mark.asyncio
async def test_desktop_screenshot_tool_saves_artifact(monkeypatch, tmp_path):
    import base64
    import json
    from types import SimpleNamespace

    import app.services.agent_runtime  # noqa: F401 先初始化，避免 tools 包循环导入
    from app.services.browser import artifacts
    from app.services.computer_runtime.facade import ComputerRuntimeFacade
    from app.services.tools import sandbox_tools

    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    monkeypatch.setattr(settings, "COMPUTER_RUNTIME_ENABLED", True)

    async def fake_resolve(ctx, min_role="operator"):
        return sandbox_tools.SandboxRef(1, 1, 1, 1)

    async def fake_shot(self, db, workspace_id):
        return {
            "image_base64": base64.b64encode(png).decode("ascii"),
            "source": "computer_desktop",
        }

    def fake_save(user_id, run_id, raw):
        path = tmp_path / "shot.png"
        path.write_bytes(raw)
        return {
            "path": str(path), "name": "shot.png", "size": len(raw),
            "sha256": "0" * 64, "mime": "image/png",
        }

    monkeypatch.setattr(sandbox_tools, "_resolve", fake_resolve)
    monkeypatch.setattr(
        ComputerRuntimeFacade, "desktop_screenshot", fake_shot)
    monkeypatch.setattr(artifacts, "save_screenshot", fake_save)

    ctx = SimpleNamespace(scope=SimpleNamespace(user_id=1), run_id="run-test")
    result = await sandbox_tools.handle_computer_desktop_screenshot(ctx, {})
    assert result.status == "succeeded"
    payload = json.loads(result.output)
    assert payload["size"] == len(png)
    assert payload["path"].endswith("shot.png")
    assert (tmp_path / "shot.png").read_bytes() == png


@pytest.mark.asyncio
async def test_desktop_action_blocked_while_user_controls():
    from app.models.computer import ComputerControlLease
    from app.services.computer_gateway.control_lease import ensure_agent_input_allowed
    from app.services.computer_gateway.policy import ComputerControlConflict

    await engine.dispose()
    await init_db()
    async with AsyncSessionLocal() as db:
        _user, _project, workspace = await _workspace(db)
        db.add(ComputerControlLease(
            workspace_id=workspace.id, controller_type="user",
            controller_id="user:1", status="user_controlled", lease_token=1,
            expires_at=datetime.utcnow() + timedelta(minutes=5),
        ))
        await db.commit()
        with pytest.raises(ComputerControlConflict):
            await ensure_agent_input_allowed(db, workspace.id)
