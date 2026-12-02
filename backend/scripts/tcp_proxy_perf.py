"""TCP 延迟/限速代理（性能测试专用，不进入生产链路）。

用于在独立的性能测试客户端容器中模拟 RTT 与带宽限制：
    python tcp_proxy_perf.py --listen 127.0.0.1:9301 \
        --target ai_plat_browser_service:9300 --delay-ms 25 --rate-kbps 2000

只转发 TCP 字节，不解析/修改 HTTP/WebSocket；两个方向分别限速。
"""
from __future__ import annotations

import argparse
import asyncio


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                delay_s: float, rate_bytes_s: float) -> None:
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            if delay_s:
                await asyncio.sleep(delay_s)
            if rate_bytes_s > 0:
                await asyncio.sleep(len(data) / rate_bytes_s)
            writer.write(data)
            await writer.drain()
    except Exception:  # noqa: BLE001 连接关闭
        pass
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass


async def handle(client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter,
                 target_host: str, target_port: int, delay_s: float,
                 rate_bytes_s: float) -> None:
    try:
        server_reader, server_writer = await asyncio.open_connection(target_host, target_port)
    except Exception:  # noqa: BLE001
        client_writer.close()
        return
    await asyncio.gather(
        _pipe(client_reader, server_writer, delay_s, rate_bytes_s),
        _pipe(server_reader, client_writer, delay_s, rate_bytes_s),
    )


async def main_async(args) -> None:
    host, _, port = args.listen.rpartition(":")
    target_host, _, target_port = args.target.rpartition(":")
    rate_bytes_s = args.rate_kbps * 1024 / 8 if args.rate_kbps > 0 else 0.0
    server = await asyncio.start_server(
        lambda r, w: handle(r, w, target_host, int(target_port),
                            args.delay_ms / 1000, rate_bytes_s),
        host or "127.0.0.1", int(port),
    )
    async with server:
        await server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--listen", default="127.0.0.1:9301")
    parser.add_argument("--target", default="ai_plat_browser_service:9300")
    parser.add_argument("--delay-ms", type=float, default=0)
    parser.add_argument("--rate-kbps", type=float, default=0)
    args = parser.parse_args()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
