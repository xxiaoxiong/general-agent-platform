"""Egress Proxy 真实网络边界：HTTP 转发、CONNECT 隧道与内网拒绝。"""
from __future__ import annotations

import asyncio
import socket

import pytest

from app.browser_service.egress import EgressProxy

from tests.e2e.browser_test_site import start_test_site


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@pytest.fixture
def site():
    server, base_url = start_test_site()
    port = server.server_address[1]
    try:
        yield port, base_url
    finally:
        server.shutdown()


@pytest.mark.asyncio
async def test_egress_http_forwarding_and_connect_tunnel(monkeypatch, site):
    site_port, _base = site
    monkeypatch.setenv("BROWSER_INTERNAL_ALLOWLIST", f"127.0.0.1:{site_port}")
    monkeypatch.setenv("BROWSER_EGRESS_ALLOWED_PORTS", f"{site_port}")
    proxy = EgressProxy(port=_free_port())
    await proxy.start()
    try:
        # HTTP 绝对 URL 转发
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        writer.write(
            f"GET http://127.0.0.1:{site_port}/ HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{site_port}\r\n\r\n".encode()
        )
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(), timeout=10)
        assert b"HTTP/1.1 200" in raw and "Harness 测试站点".encode() in raw
        writer.close()

        # CONNECT 隧道（HTTPS / WebSocket 依赖该路径）
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        writer.write(
            f"CONNECT 127.0.0.1:{site_port} HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{site_port}\r\n\r\n".encode()
        )
        await writer.drain()
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
        assert b"200 Connection Established" in head
        writer.write(
            f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{site_port}\r\n"
            f"Connection: close\r\n\r\n".encode()
        )
        await writer.drain()
        body = await asyncio.wait_for(reader.read(), timeout=10)
        assert b"HTTP/1.1 200" in body
        writer.close()
    finally:
        await proxy.stop()


@pytest.mark.asyncio
async def test_egress_denies_private_target_not_in_allowlist(monkeypatch, site):
    site_port, _base = site
    monkeypatch.setenv("BROWSER_INTERNAL_ALLOWLIST", "")
    proxy = EgressProxy(port=_free_port())
    await proxy.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        writer.write(
            f"GET http://127.0.0.1:{site_port}/ HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{site_port}\r\n\r\n".encode()
        )
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(), timeout=10)
        assert b"403 Forbidden" in raw
        writer.close()

        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        writer.write(
            f"CONNECT 169.254.169.254:80 HTTP/1.1\r\nHost: 169.254.169.254\r\n\r\n".encode()
        )
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(), timeout=10)
        assert b"403 Forbidden" in raw
        writer.close()
    finally:
        await proxy.stop()
