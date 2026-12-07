#!/usr/bin/env python3
"""Computer 内浏览器自动化服务入口。

复用平台成熟的 Snapshot / Action / Tab / 下载上传实现，只把浏览器来源从
“独立启动 Chromium”切换为“连接 AIO 在容器内启动的 Chromium（CDP）”。
"""
from __future__ import annotations

import logging
import os

import uvicorn

from browser_service.main import app


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    port = int(os.getenv("BROWSER_SERVICE_PORT", "") or 9300)
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")


if __name__ == "__main__":
    main()
