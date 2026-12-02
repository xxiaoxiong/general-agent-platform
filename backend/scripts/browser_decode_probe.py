"""前端解码/绘制性能探针（Chromium 内 createImageBitmap + drawImage）。

说明：这是客户端渲染引擎的解码代理测量（1920×1200 JPEG），不是
``SandboxBrowserView.vue`` 组件的端到端耗时；Vue 组件开销仍需前端埋点。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, "/opt/browser")

_PAGE = """<!doctype html><html><body><canvas id="c" width="2560" height="1600"></canvas>
<script>
window.__decodeBench = async function(n) {
  const canvas = document.getElementById('c');
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = '#fff'; ctx.fillRect(0,0,2560,1600);
  ctx.fillStyle = '#111'; ctx.font = '28px sans-serif';
  for (let i=0;i<200;i++) ctx.fillText('clear text line ' + i, 40, 40 + i*7);
  const blobs = [];
  for (let i=0;i<5;i++) {
    blobs.push(await new Promise(r => canvas.toBlob(r, 'image/jpeg', 0.8)));
  }
  const times = [];
  for (let i=0;i<n;i++) {
    const blob = blobs[i % blobs.length];
    const t0 = performance.now();
    const bitmap = await createImageBitmap(blob);
    ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    bitmap.close();
    times.push(performance.now() - t0);
  }
  times.sort((a,b)=>a-b);
  const q = p => times[Math.min(times.length-1, Math.max(0, Math.round((times.length-1)*p)))];
  return {samples: times.length, p50_ms: q(0.5), p95_ms: q(0.95),
          p99_ms: q(0.99), max_ms: times[times.length-1]};
};
</script></body></html>"""


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:  # noqa: N802
        data = _PAGE.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def start_site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/"


async def main() -> int:
    os.environ.setdefault("BROWSER_SERVICE_TOKEN", "browser-decode-probe-token-0123456789")
    os.environ.setdefault("BROWSER_AGENT_ENABLED", "true")
    os.environ.setdefault("BROWSER_EGRESS_ENABLED", "false")
    os.environ.setdefault("BROWSER_TEST_ALLOW_PRIVATE", "true")
    os.environ.setdefault("BROWSER_DOWNLOAD_DIR", "/tmp/browser-decode-downloads")
    os.environ.setdefault("BROWSER_UPLOAD_DIR", "/tmp/browser-decode-uploads")
    from app.browser_service.manager import BrowserManager

    server, url = start_site()
    manager = BrowserManager()
    await manager.start()
    session = await manager.create_session(
        f"decode_{int(time.time())}", url, width=1280, height=800, mode="agent",
    )
    try:
        page = session.tabs[session.active_tab_id].page
        result = await page.evaluate("window.__decodeBench(100)")
        result["device_pixel_ratio"] = await page.evaluate("window.devicePixelRatio")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        with open("/tmp/browser-decode.json", "w", encoding="utf-8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
    finally:
        await manager.close_session(session.id)
        await manager.stop()
        server.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
