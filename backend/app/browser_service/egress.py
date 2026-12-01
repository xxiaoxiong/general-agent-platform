"""Browser Egress Proxy：Browser Service 的唯一公网出口（任务书 §9.1）。

为什么需要独立出口代理：
- Playwright ``page.route`` 只能看到 URL，无法阻止 DNS 解析到内网后的实际连接；
- 本代理在真实网络出口处重新解析 DNS、校验目标 IP / 端口 / 域名，再**直接连接
  已校验的 IP**，避免 DNS Rebinding（检查与连接之间地址变化）；
- 同时覆盖 HTTP 子资源、iframe、WebSocket（CONNECT / Upgrade 均经过本代理）。

只监听 127.0.0.1，仅 Browser Service 内的 Chromium 使用；不暴露到容器外。
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import socket
from typing import Optional
from urllib.parse import urlsplit

logger = logging.getLogger("browser_service.egress")

_MAX_HEAD = 64 * 1024

_METADATA_HOSTS = frozenset({
    "metadata.google.internal", "metadata.goog", "169.254.169.254",
    "metadata.azure.com", "instance-data",
})
_INTERNAL_SUFFIXES = (
    ".localhost", ".local", ".internal", ".intranet", ".lan", ".home",
    ".home.arpa", ".corp", ".localdomain", ".docker", ".svc",
    ".cluster.local", ".consul",
)
_DOCKER_SERVICE_NAMES = frozenset({
    "backend", "frontend", "mysql", "redis", "qdrant", "checkpoint_pg",
    "preview-proxy", "preview_proxy", "browser-service", "browser_service",
    "knowledge-worker", "knowledge_worker", "sandbox-runner", "sandbox_runner",
    "project_verifier", "langfuse", "grafana", "prometheus", "minio",
    "host.docker.internal", "gateway.docker.internal",
})


class EgressPolicyError(Exception):
    """出口请求被安全策略拒绝。"""


def _env_list(name: str) -> list[str]:
    return [item.strip().lower() for item in (os.getenv(name) or "").split(",") if item.strip()]


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


def _normalize_host(host: str) -> str:
    return (host or "").strip().lower().rstrip(".")


def _ip_blocked(ip) -> str:
    if ip.is_loopback:
        return "回环地址"
    if ip.is_link_local:
        return "Link-local 地址"
    if ip.is_private:
        return "私网地址"
    if ip.is_reserved:
        return "保留地址"
    if ip.is_multicast:
        return "组播地址"
    if ip.is_unspecified:
        return "未指定地址"
    if not ip.is_global:
        return "非全球可路由地址"
    return ""


def _split_allow_entry(raw: str) -> tuple[str, int]:
    text = raw.strip().lower()
    if not text:
        return "", 0
    if text.startswith("["):
        host, _, rest = text[1:].partition("]")
        try:
            return host, int(rest.lstrip(":")) if rest.lstrip(":") else 0
        except ValueError:
            return host, 0
    if text.count(":") == 1:
        host, _, port_text = text.partition(":")
        try:
            return host, int(port_text)
        except ValueError:
            return host, 0
    return text, 0


class EgressPolicy:
    """出口目标策略（公网默认允许；内网/回环/元数据默认拒绝）。"""

    def __init__(self) -> None:
        self.allowed_domains = _env_list("BROWSER_EGRESS_ALLOWED_DOMAINS")
        self.blocked_domains = _env_list("BROWSER_EGRESS_BLOCKED_DOMAINS")
        self.allowed_ports = {
            int(item) for item in (os.getenv("BROWSER_EGRESS_ALLOWED_PORTS")
                                   or "80,443,8080,8443").split(",")
            if item.strip().isdigit()
        } or {80, 443}
        self.internal_allowlist = [
            _split_allow_entry(item)
            for item in (os.getenv("BROWSER_INTERNAL_ALLOWLIST") or "").split(",")
            if item.strip()
        ]

    def _internal_allowed(self, host: str, port: int) -> bool:
        for entry_host, entry_port in self.internal_allowlist:
            if not entry_host:
                continue
            if host != entry_host and not host.endswith("." + entry_host):
                continue
            if entry_port and entry_port != port:
                continue
            return True
        return False

    def static_check(self, host: str, port: int) -> None:
        host = _normalize_host(host)
        if not host:
            raise EgressPolicyError("目标缺少主机名")
        if host in _METADATA_HOSTS:
            raise EgressPolicyError("禁止访问云元数据地址")
        for blocked in self.blocked_domains:
            if host == blocked or host.endswith("." + blocked):
                raise EgressPolicyError(f"目标域名 {host} 在封禁列表内")
        if self.allowed_domains and not any(
            host == item or host.endswith("." + item) for item in self.allowed_domains
        ):
            raise EgressPolicyError(f"目标域名 {host} 不在出口允许列表内")
        if self._internal_allowed(host, port):
            return
        if host == "localhost" or host.endswith(_INTERNAL_SUFFIXES):
            raise EgressPolicyError("禁止访问内网 / 回环域名")
        if host in _DOCKER_SERVICE_NAMES:
            raise EgressPolicyError("禁止访问平台内部服务")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None:
            reason = _ip_blocked(ip)
            if reason:
                raise EgressPolicyError(f"禁止访问{reason}")
        elif "." not in host:
            raise EgressPolicyError("禁止访问单标签内网主机名")
        if port not in self.allowed_ports:
            raise EgressPolicyError(f"端口 {port} 不在出口允许端口列表内")

    async def resolve(self, host: str, port: int) -> list[str]:
        """静态检查 + DNS 解析；返回通过校验的 IP 列表（连接必须使用该结果）。"""
        self.static_check(host, port)
        if self._internal_allowed(_normalize_host(host), port):
            try:
                infos = await asyncio.to_thread(
                    socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM,
                )
            except OSError as exc:
                raise EgressPolicyError(f"DNS 解析失败：{host}（{exc}）") from exc
            return [str(info[4][0]).split("%", 1)[0] for info in infos]
        try:
            infos = await asyncio.to_thread(
                socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM,
            )
        except OSError as exc:
            raise EgressPolicyError(f"DNS 解析失败：{host}（{exc}）") from exc
        addresses: list[str] = []
        for info in infos:
            raw = str(info[4][0]).split("%", 1)[0]
            try:
                ip = ipaddress.ip_address(raw)
            except ValueError:
                continue
            reason = _ip_blocked(ip)
            if reason:
                raise EgressPolicyError(
                    f"目标 {host} 解析到{reason}（{ip}），已拒绝（防 DNS Rebinding/内网穿透）"
                )
            addresses.append(raw)
        if not addresses:
            raise EgressPolicyError(f"DNS 解析无可用地址：{host}")
        return addresses


class EgressProxy:
    """最小 HTTP CONNECT 代理（只服务 Browser Service 内的 Chromium）。"""

    def __init__(self, *, host: str = "127.0.0.1", port: int = 9310) -> None:
        self.host = host
        self.port = max(1, int(port))
        self.policy = EgressPolicy()
        self._server: Optional[asyncio.AbstractServer] = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, self.host, self.port)
        logger.info("Browser Egress Proxy 已启动 %s:%s", self.host, self.port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:  # noqa: BLE001 关闭失败不影响进程退出
                pass
            self._server = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15)
        except (asyncio.IncompleteReadError, asyncio.TimeoutError):
            writer.close()
            return
        except asyncio.LimitOverrunError:
            await self._deny(writer, 431, "请求头过大")
            return
        if len(head) > _MAX_HEAD:
            await self._deny(writer, 431, "请求头过大")
            return
        try:
            text = head.decode("iso-8859-1")
            lines = text.split("\r\n")
            method, target, version = lines[0].split(" ", 2)
        except (ValueError, UnicodeDecodeError):
            await self._deny(writer, 400, "代理请求格式非法")
            return
        try:
            if method.upper() == "CONNECT":
                await self._connect_tunnel(target, reader, writer)
            else:
                await self._forward_http(method, target, version, lines[1:], reader, writer)
        except EgressPolicyError as exc:
            logger.info("Egress 拒绝 %s %s: %s", method, target, exc)
            await self._deny(writer, 403, str(exc))
        except Exception as exc:  # noqa: BLE001 出口异常按网关错误返回
            logger.info("Egress 代理失败 %s %s: %s", method, target, exc)
            await self._deny(writer, 502, "上游连接失败")

    async def _deny(self, writer: asyncio.StreamWriter, status: int, message: str) -> None:
        reason = {400: "Bad Request", 403: "Forbidden", 431: "Request Header Fields Too Large",
                  502: "Bad Gateway"}.get(status, "Error")
        body = message.encode("utf-8", "replace")[:500]
        try:
            writer.write(
                f"HTTP/1.1 {status} {reason}\r\nContent-Type: text/plain; charset=utf-8\r\n"
                f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                + body
            )
            await writer.drain()
        except Exception:  # noqa: BLE001 客户端已断开
            pass
        finally:
            writer.close()

    async def _connect_tunnel(
        self, target: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
    ) -> None:
        host, _, port_text = target.rpartition(":")
        if not host:
            raise EgressPolicyError("CONNECT 目标缺少主机名")
        try:
            port = int(port_text)
        except ValueError:
            raise EgressPolicyError("CONNECT 目标端口非法") from None
        ip = (await self.policy.resolve(host, port))[0]
        try:
            upstream_reader, upstream_writer = await asyncio.wait_for(
                asyncio.open_connection(ip, port), timeout=15,
            )
        except (OSError, asyncio.TimeoutError) as exc:
            raise EgressPolicyError(f"无法连接 {host}:{port}（{exc}）") from exc
        try:
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
        except Exception:  # noqa: BLE001 客户端断开
            upstream_writer.close()
            writer.close()
            return
        await self._pipe_both(reader, writer, upstream_reader, upstream_writer)

    async def _forward_http(
        self, method: str, target: str, version: str, header_lines: list[str],
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
    ) -> None:
        if not target.lower().startswith(("http://", "https://")):
            raise EgressPolicyError("代理只接受绝对 HTTP(S) URL")
        parts = urlsplit(target)
        if parts.scheme not in ("http", "https"):
            raise EgressPolicyError("代理只允许 HTTP(S)")
        host = _normalize_host(parts.hostname or "")
        try:
            port = parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError:
            raise EgressPolicyError("目标端口非法") from None
        ip = (await self.policy.resolve(host, port))[0]
        try:
            upstream_reader, upstream_writer = await asyncio.wait_for(
                asyncio.open_connection(ip, port), timeout=15,
            )
        except (OSError, asyncio.TimeoutError) as exc:
            raise EgressPolicyError(f"无法连接 {host}:{port}（{exc}）") from exc
        headers: list[str] = []
        upgrade = False
        for line in header_lines:
            if not line:
                continue
            name, _, value = line.partition(":")
            lower = name.strip().lower()
            if lower in ("proxy-connection", "proxy-authorization"):
                continue
            if lower == "connection":
                if "upgrade" in value.lower():
                    upgrade = True
                continue
            if lower == "upgrade":
                upgrade = True
            if lower == "host":
                host_header = host if port in (80, 443) else f"{host}:{port}"
                headers.append(f"Host: {host_header}")
                continue
            headers.append(line)
        path = parts.path or "/"
        if parts.query:
            path = f"{path}?{parts.query}"
        request = f"{method} {path} {version}\r\n" + "\r\n".join(headers) + "\r\n"
        if not upgrade:
            request += "Connection: close\r\n"
        request += "\r\n"
        try:
            upstream_writer.write(request.encode("iso-8859-1", "replace"))
            await upstream_writer.drain()
        except Exception as exc:  # noqa: BLE001
            upstream_writer.close()
            raise EgressPolicyError(f"写入上游失败（{exc}）") from exc
        await self._pipe_both(reader, writer, upstream_reader, upstream_writer)

    @staticmethod
    async def _pipe_both(
        client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter,
        upstream_reader: asyncio.StreamReader, upstream_writer: asyncio.StreamWriter,
    ) -> None:
        async def _pump(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            try:
                while True:
                    chunk = await src.read(64 * 1024)
                    if not chunk:
                        break
                    dst.write(chunk)
                    await dst.drain()
            except Exception:  # noqa: BLE001 连接中断属正常路径
                pass
            finally:
                try:
                    dst.close()
                except Exception:  # noqa: BLE001
                    pass

        await asyncio.gather(
            _pump(client_reader, upstream_writer),
            _pump(upstream_reader, client_writer),
            return_exceptions=True,
        )
        try:
            client_writer.close()
        except Exception:  # noqa: BLE001
            pass
