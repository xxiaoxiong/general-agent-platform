"""内置浏览器服务（browser-service）：共享 Chromium + 每会话独立 Context。

两种模式严格隔离（任务书 §3.2）：
- ``preview``：只允许 Preview Proxy 内部域名，保留原有 Sandbox Preview 行为；
- ``agent``：只允许公网 HTTP(S)，所有请求经本地 Egress Proxy（DNS/IP/端口校验），
  禁止内网 / 回环 / 云元数据 / Docker 服务名 / 非 HTTP(S) Scheme。

能力（任务书 §4.2）：
- 多 Page / Tab 管理、Popup 监听、活动 Tab 投屏；
- DOM Snapshot + Element Reference + 语义化 Action（click/fill/press/select/scroll/wait）；
- 真实下载捕获与受控文件存储；授权文件上传；
- Agent 与用户共用 ``action_lock``，控制租约版本 Fencing；
- Session 活跃度由 Agent API / 用户输入 / 租约共同更新，不只看 WebSocket。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import mimetypes
import os
import re
import socket
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import urlsplit

from .egress import EgressPolicy, EgressPolicyError, EgressProxy

logger = logging.getLogger("browser_service")


class BrowserDisabledError(Exception):
    """未配置内部服务令牌。"""


class BrowserCapacityError(Exception):
    """并发浏览器会话超限。"""


class BrowserNavigationError(Exception):
    """页面打开失败或目标地址不被允许。"""


class BrowserPolicyBlocked(Exception):
    """浏览器动作被安全策略拒绝。"""


class BrowserStaleRef(Exception):
    """旧 Snapshot / Element Reference 已失效。"""


class BrowserSessionClosedError(Exception):
    """会话已关闭。"""


class BrowserControlConflict(BrowserPolicyBlocked):
    """控制权冲突（用户接管中 / 租约版本过期）：Backend 可同步权威租约后重试。"""


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _utc_iso() -> str:
    import datetime

    return datetime.datetime.utcnow().isoformat()


_UNSAFE_FILENAME = re.compile(r"[^\w.\-\u4e00-\u9fff]+", re.UNICODE)
_DANGEROUS_TEXT = re.compile(
    r"付款|支付|转账|汇款|购买|下单|结账|充值|提现|删除|移除|注销|清空|"
    r"发送|提交|发布|上传|授权|确认支付|确认购买|"
    r"\b(?:pay|payment|purchase|checkout|transfer|delete|remove|destroy|"
    r"send|submit|publish|upload|authorize|confirm)\b",
    re.I,
)
_SAFE_KEYS = re.compile(
    r"^(?:[A-Za-z0-9+._-]{1,32}|"
    r"(?:Enter|Tab|Escape|Backspace|Delete|Space|ArrowUp|ArrowDown|ArrowLeft|"
    r"ArrowRight|PageUp|PageDown|Home|End|Insert|Shift|Control|Alt|Meta))$"
)


def _click_risk_reasons(info: dict) -> list[str]:
    """点击风险：只有真实位于表单内才按“表单提交按钮”处理。

    HTML 规范中 `<button>` 未显式声明 type 时 `el.type` 默认返回 "submit"，
    即使它不在任何 form 内（表格行里的“编辑/删除”）。只看 type 会把普通
    按钮全部误判为提交按钮并强制人工确认（L2-01 编辑按钮实录）。
    """
    reasons: list[str] = []
    in_form = bool(info.get("has_form"))
    if in_form and str(info.get("type") or "") in ("submit", "image"):
        reasons.append("目标为表单提交按钮")
    if in_form and str(info.get("tag") or "") == "button" and \
            str(info.get("type") or "").lower() not in ("button",):
        reasons.append("按钮可能提交表单")
    return reasons

# ── 服务端自有的 Snapshot / 风险判断脚本（模型不能提交 JS）──────────────────

_SNAPSHOT_JS = r"""
(args) => {
  const maxElements = Math.max(1, Math.min(500, args.maxElements || 120));
  const maxText = Math.max(0, Math.min(20000, args.maxText || 2000));
  const out = {title: document.title || '', url: location.href, elements: [], text: '', truncated: false};
  const doc = document.documentElement;
  out.viewport = {
    width: window.innerWidth,
    height: window.innerHeight,
    dpr: window.devicePixelRatio || 1,
  };
  out.layout = {
    scroll_width: doc ? doc.scrollWidth : 0,
    client_width: doc ? doc.clientWidth : 0,
    scroll_height: doc ? doc.scrollHeight : 0,
    client_height: doc ? doc.clientHeight : 0,
    horizontal_overflow: !!(doc && doc.scrollWidth > doc.clientWidth + 1),
  };
  const selector = [
    'a[href]', 'button', 'input:not([type="hidden"])', 'select', 'textarea',
    'summary', '[role="button"]', '[role="link"]', '[role="textbox"]',
    '[role="checkbox"]', '[role="combobox"]', '[role="menuitem"]',
    '[contenteditable="true"]', '[tabindex]:not([tabindex="-1"])',
    // 静态站点常用 span/div + 内联 onclick 实现可点击项（L1-01 待办文本）
    '[onclick]'
  ].join(',');
  const visible = (el) => {
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return false;
    const style = window.getComputedStyle(el);
    if (!style) return false;
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    if (parseFloat(style.opacity || '1') === 0) return false;
    return true;
  };
  const textOf = (el) => ((el.innerText || el.textContent || '') + '').replace(/\s+/g, ' ').trim();
  const nameOf = (el) => {
    const aria = (el.getAttribute('aria-label') || '').trim();
    if (aria) return aria;
    const labelledby = (el.getAttribute('aria-labelledby') || '').trim();
    if (labelledby) {
      const text = labelledby.split(/\s+/).map((id) => document.getElementById(id))
        .filter(Boolean).map(textOf).join(' ').trim();
      if (text) return text;
    }
    const id = (el.getAttribute('id') || '').trim();
    if (id) {
      try {
        const label = document.querySelector('label[for="' + id.replace(/"/g, '\\"') + '"]');
        if (label) {
          const text = textOf(label);
          if (text) return text;
        }
      } catch (e) { /* 非法 ID 忽略 */ }
    }
    const wrapper = el.closest ? el.closest('label') : null;
    if (wrapper) {
      const text = textOf(wrapper);
      if (text) return text;
    }
    const tag = el.tagName.toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') {
      const type = (el.type || '').toLowerCase();
      if (type === 'submit' || type === 'button' || type === 'reset') {
        const value = (el.value || '').trim();
        if (value) return value;
      }
      const placeholder = (el.getAttribute('placeholder') || '').trim();
      if (placeholder) return placeholder;
      const name = (el.getAttribute('name') || '').trim();
      if (name) return name;
      if (type === 'file') {
        const accept = (el.getAttribute('accept') || '').trim();
        if (accept) return 'file(' + accept + ')';
      }
    }
    const alt = (el.getAttribute('alt') || '').trim();
    if (alt) return alt;
    const title = (el.getAttribute('title') || '').trim();
    if (title) return title;
    return textOf(el).slice(0, 200);
  };
  const roleOf = (el) => {
    const explicit = (el.getAttribute('role') || '').trim();
    if (explicit) return explicit;
    const tag = el.tagName.toLowerCase();
    if (tag === 'a') return 'link';
    if (tag === 'button' || tag === 'summary') return 'button';
    if (tag === 'select') return 'combobox';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'input') {
      const type = (el.type || 'text').toLowerCase();
      if (['submit', 'button', 'reset', 'image'].includes(type)) return 'button';
      if (type === 'checkbox') return 'checkbox';
      if (type === 'radio') return 'radio';
      if (type === 'range') return 'slider';
      if (type === 'file') return 'file';
      return 'textbox';
    }
    if (el.isContentEditable) return 'textbox';
    // 非语义元素上的内联 onclick 视为可点击按钮（span/div 待办项等）
    if (typeof el.onclick === 'function' || el.hasAttribute('onclick')) return 'button';
    // 通过 addEventListener 绑定的可点击文本（cursor:pointer）也视为按钮
    try {
      if (textOf(el) && window.getComputedStyle(el).cursor === 'pointer') return 'button';
    } catch (e) { /* 计算样式失败时退回标签名 */ }
    return tag;
  };
  document.querySelectorAll('[data-gap-ref]').forEach((el) => el.removeAttribute('data-gap-ref'));
  let index = 0;
  const seen = new Set();
  const candidates = Array.from(document.querySelectorAll(selector));
  // 补充：addEventListener 绑定的可点击文本节点（无 onclick 属性、无 role），
  // 常见于 span/div 待办项、卡片、列表行；只收录文本 ≤200 且不含交互子元素的叶子节点。
  for (const el of document.querySelectorAll('span,div,li,td,p')) {
    if (!(el instanceof HTMLElement)) continue;
    try {
      if (window.getComputedStyle(el).cursor !== 'pointer') continue;
    } catch (e) { continue; }
    if (!visible(el)) continue;
    const text = textOf(el);
    if (!text || text.length > 200) continue;
    if (el.querySelector(selector)) continue;
    candidates.push(el);
  }
  for (const el of candidates) {
    if (!(el instanceof HTMLElement)) continue;
    if (seen.has(el)) continue;
    seen.add(el);
    // 文件输入框常被样式隐藏（display:none）并由“选择文件”按钮代理，
    // 但 set_input_files 仍可写入；必须让 Agent 在 Snapshot 中看到它。
    const isFileInput = el.tagName.toLowerCase() === 'input' &&
      (el.type || '').toLowerCase() === 'file';
    const shown = visible(el);
    if (!shown && !isFileInput) continue;
    const role = roleOf(el);
    if (!role || role === 'none' || role === 'presentation') continue;
    if (index >= maxElements) { out.truncated = true; break; }
    index += 1;
    const ref = 'e' + index;
    el.setAttribute('data-gap-ref', ref);
    const tag = el.tagName.toLowerCase();
    const inputType = tag === 'input' ? ((el.type || 'text') + '').toLowerCase() : '';
    const item = {
      element_id: ref, role: role, name: nameOf(el).slice(0, 300),
      placeholder: ((el.getAttribute('placeholder') || '') + '').slice(0, 200),
      input_type: inputType, enabled: !el.disabled, visible: shown,
      checked: null, filled: null, options: [], frame: 'main'
    };
    try {
      const rect = el.getBoundingClientRect();
      item.rect = {
        x: Math.round(rect.left), y: Math.round(rect.top),
        width: Math.round(rect.width), height: Math.round(rect.height),
      };
    } catch (e) { /* 布局不可用时省略坐标 */ }
    if (inputType === 'checkbox' || inputType === 'radio') item.checked = !!el.checked;
    if (inputType && inputType !== 'password') item.filled = !!(el.value || '').length;
    if (tag === 'select') {
      item.options = Array.from(el.options || []).slice(0, 40).map((o) => ((o.textContent || '').trim()));
      item.filled = el.selectedIndex >= 0;
    }
    if (tag === 'textarea') item.filled = !!(el.value || '').length;
    out.elements.push(item);
  }
  const text = (document.body ? document.body.innerText : '') || '';
  out.text = text.replace(/[ \t]+\n/g, '\n').trim().slice(0, maxText);
  out.truncated = out.truncated || text.length > maxText;
  return out;
}
"""

_RISK_JS = r"""
(el) => {
  const tag = el.tagName ? el.tagName.toLowerCase() : '';
  const type = (el.type || '').toLowerCase();
  const form = el.closest ? el.closest('form') : null;
  const text = ((el.innerText || el.value || el.getAttribute('aria-label') || '') + '')
    .replace(/\s+/g, ' ').trim().slice(0, 300);
  return {
    tag: tag, type: type, text: text, has_form: !!form,
    form_action: form ? (form.getAttribute('action') || '') : '',
    name: (el.getAttribute('name') || '').slice(0, 100)
  };
}
"""

_ACTIVE_ELEMENT_JS = r"""
() => {
  const el = document.activeElement;
  if (!el) return {tag: '', in_form: false};
  const form = el.closest ? el.closest('form') : null;
  return {
    tag: (el.tagName || '').toLowerCase(),
    type: ((el.type || '') + '').toLowerCase(),
    in_form: !!form,
    form_action: form ? (form.getAttribute('action') || '') : ''
  };
}
"""

_SEARCH_RESULTS_JS = r"""
() => {
  const out = [];
  const seen = new Set();
  const skipHost = /(^|\.)(bing\.com|baidu\.com|duckduckgo\.com|google\.[a-z.]+|microsoft\.com|msn\.com)$/i;
  const unwrap = (raw) => {
    try {
      const u = new URL(raw);
      if (/(^|\.)bing\.com$/i.test(u.hostname) && u.pathname.indexOf('/ck/a') === 0) {
        const encoded = u.searchParams.get('u') || '';
        if (encoded.indexOf('a1') === 0) {
          let b64 = encoded.slice(2).replace(/-/g, '+').replace(/_/g, '/');
          b64 += '='.repeat((4 - b64.length % 4) % 4);
          const decoded = atob(b64);
          if (/^https?:\/\//i.test(decoded)) return decoded;
        }
      }
    } catch (e) { /* 非标准 URL 直接保留 */ }
    return raw;
  };
  const add = (a) => {
    const href = unwrap(a && a.href ? a.href : '');
    if (!href || !/^https?:/i.test(href)) return;
    let host = '';
    try { host = new URL(href).hostname; } catch (e) { return; }
    if (skipHost.test(host)) return;
    const title = ((a.textContent || a.innerText || '') + '').replace(/\s+/g, ' ').trim();
    if (!title || title.length < 2) return;
    if (seen.has(href)) return;
    seen.add(href);
    out.push({title: title.slice(0, 200), url: href.slice(0, 2048), host: host.slice(0, 120)});
  };
  const selectors = [
    '#b_results li.b_algo h2 a', '#b_results h2 a',
    '#content_left .result h3 a', '#content_left h3 a',
    '.result__a', '.result__title a',
    'main a[href^="http"]', '#search a[href^="http"]'
  ];
  selectors.forEach((sel) => {
    document.querySelectorAll(sel).forEach((a) => { if (out.length < 12) add(a); });
  });
  if (out.length < 3) {
    const anchors = document.querySelectorAll('a[href^="http"]');
    for (const a of anchors) {
      if (out.length >= 12) break;
      add(a);
    }
  }
  return out;
}
"""


def _safe_filename(name: str) -> str:
    base = os.path.basename((name or "").replace("\\", "/")).strip()
    base = _UNSAFE_FILENAME.sub("_", base).strip("._")
    return (base or f"file-{uuid.uuid4().hex[:8]}")[:180]


@dataclass
class TabState:
    tab_id: str
    page: Any
    cdp: Any
    created_at: float = field(default_factory=time.monotonic)
    last_active: float = field(default_factory=time.monotonic)
    snapshot_id: str = ""
    snapshot_seq: int = 0
    elements: dict[str, dict] = field(default_factory=dict)
    url: str = ""
    title: str = ""

    def invalidate(self) -> None:
        self.snapshot_id = ""
        self.elements.clear()

    def to_dict(self, *, active: bool) -> dict:
        return {
            "tab_id": self.tab_id, "url": self.url, "title": self.title,
            "active": active, "ready": True,
        }


@dataclass
class BrowserSession:
    id: str
    mode: str
    url: str
    viewport: dict[str, int]
    context: Any
    tabs: dict[str, TabState]
    active_tab_id: str
    # local 模式：同一 Computer 内项目服务的精确 Origin 白名单（由 Backend 授权）
    allowed_origins: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.monotonic)
    last_active: float = field(default_factory=time.monotonic)
    clients: set[Any] = field(default_factory=set)
    screencast: bool = False
    screencast_tab_id: str = ""
    closed: bool = False
    latest_frame: bytes = b""
    last_frame_at: float = 0.0
    last_frame_sent_at: float = 0.0
    # 帧合并：只保留最新一帧，避免慢客户端/滚动时积压导致“越看越落后”
    pending_frame: Optional[dict] = None
    frame_event: asyncio.Event = field(default_factory=asyncio.Event)
    frame_task: Optional[asyncio.Task] = None
    action_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    download_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    tab_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    control_owner: str = "none"
    lease_version: int = 0
    # Agent 绑定的 preview 会话：Run 结束后仍保留供用户查看/接管，不能按
    # “无观看客户端”短空闲回收（只有显式 TTL 才回收）。
    persistent: bool = False
    # 会话级 TTL（秒）：由 Backend 的 DB TTL 传入，避免容器内 30 分钟默认 TTL
    # 提前回收长任务/长期观察会话；0 表示使用服务默认值。
    ttl_seconds: int = 0
    # 画面自适应（P4）：0=默认画质，逐级降低 JPEG 质量与投屏分辨率；
    # stream_stats 保存每个观看端最近上报的绘制帧率/帧龄（按连接隔离）。
    stream_level: int = 0
    stream_stats: dict[Any, tuple[float, float, float]] = field(default_factory=dict)
    stream_good_since: float = 0.0
    last_stream_level_change: float = 0.0
    download_dir: str = ""
    upload_dir: str = ""
    downloads: list[dict] = field(default_factory=list)
    download_seq: int = 0
    tab_seq: int = 0
    # 浏览器控制台/页面异常/失败请求（有界）：供 Agent 诊断“点击无反应/脚本未生效”
    console_log: list[dict] = field(default_factory=list)
    console_seq: int = 0
    network_log: list[dict] = field(default_factory=list)
    network_seq: int = 0
    # 原生 dialog（alert/confirm/prompt）：默认自动接受并记录，供业务流核对
    dialog_log: list[dict] = field(default_factory=list)
    dialog_seq: int = 0
    # 预置的 dialog 响应（accept/dismiss + prompt 文本）；为空时自动接受
    dialog_responses: list[dict] = field(default_factory=list)
    # 兼容旧字段名（外部代码/测试可能读取）
    @property
    def page(self) -> Any:
        tab = self.tabs.get(self.active_tab_id)
        return tab.page if tab else None

    @property
    def cdp(self) -> Any:
        tab = self.tabs.get(self.active_tab_id)
        return tab.cdp if tab else None

    @property
    def input_lock(self) -> asyncio.Lock:
        return self.action_lock


class BrowserManager:
    def __init__(self) -> None:
        self.token = (os.getenv("BROWSER_SERVICE_TOKEN") or "").strip()
        self.preview_domain = (
            os.getenv("BROWSER_PREVIEW_DOMAIN") or "preview.internal"
        ).strip().lower()
        self.max_sessions = max(1, _env_int("BROWSER_MAX_SESSIONS", 4))
        self.session_ttl = max(60, _env_int("BROWSER_SESSION_TTL", 1800))
        self.idle_timeout = max(15, _env_int("BROWSER_SESSION_IDLE_TIMEOUT", 120))
        self.default_width = max(320, _env_int("BROWSER_VIEWPORT_WIDTH", 1280))
        self.default_height = max(240, _env_int("BROWSER_VIEWPORT_HEIGHT", 800))
        # 画质与清晰度：JPEG 80 + 1.5x 设备像素，避免高分屏上把低分辨率帧放大发虚
        self.frame_quality = max(20, min(95, _env_int("BROWSER_FRAME_QUALITY", 80)))
        self.frame_interval = max(0.016, _env_float("BROWSER_FRAME_INTERVAL_MS", 30) / 1000.0)
        self.device_scale_factor = max(
            1.0, min(2.0, _env_float("BROWSER_DEVICE_SCALE_FACTOR", 1.5)),
        )
        self.empty_browser_timeout = max(60, _env_int("BROWSER_EMPTY_TIMEOUT", 300))
        # Agent 模式
        self.agent_enabled = _env_bool("BROWSER_AGENT_ENABLED", True)
        self.egress_enabled = _env_bool("BROWSER_EGRESS_ENABLED", True)
        self.egress_port = max(1, _env_int("BROWSER_EGRESS_PORT", 9310))
        # Sandbox 网络为 internal 时，公网出口由 Runner 上的统一 Egress Proxy
        # 提供；浏览器直接使用该代理，不再在容器内另起一份出口。
        self.external_egress_proxy = (
            os.getenv("COMPUTER_EGRESS_PROXY_URL") or "").strip().rstrip("/")
        self.max_tabs = max(1, _env_int("BROWSER_MAX_TABS", 8))
        self.snapshot_max_elements = max(1, _env_int("BROWSER_SNAPSHOT_MAX_ELEMENTS", 120))
        self.snapshot_max_text = max(0, _env_int("BROWSER_SNAPSHOT_MAX_TEXT", 2000))
        self.action_timeout = max(1.0, _env_float("BROWSER_ACTION_TIMEOUT_SECONDS", 20.0))
        self.navigation_timeout = max(1.0, _env_float("BROWSER_NAVIGATION_TIMEOUT_SECONDS", 30.0))
        self.max_download_bytes = max(1, _env_int("BROWSER_MAX_DOWNLOAD_MB", 50)) * 1024 * 1024
        self.max_upload_bytes = max(1, _env_int("BROWSER_MAX_UPLOAD_MB", 25)) * 1024 * 1024
        self.download_root = os.getenv("BROWSER_DOWNLOAD_DIR") or "/tmp/browser-downloads"
        self.upload_root = os.getenv("BROWSER_UPLOAD_DIR") or "/tmp/browser-uploads"
        # Computer 内运行：只连接目标容器已有的 Chromium（AIO 管理、VNC 同进程）。
        # 未配置 CDP 时直接失败，禁止回退到 Backend 本机启动浏览器。
        self.cdp_url = (os.getenv("COMPUTER_BROWSER_CDP_URL") or "").strip()
        # 下载文件位于 /workspace 时是用户交付物，关闭会话不得删除（任务书 §7.2）
        self.keep_downloads = _env_bool("BROWSER_KEEP_DOWNLOADS", False)
        # 仅测试环境：允许直连私有地址（生产 compose 不设置）
        self.test_allow_private = _env_bool("BROWSER_TEST_ALLOW_PRIVATE", False)
        self._playwright: Any = None
        self._browser: Any = None
        self._sessions: dict[str, BrowserSession] = {}
        self._lock = asyncio.Lock()
        self._reaper: Optional[asyncio.Task] = None
        self._empty_since: Optional[float] = None
        self._egress: Optional[EgressProxy] = None
        self._agent_policy = EgressPolicy()
        # 轻量确定性指标（不引入 Prometheus 客户端；/health 暴露给运维采集）
        self.metrics: dict[str, float] = {
            "sessions_created": 0,
            "session_create_ms_total": 0,
            "snapshots": 0,
            "actions_total": 0,
            "actions_succeeded": 0,
            "actions_failed": 0,
            "actions_blocked": 0,
            "actions_unknown": 0,
            "action_ms_total": 0,
            "downloads": 0,
            "download_bytes": 0,
            "uploads": 0,
            "crashes": 0,
            "control_switches": 0,
            "frames_sent": 0,
            "frames_dropped": 0,
        }

    # ── 生命周期 ──────────────────────────────────────────────────────────
    async def start(self) -> None:
        if not self.token:
            logger.warning("BROWSER_SERVICE_TOKEN 未配置：内置浏览器会话请求将全部拒绝")
        if (
            self.agent_enabled and self.egress_enabled
            and not self.test_allow_private and not self.external_egress_proxy
        ):
            self._egress = EgressProxy(host="127.0.0.1", port=self.egress_port)
            try:
                await self._egress.start()
            except Exception as exc:  # noqa: BLE001 入口代理失败时 Agent 模式 fail-closed
                logger.error("Browser Egress Proxy 启动失败，Agent 模式不可用: %s", exc)
                self._egress = None
        self._reaper = asyncio.create_task(self._reap_loop())

    async def stop(self) -> None:
        if self._reaper is not None:
            self._reaper.cancel()
            try:
                await self._reaper
            except asyncio.CancelledError:
                pass
            self._reaper = None
        await self._reset_browser()
        if self._egress is not None:
            await self._egress.stop()
            self._egress = None
        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception:  # noqa: BLE001 关闭失败不阻断进程退出
                pass
            self._playwright = None

    def stats(self) -> dict:
        return {
            "sessions": len(self._sessions),
            "tabs": sum(len(item.tabs) for item in self._sessions.values()),
            "downloads": sum(len(item.downloads) for item in self._sessions.values()),
            "browser": bool(self._browser is not None and self._browser.is_connected()),
            "agent_enabled": bool(
                self.agent_enabled
                and (self._egress is not None or self.external_egress_proxy
                     or self.test_allow_private)
            ),
            "egress": bool(self._egress is not None or self.external_egress_proxy),
            "metrics": {key: (round(value, 2) if isinstance(value, float) else value)
                        for key, value in self.metrics.items()},
        }

    def get(self, session_id: str) -> Optional[BrowserSession]:
        session = self._sessions.get(session_id)
        if session is None or session.closed:
            return None
        # Chromium 崩溃/重启后，旧 Context/Page 已失效但进程内字典仍保留。
        # 必须在这里识别为“会话不存在”，让 Backend 走 interrupted + recover，
        # 而不是继续返回一个无法操作的 Tab。
        browser = self._browser
        if browser is None or not browser.is_connected():
            session.closed = True
            self._sessions.pop(session_id, None)
            return None
        pages = [tab.page for tab in session.tabs.values() if tab.page is not None]
        try:
            alive = [page for page in pages if not page.is_closed()]
        except Exception:  # noqa: BLE001 连接已断开：按会话失效处理
            alive = []
        if not alive:
            session.closed = True
            self._sessions.pop(session_id, None)
            return None
        return session

    # ── 会话 ──────────────────────────────────────────────────────────────
    async def create_session(
        self, session_id: str, url: str, *, width: int, height: int,
        mode: str = "preview", allowed_origins: Optional[list[str]] = None,
        persistent: bool = False, ttl_seconds: int = 0,
    ) -> BrowserSession:
        started = time.monotonic()
        if not self.token:
            raise BrowserDisabledError("内置浏览器未启用（BROWSER_SERVICE_TOKEN 为空）")
        if mode not in ("preview", "agent", "local"):
            raise BrowserNavigationError("浏览器会话模式只能是 preview / agent / local")
        origins = [str(item).strip().rstrip("/") for item in (allowed_origins or [])
                   if str(item).strip()]
        if mode == "preview":
            if url and not self._allowed_url(url):
                raise BrowserNavigationError("只允许打开平台 Preview Proxy 的内部地址")
        elif mode == "local":
            # 同容器项目服务：只允许 Backend 授权的精确 Origin，且禁止控制面端口
            if not origins:
                raise BrowserNavigationError("local 模式必须携带授权 Origin")
            if url and not self._allowed_local(url, origins):
                raise BrowserNavigationError("只允许打开已授权的项目服务地址")
        else:
            if not self.agent_enabled:
                raise BrowserNavigationError("Agent 浏览器模式未启用（BROWSER_AGENT_ENABLED=false）")
            if (
                self._egress is None and not self.external_egress_proxy
                and not self.test_allow_private
            ):
                raise BrowserNavigationError("Agent 浏览器模式不可用：Egress Proxy 未启动")
            if url:
                self._check_agent_static(url)
        width = max(320, min(3840, int(width or self.default_width)))
        height = max(240, min(2160, int(height or self.default_height)))
        async with self._lock:
            if session_id in self._sessions:
                raise BrowserNavigationError("浏览器会话已存在")
            if len(self._sessions) >= self.max_sessions:
                raise BrowserCapacityError(
                    f"内置浏览器并发会话已达上限（{self.max_sessions}），请关闭其他会话后重试"
                )
            await self._ensure_browser()
            proxy = None
            if mode == "agent" and not self.test_allow_private:
                if self.external_egress_proxy:
                    proxy = {"server": self.external_egress_proxy}
                elif self._egress is not None:
                    proxy = {"server": f"http://127.0.0.1:{self._egress.port}"}
            context = await self._browser.new_context(
                viewport={"width": width, "height": height},
                # 实测：context 的 device_scale_factor 会覆盖进程级
                # --force-device-scale-factor。此处必须与投屏倍率一致，否则页面仍按
                # CSS 像素渲染（DPR=1），CDP 只是把 1280x800 放大成 1920x1200，
                # 高分屏文字发虚（§3.8.4 禁止伪造高分辨率）。
                device_scale_factor=self.device_scale_factor,
                accept_downloads=True,
                ignore_https_errors=(mode in ("preview", "local")),
                proxy=proxy,
                user_agent=(
                    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
                ),
            )
            session = BrowserSession(
                id=session_id, mode=mode, url=url,
                viewport={"width": width, "height": height},
                context=context, tabs={}, active_tab_id="",
                allowed_origins=origins,
                persistent=bool(persistent),
                ttl_seconds=max(60, int(ttl_seconds or self.session_ttl)),
            )
            session.download_dir = os.path.join(self.download_root, session_id)
            session.upload_dir = os.path.join(self.upload_root, session_id)
            os.makedirs(session.download_dir, exist_ok=True)
            os.makedirs(session.upload_dir, exist_ok=True)
            try:
                await context.route("**/*", lambda route: self._guard_route(session, route))
                await self._install_ws_guard(session, context)
                # Popup / window.open / 页面自建 Tab 统一登记（new_page 由 _attach_page 去重）
                context.on("page", lambda page: self._schedule_page_event(session, page))
            except Exception:  # noqa: BLE001 路由安装失败则关闭上下文
                await context.close()
                raise
            self._sessions[session_id] = session
            self._empty_since = None
        try:
            page = await context.new_page()
            page.set_default_timeout(int(self.action_timeout * 1000))
            tab = await self._attach_page(session, page, activate=True)
            if url:
                try:
                    response = await page.goto(
                        url, wait_until="domcontentloaded",
                        timeout=int(self.navigation_timeout * 1000),
                    )
                except Exception as exc:  # noqa: BLE001
                    # 慢站点超时但页面可能已开始渲染：不直接判定打开失败，
                    # 给 DOM 一个短的收尾窗口后返回当前页面，避免用户长时间等待后收到失败。
                    if "Timeout" not in type(exc).__name__:
                        raise
                    logger.info(
                        "浏览器初始导航超时，按已渲染内容继续 session=%s url=%s",
                        session_id, url[:200],
                    )
                    try:
                        await page.wait_for_load_state("domcontentloaded", timeout=3000)
                    except Exception:  # noqa: BLE001 页面仍未完成加载
                        pass
                    current_url = (page.url or "").lower()
                    if not current_url or current_url == "about:blank" or current_url.startswith("chrome-error"):
                        await self.close_session(session_id)
                        raise BrowserNavigationError(
                            "页面打开超时，目标地址未返回可渲染内容"
                        ) from exc
                    response = None
                if mode == "preview" and response is not None and response.status >= 400:
                    await self.close_session(session_id)
                    if response.status == 404:
                        raise BrowserNavigationError(
                            "预览上游返回 HTTP 404：服务已启动，但文档根目录下没有该页面。"
                            "请检查 start_service 的命令与 --directory 是否指向应用目录"
                            "（如 /workspace/我的应用，不要重复拼接 /workspace），"
                            "必要时 get_service_logs 后 stop_service 再以正确命令启动"
                        )
                    raise BrowserNavigationError(
                        f"预览上游返回 HTTP {response.status}，请确认服务已启动"
                    )
            session.url = page.url
            tab.url = page.url
            try:
                tab.title = await page.title()
            except Exception:  # noqa: BLE001 页面可能已关闭
                tab.title = ""
            self.metrics["sessions_created"] += 1
            self.metrics["session_create_ms_total"] += int((time.monotonic() - started) * 1000)
            return session
        except BrowserNavigationError:
            raise
        except Exception as exc:  # noqa: BLE001 Playwright 网络错误统一转换为可读信息
            await self.close_session(session_id)
            raise BrowserNavigationError(f"页面打开失败：{exc}") from exc

    async def close_session(self, session_id: str) -> None:
        session = self._sessions.pop(session_id, None)
        if session is None:
            return
        session.closed = True
        if session.frame_task is not None:
            session.frame_task.cancel()
            session.frame_task = None
        for websocket in list(session.clients):
            try:
                await websocket.close(code=1000)
            except Exception:  # noqa: BLE001 客户端可能已断开
                pass
        session.clients.clear()
        for tab in list(session.tabs.values()):
            try:
                await tab.cdp.send("Page.stopScreencast")
            except Exception:  # noqa: BLE001 未开始投屏或页面已关闭
                pass
        try:
            await session.context.close()
        except Exception as exc:  # noqa: BLE001 关闭失败只记日志
            logger.info("关闭浏览器 Context 失败 session=%s: %s", session_id, exc)
        keep_downloads = self.keep_downloads or session.download_dir.startswith("/workspace/")
        directories = [session.upload_dir]
        if not keep_downloads:
            directories.append(session.download_dir)
        for directory in directories:
            if not directory:
                continue
            try:
                for name in os.listdir(directory):
                    try:
                        os.remove(os.path.join(directory, name))
                    except OSError:
                        pass
                os.rmdir(directory)
            except OSError:
                pass

    def session_info(self, session: BrowserSession) -> dict:
        active = session.tabs.get(session.active_tab_id)
        return {
            "id": session.id,
            "mode": session.mode,
            "url": active.url if active else session.url,
            "title": active.title if active else "",
            "active_tab_id": session.active_tab_id,
            "tabs": [tab.to_dict(active=(tab.tab_id == session.active_tab_id))
                     for tab in session.tabs.values()],
            "viewport": session.viewport,
            "stream_level": session.stream_level,
            "control_owner": session.control_owner,
            "control_lease_version": session.lease_version,
        }

    # ── Tab / Page ────────────────────────────────────────────────────────
    async def _attach_page(self, session: BrowserSession, page: Any, *,
                           activate: bool = False) -> TabState:
        async with session.tab_lock:
            for tab in session.tabs.values():
                if tab.page is page:
                    if activate:
                        await self._switch_to(session, tab.tab_id)
                    return tab
            session.tab_seq += 1
            tab_id = f"tab_{session.tab_seq}"
            cdp = await session.context.new_cdp_session(page)
            tab = TabState(tab_id=tab_id, page=page, cdp=cdp, url=page.url)
            session.tabs[tab_id] = tab
            cdp.on("Page.screencastFrame", lambda event: self._schedule_frame(session, tab, event))
            page.on("framenavigated",
                    lambda frame: self._on_navigated(session, tab, frame))
            page.on("load", lambda: self._schedule_meta(session, tab))
            page.on("crash", lambda: self._schedule_error(session, "页面渲染进程崩溃"))
            page.on("close", lambda: self._schedule_page_close(session, tab_id))
            page.on("download", lambda download: self._schedule_download(session, download))
            # 控制台与未捕获异常：动作返回 succeeded 但页面无变化时，Agent 可据此
            # 定位脚本语法错误/运行时异常，而不是反复猜测（L1-03 实录）。
            page.on("console", lambda msg: self._record_console(session, tab_id, msg))
            page.on("pageerror", lambda exc: self._record_console(
                session, tab_id, exc, error=True))
            page.on("requestfailed", lambda request: self._record_network(
                session, tab_id, request))
            # 原生 dialog：Playwright 默认 dismiss 会让页面 confirm() 返回 false，
            # 应用里的“确认删除/确认提交”永远不执行（L2-01 实录）。这里自动
            # 接受并记录内容；危险动作的真实防护由点击前的高风险策略承担。
            page.on("dialog", lambda dialog: asyncio.create_task(
                self._handle_dialog(session, tab_id, dialog)))
            if not session.active_tab_id:
                session.active_tab_id = tab_id
            if activate:
                await self._switch_to(session, tab_id)
            return tab

    def _record_console(self, session: BrowserSession, tab_id: str, event: Any, *,
                        error: bool = False) -> None:
        """记录控制台消息与未捕获页面异常（有界，最多 300 条）。"""
        if session.closed:
            return
        try:
            if error:
                text = str(event)
                level = "error"
                kind = "pageerror"
            else:
                text = str(getattr(event, "text", "") or "")
                level = str(getattr(event, "type", "log") or "log")
                kind = "console"
        except Exception:  # noqa: BLE001 事件对象已失效
            return
        if not text:
            return
        session.console_seq += 1
        location = {}
        raw_location = getattr(event, "location", None)
        if raw_location is not None:
            try:
                location = {
                    "url": str(getattr(raw_location, "url", "") or "")[:500],
                    "line": int(getattr(raw_location, "line_number", 0) or 0),
                    "column": int(getattr(raw_location, "column_number", 0) or 0),
                }
            except Exception:  # noqa: BLE001
                location = {}
        session.console_log.append({
            "seq": session.console_seq,
            "tab_id": tab_id,
            "kind": kind,
            "level": level,
            "text": text[:4000],
            "location": location,
            "at": time.time(),
        })
        if len(session.console_log) > 300:
            del session.console_log[:-300]

    def _record_network(self, session: BrowserSession, tab_id: str, request: Any) -> None:
        """记录失败的网络请求（URL/方法/失败原因），供 Agent 定位请求地址错误。"""
        if session.closed:
            return
        try:
            failure = getattr(request, "failure", None)
            reason = ""
            if callable(failure):
                error = failure()
                reason = str(error or "")
            url = str(getattr(request, "url", "") or "")
            method = str(getattr(request, "method", "") or "")
        except Exception:  # noqa: BLE001 请求对象已失效
            return
        if not url:
            return
        session.network_seq += 1
        session.network_log.append({
            "seq": session.network_seq,
            "tab_id": tab_id,
            "method": method,
            "url": url[:1000],
            "failure": reason[:500],
            "at": time.time(),
        })
        if len(session.network_log) > 300:
            del session.network_log[:-300]

    async def _handle_dialog(self, session: BrowserSession, tab_id: str,
                             dialog: Any) -> None:
        """按预置响应处理原生 dialog，缺省自动接受并记录（有界 50 条）。"""
        if session.closed:
            return
        try:
            kind = str(getattr(dialog, "type", "") or "")
            message = str(getattr(dialog, "message", "") or "")
            responses = getattr(session, "dialog_responses", None)
            response = responses.pop(0) if responses else {}
            action = str(response.get("action") or "accept")
            prompt_text = str(response.get("prompt_text") or "")
            accepted = action != "dismiss"
            session.dialog_seq += 1
            session.dialog_log.append({
                "seq": session.dialog_seq,
                "tab_id": tab_id,
                "type": kind,
                "message": message[:1000],
                "at": time.time(),
                "accepted": accepted,
                "prompt_text": prompt_text[:500] if kind == "prompt" else "",
            })
            if len(session.dialog_log) > 50:
                del session.dialog_log[:-50]
            if accepted:
                if kind == "prompt" and prompt_text:
                    await dialog.accept(prompt_text)
                else:
                    await dialog.accept()
            else:
                await dialog.dismiss()
        except Exception:  # noqa: BLE001 页面已关闭/对话框已处理
            pass

    def queue_dialog_response(self, session: BrowserSession, *, action: str = "accept",
                              prompt_text: str = "") -> dict:
        """预置下一次原生 dialog 的响应（用于 prompt 输入/取消场景）。"""
        normalized = "dismiss" if str(action or "").lower() == "dismiss" else "accept"
        queue = getattr(session, "dialog_responses", None)
        if queue is None:
            session.dialog_responses = []
            queue = session.dialog_responses
        if len(queue) >= 10:
            return {"queued": len(queue), "action": normalized,
                    "error": "dialog 响应队列已满，请先处理当前弹窗"}
        queue.append({"action": normalized, "prompt_text": str(prompt_text or "")[:500]})
        return {"queued": len(queue), "action": normalized,
                "prompt_text": str(prompt_text or "")[:500]}

    def console(self, session: BrowserSession, tab_id: str = "",
                limit: int = 100) -> dict:
        rows = [
            item for item in session.console_log
            if not tab_id or item.get("tab_id") == tab_id
        ]
        requests = [
            item for item in session.network_log
            if not tab_id or item.get("tab_id") == tab_id
        ]
        dialogs = [
            item for item in (getattr(session, "dialog_log", None) or [])
            if not tab_id or item.get("tab_id") == tab_id
        ]
        bounded = max(1, min(int(limit or 100), 300))
        return {
            "session_id": session.id,
            "tab_id": tab_id or session.active_tab_id,
            "total": len(rows),
            "error_count": sum(
                1 for item in rows
                if item.get("kind") == "pageerror" or item.get("level") == "error"
            ),
            "entries": rows[-bounded:],
            "failed_request_count": len(requests),
            "failed_requests": requests[-bounded:],
            "dialog_count": len(dialogs),
            "dialogs": dialogs[-bounded:],
        }

    async def _on_new_page(self, session: BrowserSession, page: Any) -> None:
        if session.closed:
            return
        try:
            opener = await page.opener()
        except Exception:  # noqa: BLE001 页面可能已关闭
            opener = None
        tab = await self._attach_page(session, page, activate=False)
        page.set_default_timeout(int(self.action_timeout * 1000))
        if opener is not None:
            # Popup：自动切到新页面并通知客户端
            await self._switch_to(session, tab.tab_id)
        await self._broadcast_text(session, json.dumps({
            "type": "tabs", "tabs": [
                item.to_dict(active=(item.tab_id == session.active_tab_id))
                for item in session.tabs.values()
            ], "active_tab_id": session.active_tab_id,
        }, ensure_ascii=False))

    def _schedule_page_event(self, session: BrowserSession, page: Any) -> None:
        if session.closed:
            return
        asyncio.create_task(self._on_new_page(session, page))

    def _schedule_page_close(self, session: BrowserSession, tab_id: str) -> None:
        if session.closed:
            return
        asyncio.create_task(self._on_page_closed(session, tab_id))

    async def _on_page_closed(self, session: BrowserSession, tab_id: str) -> None:
        if session.closed:
            return
        tab = session.tabs.pop(tab_id, None)
        if tab is None:
            return
        if session.active_tab_id == tab_id:
            session.active_tab_id = ""
            if session.tabs:
                await self._switch_to(session, next(iter(session.tabs)))
            else:
                try:
                    page = await session.context.new_page()
                    page.set_default_timeout(int(self.action_timeout * 1000))
                    await self._attach_page(session, page, activate=True)
                except Exception:  # noqa: BLE001 上下文关闭中
                    pass
        await self._broadcast_text(session, json.dumps({
            "type": "tabs", "active_tab_id": session.active_tab_id,
            "tabs": [
                item.to_dict(active=(item.tab_id == session.active_tab_id))
                for item in session.tabs.values()
            ],
        }, ensure_ascii=False))

    async def _switch_to(self, session: BrowserSession, tab_id: str) -> None:
        tab = session.tabs.get(tab_id)
        if tab is None:
            raise BrowserNavigationError("Tab 不存在或已关闭")
        if session.active_tab_id == tab_id:
            try:
                await tab.page.bring_to_front()
            except Exception:  # noqa: BLE001 页面可能已关闭
                pass
            return
        session.screencast = False
        old = session.tabs.get(session.active_tab_id)
        if old is not None:
            try:
                await old.cdp.send("Page.stopScreencast")
            except Exception:  # noqa: BLE001
                pass
        session.active_tab_id = tab_id
        session.screencast_tab_id = ""
        session.latest_frame = b""
        try:
            await tab.page.bring_to_front()
            tab.title = await tab.page.title()
            tab.url = tab.page.url
        except Exception:  # noqa: BLE001 页面可能已关闭
            pass
        session.url = tab.url
        tab.last_active = time.monotonic()
        if session.clients:
            await self._start_screencast(session)
        await self._broadcast_text(session, json.dumps({
            "type": "meta", "url": tab.url, "title": tab.title,
            "active_tab_id": tab_id,
        }, ensure_ascii=False))

    # ── 客户端接入 / 输入 ─────────────────────────────────────────────────
    async def attach(self, session: BrowserSession, websocket: Any) -> None:
        session.clients.add(websocket)
        session.last_active = time.monotonic()
        await websocket.send_text(json.dumps({
            "type": "viewport",
            "width": session.viewport["width"],
            "height": session.viewport["height"],
            "mode": session.mode,
            "control_owner": session.control_owner,
            "control_lease_version": session.lease_version,
        }))
        await websocket.send_text(json.dumps({
            "type": "tabs", "active_tab_id": session.active_tab_id,
            "tabs": [
                item.to_dict(active=(item.tab_id == session.active_tab_id))
                for item in session.tabs.values()
            ],
        }, ensure_ascii=False))
        if not session.screencast:
            await self._start_screencast(session)
        if session.latest_frame:
            try:
                await websocket.send_bytes(session.latest_frame)
            except Exception:  # noqa: BLE001 首个帧发送失败不阻断后续
                pass
        await self._send_meta(session)

    async def detach(self, session: BrowserSession, websocket: Any) -> None:
        session.clients.discard(websocket)
        session.stream_stats.pop(id(websocket), None)
        session.last_active = time.monotonic()
        if session.closed or session.clients:
            return
        # 无客户端时停止投屏，避免服务端 Chromium 空转（不关闭 Agent 会话）
        session.screencast = False
        if session.frame_task is not None:
            session.frame_task.cancel()
            session.frame_task = None
        session.pending_frame = None
        # 断线/空闲后重新接入不先显示旧帧
        session.latest_frame = b""
        tab = session.tabs.get(session.active_tab_id)
        if tab is not None:
            try:
                await tab.cdp.send("Page.stopScreencast")
            except Exception:  # noqa: BLE001 页面可能已关闭
                pass

    def _apply_user_input(self, session: BrowserSession, message: dict) -> None:
        """Agent 模式下用户输入必须携带有效控制租约版本。"""
        if session.mode != "agent":
            return
        kind = str(message.get("type") or "")
        if kind in ("resize", "stream_stats"):
            return
        owner = str(message.get("control_owner") or "")
        try:
            version = int(message.get("lease_version") or 0)
        except (TypeError, ValueError):
            version = 0
        if owner != "user":
            raise BrowserPolicyBlocked("当前不是用户控制状态")
        if version <= 0 or version < session.lease_version:
            raise BrowserPolicyBlocked("控制租约版本已过期")
        if session.control_owner != "user":
            self.metrics["control_switches"] += 1
        session.control_owner = "user"
        session.lease_version = version

    async def handle_input(self, session: BrowserSession, message: dict,
                           websocket: Any = None) -> None:
        """执行一条来自控制台的输入消息（Backend 已做用户 ACL / 租约校验）。"""
        if session.closed:
            return
        kind = str(message.get("type") or "")
        if kind == "stream_stats":
            # 观看质量上报不改变页面，也不要求控制租约
            await self.apply_stream_stats(session, websocket, message)
            return
        try:
            self._apply_user_input(session, message)
        except BrowserPolicyBlocked as exc:
            logger.info("拒绝用户输入 session=%s: %s", session.id, exc)
            return
        async with session.action_lock:
            tab = session.tabs.get(session.active_tab_id)
            if tab is None:
                return
            page = tab.page
            try:
                if kind == "mouse":
                    await self._handle_mouse(session, page, message)
                elif kind == "key":
                    action = str(message.get("action") or "")
                    key = str(message.get("key") or "")[:32]
                    if not key:
                        return
                    if action == "down":
                        await page.keyboard.down(key)
                    elif action == "up":
                        await page.keyboard.up(key)
                    elif action == "press":
                        await page.keyboard.press(key)
                elif kind == "shortcut":
                    keys = str(message.get("keys") or "")[:64]
                    if keys:
                        await page.keyboard.press(keys)
                elif kind == "text":
                    text = str(message.get("text") or "")[:4096]
                    if text:
                        await page.keyboard.insert_text(text)
                elif kind == "resize":
                    await self._resize(session, message)
                elif kind == "navigate":
                    action = str(message.get("action") or "")
                    if action == "back":
                        await page.go_back(wait_until="domcontentloaded")
                    elif action == "forward":
                        await page.go_forward(wait_until="domcontentloaded")
                    elif action == "reload":
                        await page.reload(wait_until="domcontentloaded")
                    tab.invalidate()
            except Exception as exc:  # noqa: BLE001 输入失败不终止连接
                logger.info("浏览器输入执行失败 session=%s type=%s: %s", session.id, kind, exc)
            finally:
                session.last_active = time.monotonic()

    async def _handle_mouse(self, session: BrowserSession, page: Any, message: dict) -> None:
        action = str(message.get("action") or "")
        width = session.viewport["width"]
        height = session.viewport["height"]
        try:
            x = max(0.0, min(float(width), float(message.get("x") or 0)))
            y = max(0.0, min(float(height), float(message.get("y") or 0)))
        except (TypeError, ValueError):
            return
        button = str(message.get("button") or "left")
        if button not in ("left", "right", "middle"):
            button = "left"
        if action == "move":
            await page.mouse.move(x, y)
        elif action == "down":
            await page.mouse.move(x, y)
            await page.mouse.down(button=button)
        elif action == "up":
            await page.mouse.up(button=button)
        elif action == "dblclick":
            await page.mouse.dblclick(x, y, button=button)
        elif action == "wheel":
            await page.mouse.wheel(
                float(message.get("deltaX") or 0), float(message.get("deltaY") or 0),
            )

    async def resize(self, session: BrowserSession, width: int, height: int) -> dict:
        """调整活动会话视口（供 Backend 的 browser_open 复用会话时切换视口）。"""
        await self._resize(session, {"width": width, "height": height})
        return self.session_info(session)

    async def _resize(self, session: BrowserSession, message: dict) -> None:
        try:
            width = max(320, min(3840, int(message.get("width") or 0)))
            height = max(240, min(2160, int(message.get("height") or 0)))
        except (TypeError, ValueError):
            return
        if width == session.viewport["width"] and height == session.viewport["height"]:
            return
        # 视口变化后旧尺寸的帧会闪一下：清掉旧帧，等新尺寸帧到达再显示
        session.latest_frame = b""
        session.pending_frame = None
        session.viewport = {"width": width, "height": height}
        tab = session.tabs.get(session.active_tab_id)
        if tab is not None:
            await tab.page.set_viewport_size({"width": width, "height": height})
        if session.screencast:
            await self._stop_screencast(session)
            await self._start_screencast(session)
        await self._broadcast_text(session, json.dumps({
            "type": "viewport", "width": width, "height": height,
        }))

    # ── 路由 / WebSocket 守卫 ─────────────────────────────────────────────
    async def _guard_route(self, session: BrowserSession, route: Any) -> None:
        url = route.request.url
        try:
            scheme = urlsplit(url).scheme.lower()
            if scheme in ("data", "blob", "about", "chrome-error", "chromewebdata"):
                await route.continue_()
                return
            if scheme not in ("http", "https"):
                raise BrowserPolicyBlocked(f"禁止加载 {scheme}:// 资源")
            if session.mode == "preview":
                if not self._allowed_url(url):
                    raise BrowserPolicyBlocked("Preview 会话只能访问 Preview Proxy 内部地址")
            elif session.mode == "local":
                if not self._allowed_local(url, session.allowed_origins):
                    raise BrowserPolicyBlocked("local 会话只能访问已授权的项目服务地址")
            else:
                self._check_agent_static(url)
            await route.continue_()
        except BrowserPolicyBlocked as exc:
            logger.info("拦截浏览器请求 session=%s url=%s: %s", session.id, url[:200], exc)
            await route.abort("blockedbyclient")
        except Exception:  # noqa: BLE001 路由处理异常按阻断处理（fail-closed）
            try:
                await route.abort("blockedbyclient")
            except Exception:
                pass

    async def _install_ws_guard(self, session: BrowserSession, context: Any) -> None:
        route_ws = getattr(context, "route_web_socket", None)
        if route_ws is None:
            return

        async def _guard(ws_route: Any) -> None:
            url = str(getattr(ws_route, "url", "") or "")
            allowed = True
            try:
                scheme = urlsplit(url).scheme.lower()
                if scheme not in ("ws", "wss"):
                    raise BrowserPolicyBlocked("只允许 WebSocket 连接")
                http_url = "http" + url[2:] if scheme == "ws" else "https" + url[3:]
                if session.mode == "preview":
                    allowed = self._allowed_url(http_url)
                elif session.mode == "local":
                    allowed = self._allowed_local(http_url, session.allowed_origins)
                else:
                    self._check_agent_static(http_url)
            except Exception:  # noqa: BLE001 未授权 WS 一律关闭
                allowed = False
            if not allowed:
                logger.info("拦截 WebSocket session=%s url=%s", session.id, url[:200])
                try:
                    result = ws_route.close()
                    if asyncio.iscoroutine(result):
                        await result
                except Exception:  # noqa: BLE001
                    pass
                return
            try:
                result = ws_route.connect_to_server()
                if asyncio.iscoroutine(result):
                    await result
            except Exception as exc:  # noqa: BLE001
                logger.info("WebSocket 上游连接失败 session=%s: %s", session.id, exc)
                try:
                    result = ws_route.close()
                    if asyncio.iscoroutine(result):
                        await result
                except Exception:  # noqa: BLE001
                    pass

        try:
            await route_ws("**/*", _guard)
        except Exception as exc:  # noqa: BLE001 旧版本 Playwright 不支持时降级为 HTTP 层防护
            logger.info("route_web_socket 不可用，WebSocket 由 Egress Proxy 校验: %s", exc)

    # ── Snapshot / Action ─────────────────────────────────────────────────
    def _tab(self, session: BrowserSession, tab_id: str) -> TabState:
        if session.closed:
            raise BrowserSessionClosedError("浏览器会话已关闭")
        tab = session.tabs.get(tab_id or session.active_tab_id)
        if tab is None:
            raise BrowserNavigationError("Tab 不存在或已关闭，请重新获取 Tab 列表")
        return tab

    async def snapshot(self, session: BrowserSession, tab_id: str = "") -> dict:
        async with session.action_lock:
            tab = self._tab(session, tab_id)
            try:
                data = await tab.page.evaluate(_SNAPSHOT_JS, {
                    "maxElements": self.snapshot_max_elements,
                    "maxText": self.snapshot_max_text,
                })
            except Exception as exc:  # noqa: BLE001 页面崩溃/已关闭
                raise BrowserNavigationError(f"获取页面结构失败：{exc}") from exc
            tab.snapshot_seq += 1
            tab.snapshot_id = f"snap_{tab.snapshot_seq}"
            tab.elements = {
                str(item.get("element_id")): dict(item)
                for item in (data.get("elements") or [])
            }
            tab.url = str(data.get("url") or tab.url)
            tab.title = str(data.get("title") or tab.title)
            session.url = tab.url
            session.last_active = time.monotonic()
            tab.last_active = session.last_active
            self.metrics["snapshots"] += 1
            return {
                "session_id": session.id,
                "tab_id": tab.tab_id,
                "snapshot_id": tab.snapshot_id,
                "url": tab.url,
                "title": tab.title,
                "elements": data.get("elements") or [],
                "element_count": len(data.get("elements") or []),
                "text_excerpt": str(data.get("text") or ""),
                "truncated": bool(data.get("truncated")),
                "content_kind": "untrusted_web_content",
                "viewport": data.get("viewport") or {},
                "layout": data.get("layout") or {},
            }

    async def search_results(self, session: BrowserSession, *, tab_id: str = "",
                             wait_ms: int = 6000) -> dict:
        """从当前搜索结果页提取结构化结果（title / url），供模型直接打开来源。"""
        async with session.action_lock:
            tab = self._tab(session, tab_id)
            try:
                await tab.page.wait_for_selector(
                    "#b_results, #content_left, .result, .results",
                    timeout=max(500, min(15000, int(wait_ms))),
                )
            except Exception:  # noqa: BLE001 搜索引擎结构差异 / 无结果时继续尝试提取
                pass
            await asyncio.sleep(0.15)
            try:
                results = await tab.page.evaluate(_SEARCH_RESULTS_JS) or []
            except Exception as exc:  # noqa: BLE001 页面关闭/导航中断
                raise BrowserNavigationError(f"从搜索结果页提取结果失败：{exc}") from exc
            tab.url = tab.page.url
            session.url = tab.url
            try:
                title = await tab.page.title()
            except Exception:  # noqa: BLE001
                title = tab.title
            tab.title = title
            return {
                "url": tab.url,
                "title": title,
                "results": [
                    item for item in results
                    if isinstance(item, dict) and item.get("url")
                ][:12],
            }

    def _apply_agent_control(self, session: BrowserSession, payload: dict) -> None:
        if session.mode != "agent":
            return
        try:
            version = int(payload.get("expected_lease_version") or 0)
        except (TypeError, ValueError):
            version = 0
        if version <= 0:
            raise BrowserControlConflict("缺少控制租约版本，拒绝执行浏览器动作")
        if version < session.lease_version:
            raise BrowserControlConflict(
                f"控制租约版本已过期（提交 {version}，当前 {session.lease_version}），"
                "请重新获取控制权"
            )
        if session.control_owner == "user":
            raise BrowserControlConflict("用户正在接管浏览器，Agent 操作已暂停")
        if session.control_owner != "agent":
            self.metrics["control_switches"] += 1
        session.control_owner = "agent"
        session.lease_version = version

    def set_control(self, session: BrowserSession, *, owner: str, version: int) -> dict:
        """同步控制权（Backend 数据库租约是权威记录）。

        用户交还必须显式同步：否则 Browser Service 会一直认为用户仍持有控制权，
        Agent 动作被永久拒绝（表现为交还后所有 browser_* 工具持续失败）。
        """
        if session.mode != "agent":
            return {
                "id": session.id, "control_owner": session.control_owner,
                "control_lease_version": session.lease_version,
            }
        if owner not in ("none", "user", "agent"):
            raise BrowserPolicyBlocked("control_owner 只能为 none / user / agent")
        if owner == "agent" and int(version or 0) <= 0:
            raise BrowserControlConflict("同步 Agent 控制权缺少租约版本")
        if session.control_owner != owner:
            self.metrics["control_switches"] += 1
        session.control_owner = owner
        session.lease_version = max(int(session.lease_version or 0), int(version or 0))
        session.last_active = time.monotonic()
        return {
            "id": session.id, "control_owner": session.control_owner,
            "control_lease_version": session.lease_version,
        }

    async def _assess_risk(self, tab: TabState, action: str, payload: dict) -> dict:
        """基于真实 DOM 判断动作风险（不依赖模型自述）。"""
        reasons: list[str] = []
        target = ""
        impact = ""
        info: dict = {}
        element_id = str(payload.get("element_id") or "")
        if element_id:
            locator = tab.page.locator(f'[data-gap-ref="{element_id}"]')
            try:
                info = await locator.evaluate(_RISK_JS) or {}
            except Exception:  # noqa: BLE001 元素已失效时由调用方处理
                info = {}
        text = " ".join(str(info.get(key) or "") for key in ("text", "name")).strip()
        target = text[:200]
        if action == "click":
            reasons.extend(_click_risk_reasons(info))
            if _DANGEROUS_TEXT.search(text):
                reasons.append("目标文本包含付款/删除/发送/发布等高风险语义")
        elif action == "press":
            key = str(payload.get("key") or "")
            if key == "Enter":
                try:
                    active = await tab.page.evaluate(_ACTIVE_ELEMENT_JS) or {}
                except Exception:  # noqa: BLE001
                    active = {}
                if active.get("in_form") and active.get("type") != "button":
                    reasons.append("Enter 可能提交表单")
        elif action == "fill":
            if _DANGEROUS_TEXT.search(str(payload.get("value") or "")):
                # 填写本身不危险；只有值含明显支付/删除语义才提示
                pass
        if reasons:
            impact = "、".join(reasons)
        return {
            "dangerous": bool(reasons),
            "reasons": reasons,
            "business_impact": impact,
            "target": target,
            "site": str(tab.title or ""),
        }

    def _record_action(self, result: dict) -> None:
        """动作指标（确定性计数，供 /health 采集；不记录敏感参数）。"""
        self.metrics["actions_total"] += 1
        status = str(result.get("status") or "")
        key = {
            "succeeded": "actions_succeeded",
            "failed": "actions_failed",
            "blocked": "actions_blocked",
            "unknown": "actions_unknown",
        }.get(status)
        if key:
            self.metrics[key] += 1
        try:
            self.metrics["action_ms_total"] += int(result.get("duration_ms") or 0)
        except (TypeError, ValueError):
            pass

    async def _element_center(
        self, session: BrowserSession, tab: TabState, element_id: str,
    ) -> dict:
        """元素中心点（视口比例）——仅供控制台绘制 Agent 光标，不进入模型上下文。"""
        if not element_id:
            return {}
        try:
            locator = tab.page.locator(f'[data-gap-ref="{element_id}"]')
            if await locator.count() != 1:
                return {}
            try:
                await locator.scroll_into_view_if_needed(timeout=1500)
            except Exception:  # noqa: BLE001 已可见 / 页面变化时继续取包围盒
                pass
            box = await locator.bounding_box()
        except Exception:  # noqa: BLE001 元素失效不影响真实动作执行
            return {}
        if not box:
            return {}
        width = max(1, int(session.viewport.get("width") or 1))
        height = max(1, int(session.viewport.get("height") or 1))
        x = max(0.0, min(float(width), float(box.get("x") or 0) + float(box.get("width") or 0) / 2))
        y = max(0.0, min(float(height), float(box.get("y") or 0) + float(box.get("height") or 0) / 2))
        return {
            "x": round(x, 1), "y": round(y, 1),
            "x_ratio": round(x / width, 4), "y_ratio": round(y / height, 4),
        }

    async def _broadcast_activity(
        self, session: BrowserSession, *, action: str, phase: str,
        point: Optional[dict] = None, element_id: str = "",
        label: str = "", status: str = "", url: str = "",
    ) -> None:
        """向控制台广播 Agent 可见动作（点击位置 / 导航 / 结果），便于实时观察。"""
        if not session.clients:
            return
        payload: dict[str, Any] = {
            "type": "action", "action": action, "phase": phase,
            "tab_id": session.active_tab_id,
        }
        if point:
            payload.update(point)
        if element_id:
            payload["element_id"] = element_id
        if label:
            payload["label"] = label[:80]
        if status:
            payload["status"] = status
        if url:
            payload["url"] = url[:2048]
        await self._broadcast_text(session, json.dumps(payload, ensure_ascii=False))

    async def perform_action(self, session: BrowserSession, payload: dict) -> dict:
        started = time.monotonic()
        action = str(payload.get("action") or "").strip().lower()
        result: dict[str, Any] = {
            "action_id": str(payload.get("action_id") or ""),
            "tab_id": str(payload.get("tab_id") or ""),
            "action": action,
            "status": "failed",
            "error_type": "",
            "message": "",
            "duration_ms": 0,
            "url_before": "",
            "url_after": "",
            "title_after": "",
            "navigated": False,
            "snapshot_valid": False,
            "needs_snapshot": False,
            "element_state": {},
        }
        try:
            self._apply_agent_control(session, payload)
        except BrowserPolicyBlocked as exc:
            result.update(status="blocked", error_type="control_lease_invalid",
                          message=str(exc))
            result["duration_ms"] = int((time.monotonic() - started) * 1000)
            self._record_action(result)
            return result
        activity_point: dict = {}
        activity_label = ""
        activity_element_id = ""
        try:
            async with session.action_lock:
                tab = self._tab(session, result["tab_id"])
                result["tab_id"] = tab.tab_id
                result["url_before"] = tab.page.url
                before_url = tab.page.url
                snapshot_id = str(payload.get("snapshot_id") or "")
                element_id = str(payload.get("element_id") or "")
                if action in ("click", "fill", "press", "select") and element_id:
                    if not snapshot_id or snapshot_id != tab.snapshot_id:
                        raise BrowserStaleRef(
                            "元素引用已失效（页面已变化或 Snapshot 已过期），请重新获取页面结构"
                        )
                    if element_id not in tab.elements:
                        raise BrowserStaleRef("元素引用不存在，请重新获取页面结构")
                risk = await self._assess_risk(tab, action, payload)
                if risk.get("dangerous") and not bool(payload.get("allow_dangerous")):
                    result.update(
                        status="blocked", error_type="confirmation_required",
                        message=(
                            "该动作可能产生不可撤销的外部副作用（"
                            + "、".join(risk.get("reasons") or [])
                            + "），已阻止执行。请调用 browser_confirm_action 走人工审批后再执行"
                        ),
                        risk=risk,
                    )
                    result["duration_ms"] = int((time.monotonic() - started) * 1000)
                    await self._broadcast_activity(
                        session, action=action, phase="blocked",
                        label=str(risk.get("target") or ""), status="blocked",
                    )
                    self._record_action(result)
                    return result
                result["risk"] = risk
                activity_label = str((tab.elements.get(element_id) or {}).get("name") or "")
                activity_element_id = element_id
                if action in ("click", "fill", "press", "select") and element_id:
                    activity_point = await self._element_center(session, tab, element_id)
                elif action in ("scroll", "wait"):
                    activity_point = {"x_ratio": 0.5, "y_ratio": 0.5}
                await self._broadcast_activity(
                    session, action=action, phase="start", point=activity_point,
                    element_id=element_id, label=activity_label,
                    url=str(payload.get("value") or "") if action == "navigate" else "",
                )
                if action == "navigate":
                    await self._do_navigate(session, tab, str(payload.get("value") or ""))
                elif action == "click":
                    await self._do_click(tab, element_id)
                elif action == "fill":
                    result["element_state"] = await self._do_fill(
                        tab, element_id, str(payload.get("value") or ""),
                    )
                elif action == "press":
                    await self._do_press(tab, element_id, str(payload.get("key") or ""))
                elif action == "select":
                    result["element_state"] = await self._do_select(
                        tab, element_id,
                        str(payload.get("option") or ""), str(payload.get("value") or ""),
                    )
                elif action == "scroll":
                    await self._do_scroll(tab, payload)
                elif action == "wait":
                    await self._do_wait(tab, payload)
                else:
                    raise BrowserPolicyBlocked(f"不支持的浏览器动作：{action}")
                await asyncio.sleep(0.05)
                try:
                    result["url_after"] = tab.page.url
                    result["title_after"] = await tab.page.title()
                    tab.url = result["url_after"]
                    tab.title = result["title_after"]
                except Exception:  # noqa: BLE001 页面关闭后保留旧值
                    result["url_after"] = before_url
                session.url = result["url_after"]
                session.last_active = time.monotonic()
                tab.last_active = session.last_active
                result["navigated"] = result["url_after"] != before_url
                result["snapshot_valid"] = bool(tab.snapshot_id) and tab.snapshot_id == snapshot_id \
                    and not result["navigated"]
                result["needs_snapshot"] = (
                    result["navigated"] or action in ("click", "press", "select", "navigate")
                )
                if result["navigated"] or action == "navigate":
                    tab.invalidate()
                    result["snapshot_valid"] = False
                    await self._send_meta(session, tab)
                result["status"] = "succeeded"
                result["message"] = "动作已执行；请根据页面变化判断业务结果，调用成功不等于业务成功"
        except BrowserStaleRef as exc:
            result.update(status="failed", error_type="stale_element_ref",
                          message=str(exc), needs_snapshot=True)
        except BrowserPolicyBlocked as exc:
            result.update(status="blocked", error_type="policy_blocked", message=str(exc))
        except asyncio.TimeoutError:
            result.update(status="failed", error_type="action_timeout",
                          message="动作超时，页面可能未完成变化；请重新获取页面结构确认状态")
        except BrowserNavigationError as exc:
            result.update(status="failed", error_type="navigation_failed", message=str(exc))
        except Exception as exc:  # noqa: BLE001 Playwright 异常统一转换为结构结果
            name = type(exc).__name__
            error_type = "action_timeout" if "Timeout" in name else "action_failed"
            # 导航类动作超时可能已产生跳转：结果按 unknown 处理，禁止盲目重放
            status = "unknown" if action == "navigate" else "failed"
            result.update(status=status, error_type=error_type,
                          message=f"{name}: {str(exc)[:300]}")
        if action in ("click", "fill", "press", "select", "scroll", "wait", "navigate"):
            await self._broadcast_activity(
                session, action=action, phase="end", point=activity_point,
                element_id=activity_element_id, label=activity_label,
                status=str(result.get("status") or ""),
                url=str(result.get("url_after") or "") if action == "navigate" else "",
            )
        result["duration_ms"] = int((time.monotonic() - started) * 1000)
        self._record_action(result)
        return result

    async def _do_navigate(self, session: BrowserSession, tab: TabState, url: str) -> None:
        url = (url or "").strip()
        if not url:
            raise BrowserNavigationError("navigate 缺少目标 URL")
        # 导航策略必须与会话模式一致：preview 会话的目标是 Preview Proxy 内部地址，
        # 不能套用 Agent 公网静态策略（否则任何 *.preview.internal 导航都会被
        # 判为“禁止访问内网 / 回环域名”，L1-02 移动视口复核实录）。
        if session.mode == "preview":
            if not self._allowed_url(url):
                raise BrowserPolicyBlocked("Preview 会话只能访问 Preview Proxy 内部地址")
        elif session.mode == "local":
            if not self._allowed_local(url, session.allowed_origins):
                raise BrowserPolicyBlocked("local 会话只能访问已授权的项目服务地址")
        else:
            self._check_agent_static(url)
        await tab.page.goto(url, wait_until="domcontentloaded",
                            timeout=int(self.navigation_timeout * 1000))
        tab.invalidate()

    async def _do_click(self, tab: TabState, element_id: str) -> None:
        locator = tab.page.locator(f'[data-gap-ref="{element_id}"]')
        if await locator.count() != 1:
            raise BrowserStaleRef("元素已不存在，请重新获取页面结构")
        await locator.click(timeout=int(self.action_timeout * 1000))

    async def _do_fill(self, tab: TabState, element_id: str, value: str) -> dict:
        locator = tab.page.locator(f'[data-gap-ref="{element_id}"]')
        if await locator.count() != 1:
            raise BrowserStaleRef("元素已不存在，请重新获取页面结构")
        await locator.fill(value, timeout=int(self.action_timeout * 1000))
        try:
            filled = await locator.evaluate(
                "(el) => !!(el.value || '').length"
            )
        except Exception:  # noqa: BLE001 验证失败不冒充成功
            filled = None
        if filled is False and value:
            raise BrowserNavigationError("输入框填写后仍为空，填写可能未生效")
        return {"filled": filled}

    async def _do_press(self, tab: TabState, element_id: str, key: str) -> None:
        if not key or not _SAFE_KEYS.match(key):
            raise BrowserPolicyBlocked(f"不允许的按键：{key[:32]}")
        if element_id:
            locator = tab.page.locator(f'[data-gap-ref="{element_id}"]')
            if await locator.count() != 1:
                raise BrowserStaleRef("元素已不存在，请重新获取页面结构")
            await locator.press(key, timeout=int(self.action_timeout * 1000))
        else:
            await tab.page.keyboard.press(key)

    async def _do_select(self, tab: TabState, element_id: str, option: str, value: str) -> dict:
        locator = tab.page.locator(f'[data-gap-ref="{element_id}"]')
        if await locator.count() != 1:
            raise BrowserStaleRef("元素已不存在，请重新获取页面结构")
        if option:
            selected = await locator.select_option(label=option,
                                                   timeout=int(self.action_timeout * 1000))
        elif value:
            selected = await locator.select_option(value=value,
                                                   timeout=int(self.action_timeout * 1000))
        else:
            raise BrowserNavigationError("select 需要 option 或 value")
        return {"selected": [str(item) for item in (selected or [])]}

    async def _do_scroll(self, tab: TabState, payload: dict) -> None:
        direction = str(payload.get("direction") or "down").lower()
        amount = int(payload.get("amount") or 600)
        if direction in ("top", "bottom"):
            script = "(args) => window.scrollTo(0, args)" if direction == "top" \
                else "(args) => window.scrollTo(0, document.body.scrollHeight)"
            await tab.page.evaluate(script, 0)
            return
        delta = abs(amount) if direction == "down" else -abs(amount)
        await tab.page.mouse.wheel(0, delta)

    async def _do_wait(self, tab: TabState, payload: dict) -> None:
        timeout_ms = int(payload.get("timeout_ms") or 0) or int(self.action_timeout * 1000)
        value = str(payload.get("value") or "").strip()
        element_id = str(payload.get("element_id") or "")
        snapshot_id = str(payload.get("snapshot_id") or "")
        if element_id:
            if not snapshot_id or snapshot_id != tab.snapshot_id:
                raise BrowserStaleRef("元素引用已失效，请重新获取页面结构")
            locator = tab.page.locator(f'[data-gap-ref="{element_id}"]')
            await locator.wait_for(state="visible", timeout=timeout_ms)
            return
        if value:
            await tab.page.get_by_text(value, exact=False).first.wait_for(
                state="visible", timeout=timeout_ms,
            )
            return
        seconds = int(payload.get("amount") or 0)
        if seconds > 0:
            await asyncio.sleep(min(30, seconds))
        else:
            await tab.page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)

    # ── Tab API ───────────────────────────────────────────────────────────
    def list_tabs(self, session: BrowserSession) -> dict:
        return {
            "active_tab_id": session.active_tab_id,
            "tabs": [
                item.to_dict(active=(item.tab_id == session.active_tab_id))
                for item in session.tabs.values()
            ],
        }

    async def tab_action(self, session: BrowserSession, payload: dict) -> dict:
        action = str(payload.get("action") or "").lower()
        try:
            self._apply_agent_control(session, payload)
        except BrowserPolicyBlocked:
            if action != "switch":
                raise
        async with session.action_lock:
            if action == "new":
                if len(session.tabs) >= self.max_tabs:
                    raise BrowserCapacityError(
                        f"单会话最多 {self.max_tabs} 个 Tab，请关闭其他 Tab"
                    )
                url = str(payload.get("url") or "").strip()
                if url:
                    if session.mode == "preview":
                        if not self._allowed_url(url):
                            raise BrowserPolicyBlocked("Preview 会话只能访问 Preview Proxy 内部地址")
                    elif session.mode == "local":
                        if not self._allowed_local(url, session.allowed_origins):
                            raise BrowserPolicyBlocked("local 会话只能访问已授权的项目服务地址")
                    else:
                        self._check_agent_static(url)
                page = await session.context.new_page()
                page.set_default_timeout(int(self.action_timeout * 1000))
                tab = await self._attach_page(session, page, activate=False)
                if url:
                    await page.goto(url, wait_until="domcontentloaded",
                                    timeout=int(self.navigation_timeout * 1000))
                    tab.url = page.url
                await self._switch_to(session, tab.tab_id)
            elif action == "switch":
                await self._switch_to(session, str(payload.get("tab_id") or ""))
            elif action == "close":
                tab_id = str(payload.get("tab_id") or session.active_tab_id)
                tab = session.tabs.get(tab_id)
                if tab is None:
                    raise BrowserNavigationError("Tab 不存在或已关闭")
                await tab.page.close()
                # page.on("close") 会异步移除并处理活动 Tab
                await asyncio.sleep(0.05)
            else:
                raise BrowserNavigationError("Tab 操作只能是 new / switch / close")
        data = self.list_tabs(session)
        data["status"] = "succeeded"
        return data

    # ── 截图 / 下载 / 上传 ────────────────────────────────────────────────
    async def screenshot(self, session: BrowserSession, *, tab_id: str = "",
                         full_page: bool = False) -> bytes:
        async with session.action_lock:
            tab = self._tab(session, tab_id)
            return await tab.page.screenshot(full_page=bool(full_page), type="png")

    def _schedule_download(self, session: BrowserSession, download: Any) -> None:
        if session.closed:
            return
        asyncio.create_task(self._capture_download(session, download))

    async def _capture_download(self, session: BrowserSession, download: Any) -> None:
        async with session.download_lock:
            session.download_seq += 1
            download_id = f"d{session.download_seq}"
            filename = _safe_filename(download.suggested_filename or "download.bin")
            path = os.path.join(session.download_dir, f"{download_id}-{filename}")
            record = {
                "download_id": download_id, "filename": filename, "size": 0,
                "sha256": "", "mime": mimetypes.guess_type(filename)[0] or
                "application/octet-stream", "created_at": _utc_iso(), "error": "",
                # Computer 模式下下载直接落在 Workspace，返回相对路径供 Backend
                # 登记交付物，避免再经 Backend 搬运一遍字节（任务书 §7.2）。
                "workspace_path": (
                    os.path.relpath(path, "/workspace")
                    if os.path.abspath(path).startswith("/workspace/") else ""
                ),
            }
            try:
                await download.save_as(path)
                failure = await download.failure()
                if failure:
                    record["error"] = str(failure)[:300]
                else:
                    size = os.path.getsize(path)
                    if size > self.max_download_bytes:
                        os.remove(path)
                        record["error"] = (
                            f"下载文件超过上限（{self.max_download_bytes // (1024 * 1024)}MB）"
                        )
                    else:
                        record["size"] = size
                        record["sha256"] = await asyncio.to_thread(
                            self._sha256_file, path
                        )
                        self.metrics["downloads"] += 1
                        self.metrics["download_bytes"] += size
            except Exception as exc:  # noqa: BLE001 下载失败如实记录，不冒充成功
                record["error"] = str(exc)[:300]
            session.downloads.append(record)

    @staticmethod
    def _sha256_file(path: str) -> str:
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def list_downloads(self, session: BrowserSession) -> dict:
        return {"session_id": session.id, "downloads": list(session.downloads)}

    def read_download(self, session: BrowserSession, download_id: str) -> tuple[bytes, dict]:
        record = next(
            (item for item in session.downloads if item.get("download_id") == download_id),
            None,
        )
        if record is None:
            raise BrowserNavigationError("下载记录不存在")
        if record.get("error"):
            raise BrowserNavigationError(f"下载未成功：{record['error']}")
        name = record.get("filename") or "download.bin"
        path = os.path.join(session.download_dir, f"{download_id}-{_safe_filename(name)}")
        if not os.path.isfile(path):
            raise BrowserNavigationError("下载文件已被清理")
        with open(path, "rb") as handle:
            data = handle.read(self.max_download_bytes + 1)
        if len(data) > self.max_download_bytes:
            raise BrowserNavigationError("下载文件超过大小限制")
        return data, {"filename": name, "mime": record.get("mime") or
                      "application/octet-stream"}

    async def upload(self, session: BrowserSession, payload: dict) -> dict:
        """上传授权文件到页面 file input（Backend 已完成 HITL 与工作区 ACL）。"""
        started = time.monotonic()
        result: dict[str, Any] = {
            "action_id": str(payload.get("action_id") or ""),
            "tab_id": str(payload.get("tab_id") or ""),
            "action": "upload",
            "status": "failed", "error_type": "", "message": "",
            "duration_ms": 0, "url_before": "", "url_after": "", "title_after": "",
            "navigated": False, "snapshot_valid": False, "needs_snapshot": False,
            "element_state": {},
        }
        try:
            self._apply_agent_control(session, payload)
        except BrowserPolicyBlocked as exc:
            result.update(status="blocked", error_type="control_lease_invalid",
                          message=str(exc))
            return result
        temp_path = ""
        cleanup_upload = True
        try:
            workspace_path = str(payload.get("workspace_path") or "").strip()
            if workspace_path:
                # Computer 模式：文件就在同一 Workspace，直接选择本地路径，
                # 不再经 Backend Base64 搬运（任务书 §7.2 / E04）。
                relative = workspace_path[len("/workspace/"):] if workspace_path.startswith(
                    "/workspace/"
                ) else workspace_path
                if not relative or relative.startswith("/") or ".." in relative.split("/"):
                    raise BrowserNavigationError("上传路径必须是 Workspace 内的相对路径")
                temp_path = os.path.join("/workspace", relative)
                if not os.path.isfile(temp_path):
                    raise BrowserNavigationError(f"上传文件不存在：{relative}")
                size = os.path.getsize(temp_path)
                if size <= 0:
                    raise BrowserNavigationError("上传文件为空")
                if size > self.max_upload_bytes:
                    raise BrowserNavigationError(
                        f"上传文件超过上限（{self.max_upload_bytes // (1024 * 1024)}MB）"
                    )
                filename = _safe_filename(os.path.basename(temp_path))
                cleanup_upload = False
            else:
                encoded = str(payload.get("content_base64") or "")
                try:
                    data = base64.b64decode(encoded)
                except Exception:  # noqa: BLE001
                    raise BrowserNavigationError("上传内容不是合法 Base64") from None
                if not data:
                    raise BrowserNavigationError("上传文件为空")
                if len(data) > self.max_upload_bytes:
                    raise BrowserNavigationError(
                        f"上传文件超过上限（{self.max_upload_bytes // (1024 * 1024)}MB）"
                    )
                filename = _safe_filename(str(payload.get("filename") or "upload.bin"))
                temp_path = os.path.join(
                    session.upload_dir, f"{uuid.uuid4().hex[:8]}-{filename}"
                )
                with open(temp_path, "wb") as handle:
                    handle.write(data)
            async with session.action_lock:
                tab = self._tab(session, result["tab_id"])
                result["tab_id"] = tab.tab_id
                result["url_before"] = tab.page.url
                snapshot_id = str(payload.get("snapshot_id") or "")
                element_id = str(payload.get("element_id") or "")
                if not snapshot_id or snapshot_id != tab.snapshot_id:
                    raise BrowserStaleRef("元素引用已失效，请重新获取页面结构")
                if element_id not in tab.elements:
                    raise BrowserStaleRef("元素引用不存在，请重新获取页面结构")
                locator = tab.page.locator(f'[data-gap-ref="{element_id}"]')
                if await locator.count() != 1:
                    raise BrowserStaleRef("元素已不存在，请重新获取页面结构")
                point = await self._element_center(session, tab, element_id)
                label = str((tab.elements.get(element_id) or {}).get("name") or "")
                await self._broadcast_activity(
                    session, action="upload", phase="start", point=point,
                    element_id=element_id, label=label,
                )
                await locator.set_input_files(temp_path,
                                              timeout=int(self.action_timeout * 1000))
                await self._broadcast_activity(
                    session, action="upload", phase="end", point=point,
                    element_id=element_id, label=label, status="succeeded",
                )
                result.update(status="succeeded", element_state={
                    "uploaded": filename,
                    "size": os.path.getsize(temp_path) if os.path.isfile(temp_path) else 0,
                }, message="文件已提交到页面文件输入框")
                result["url_after"] = tab.page.url
                result["needs_snapshot"] = True
                session.last_active = time.monotonic()
        except BrowserStaleRef as exc:
            result.update(status="failed", error_type="stale_element_ref",
                          message=str(exc), needs_snapshot=True)
        except BrowserPolicyBlocked as exc:
            result.update(status="blocked", error_type="policy_blocked", message=str(exc))
        except Exception as exc:  # noqa: BLE001
            result.update(status="failed", error_type="upload_failed",
                          message=f"{type(exc).__name__}: {str(exc)[:300]}")
        finally:
            # Workspace 内原文件属于用户资产，不在这里删除；Base64 临时副本
            # 不能立即删除：set_input_files 返回时页面的 change 事件刚触发，
            # 异步 fetch 仍在读取 multipart body；立刻删除会让 Chromium 报
            # net::ERR_FILE_NOT_FOUND（L2-03 实录）。延迟清理，会话关闭时
            # upload_dir 整体回收。
            if cleanup_upload and temp_path:
                asyncio.create_task(self._remove_file_later(temp_path, 30.0))
        result["duration_ms"] = int((time.monotonic() - started) * 1000)
        if result.get("status") == "succeeded":
            self.metrics["uploads"] += 1
        self._record_action(result)
        return result

    async def _remove_file_later(self, path: str, delay: float) -> None:
        """延迟删除上传临时文件，避开页面异步读取 body 的窗口。"""
        try:
            await asyncio.sleep(max(5.0, delay))
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    # ── 帧与事件 ──────────────────────────────────────────────────────────
    def _schedule_frame(self, session: BrowserSession, tab: TabState, event: dict) -> None:
        """收到 CDP 帧：立即 ACK 并只保留最新一帧。

        CDP screencast 在 ACK 后才会继续出帧；此前实现把 ACK 放在限速+广播之后，
        滚动时帧会排队并“越播越旧”。这里先 ACK、后合并，彻底去掉积压。
        """
        frame_id = event.get("sessionId")
        if frame_id is not None:
            asyncio.create_task(self._ack_frame(tab, frame_id))
        if session.closed or tab.tab_id != session.active_tab_id:
            return
        session.pending_frame = event
        session.frame_event.set()
        if session.frame_task is None or session.frame_task.done():
            session.frame_task = asyncio.create_task(self._frame_pump(session))

    async def _ack_frame(self, tab: TabState, frame_id: Any) -> None:
        try:
            await tab.cdp.send("Page.screencastFrameAck", {"sessionId": frame_id})
        except Exception:  # noqa: BLE001 页面关闭后 ACK 失败可忽略
            pass

    async def _frame_pump(self, session: BrowserSession) -> None:
        """单帧泵：按发送节拍取“最新一帧”，慢客户端丢帧而不是积压。"""
        while not session.closed:
            await session.frame_event.wait()
            session.frame_event.clear()
            event = session.pending_frame
            session.pending_frame = None
            if not event:
                continue
            wait = self.frame_interval - (time.monotonic() - session.last_frame_sent_at)
            if wait > 0:
                try:
                    await asyncio.sleep(wait)
                except asyncio.CancelledError:
                    return
                # 等待期间产生的新帧直接替换旧帧（可见延迟优先于帧完整性）
                if session.pending_frame is not None:
                    event = session.pending_frame
                    session.pending_frame = None
                    session.frame_event.clear()
            if session.closed:
                return
            if (
                not session.screencast
                or session.screencast_tab_id != session.active_tab_id
            ):
                continue
            try:
                frame = base64.b64decode(event.get("data") or "")
            except (ValueError, TypeError):
                frame = b""
            if not frame:
                continue
            session.latest_frame = frame
            session.last_frame_at = time.monotonic()
            session.last_frame_sent_at = session.last_frame_at
            self.metrics["frames_sent"] += 1
            if session.pending_frame is not None:
                self.metrics["frames_dropped"] += 1
            # 帧龄可观测性（E12）：在二进制帧前发送采集时间，客户端可在
            # drawImage 时算出“采集→绘制”延迟；旧前端会忽略该文本消息。
            captured_ms = 0
            try:
                captured_ms = int(
                    float((event.get("metadata") or {}).get("timestamp") or 0) * 1000
                )
            except (TypeError, ValueError):
                captured_ms = 0
            if captured_ms > 0:
                await self._broadcast_text(session, json.dumps({
                    "type": "frame",
                    "captured_at_ms": captured_ms,
                    "sent_at_ms": int(time.time() * 1000),
                }, ensure_ascii=False))
            await self._broadcast_bytes(session, frame)

    def _stream_profile(self, level: int) -> tuple[int, float]:
        """按自适应等级返回 (JPEG 质量, 分辨率倍率)。

        level 0 保持配置默认值；逐级降低码率优先于降低帧率，避免弱网下
        “越看越落后”。质量下限 25，分辨率下限 0.6x，仍可辨认页面。
        """
        level = max(0, min(4, int(level)))
        if level == 0:
            return self.frame_quality, float(self.device_scale_factor)
        quality_factor = (0.85, 0.7, 0.55, 0.4)[level - 1]
        scale_factor = (0.8, 0.6, 0.4, 0.27)[level - 1]
        quality = max(25, int(round(self.frame_quality * quality_factor)))
        scale = max(0.3, float(self.device_scale_factor) * scale_factor)
        return quality, scale

    async def apply_stream_stats(self, session: BrowserSession,
                                 websocket: Any, message: dict) -> None:
        """观看端上报真实绘制帧率/帧龄，据此调整分辨率与 JPEG 质量。

        多观看端时取最差指标（慢客户端不能拖垮其他端，也不能被其他端掩盖）。
        指标持续良好 10s 才升一级，避免在阈值附近抖动。
        """
        if session.closed:
            return
        try:
            fps = float(message.get("fps") or 0)
            age_ms = float(message.get("age_ms") or 0)
        except (TypeError, ValueError):
            return
        if fps <= 0 or age_ms < 0:
            return
        now = time.monotonic()
        key = id(websocket) if websocket is not None else "anonymous"
        session.stream_stats[key] = (now, fps, age_ms)
        session.stream_stats = {
            item_key: value for item_key, value in session.stream_stats.items()
            if now - value[0] <= 8.0
        }
        recent = list(session.stream_stats.values())
        if not recent:
            return
        worst_fps = min(item[1] for item in recent)
        worst_age = max(item[2] for item in recent)
        current = int(session.stream_level)
        # 静态页面天然帧率低（只有变化才出帧），不能仅凭 fps 降级；
        # 只有帧龄显示积压，或“低帧率且帧龄已偏高”时才降低码率/分辨率。
        congested = worst_age > 450 or (worst_fps < 12 and worst_age > 120)
        if congested:
            session.stream_good_since = 0.0
            if current < 4 and now - session.last_stream_level_change >= 2.0:
                await self._set_stream_level(
                    session, current + 1,
                    reason=f"fps={worst_fps:.1f} age_ms={worst_age:.0f}",
                )
        elif worst_fps > 24 and worst_age < 150:
            if not session.stream_good_since:
                session.stream_good_since = now
            elif (
                current > 0
                and now - session.stream_good_since >= 10.0
                and now - session.last_stream_level_change >= 5.0
            ):
                await self._set_stream_level(
                    session, current - 1,
                    reason=f"recovered fps={worst_fps:.1f} age_ms={worst_age:.0f}",
                )
        else:
            session.stream_good_since = 0.0

    async def _set_stream_level(self, session: BrowserSession, level: int,
                                *, reason: str = "") -> None:
        level = max(0, min(4, int(level)))
        if session.closed or level == session.stream_level:
            return
        session.stream_level = level
        session.stream_stats.clear()
        session.stream_good_since = 0.0
        session.last_stream_level_change = time.monotonic()
        # 旧尺寸/旧质量帧立即失效，避免降级后仍显示上一档的积压帧
        session.latest_frame = b""
        session.pending_frame = None
        if session.screencast:
            await self._stop_screencast(session)
            await self._start_screencast(session)
        logger.info("浏览器画面自适应 session=%s level=%s %s",
                    session.id, level, reason)

    async def _start_screencast(self, session: BrowserSession) -> None:
        if session.closed or session.screencast:
            return
        tab = session.tabs.get(session.active_tab_id)
        if tab is None:
            return
        quality, scale = self._stream_profile(session.stream_level)
        await tab.cdp.send("Page.startScreencast", {
            "format": "jpeg",
            "quality": quality,
            "maxWidth": max(320, int(session.viewport["width"] * scale)),
            "maxHeight": max(240, int(session.viewport["height"] * scale)),
            "everyNthFrame": 1,
        })
        session.screencast = True
        session.screencast_tab_id = tab.tab_id

    async def _stop_screencast(self, session: BrowserSession) -> None:
        session.screencast = False
        tab = session.tabs.get(session.screencast_tab_id or session.active_tab_id)
        session.screencast_tab_id = ""
        if tab is None:
            return
        try:
            await tab.cdp.send("Page.stopScreencast")
        except Exception:  # noqa: BLE001 页面关闭后停止投屏失败可忽略
            pass

    def _on_navigated(self, session: BrowserSession, tab: TabState, frame: Any) -> None:
        if session.closed or frame != tab.page.main_frame:
            return
        tab.url = frame.url
        tab.invalidate()
        session.url = frame.url
        # 主框架导航后清空该 Tab 的旧控制台记录（与 DevTools 行为一致）：
        # 否则修复脚本并重启/刷新后，browser_console 仍返回上一页的旧报错，
        # 误导 Agent 反复修改已经修好的代码。
        if frame.url and not frame.url.startswith("about:"):
            session.console_log = [
                item for item in session.console_log
                if item.get("tab_id") != tab.tab_id
            ]
            session.network_log = [
                item for item in session.network_log
                if item.get("tab_id") != tab.tab_id
            ]
            # 导航后旧页面的预置弹窗响应不再适用，避免误作用到新页面
            session.dialog_responses = []
        asyncio.create_task(self._broadcast_text(
            session, json.dumps({"type": "navigated", "url": frame.url,
                                 "tab_id": tab.tab_id}),
        ))
        asyncio.create_task(self._send_meta(session, tab))

    def _schedule_meta(self, session: BrowserSession, tab: TabState) -> None:
        if session.closed:
            return
        asyncio.create_task(self._send_meta(session, tab))

    def _schedule_error(self, session: BrowserSession, message: str) -> None:
        if session.closed:
            return
        if "崩溃" in message:
            self.metrics["crashes"] += 1
        asyncio.create_task(self._broadcast_text(
            session, json.dumps({"type": "error", "message": message}, ensure_ascii=False),
        ))

    async def _send_meta(self, session: BrowserSession, tab: Optional[TabState] = None) -> None:
        tab = tab or session.tabs.get(session.active_tab_id)
        if tab is None:
            return
        title = ""
        url = tab.url
        try:
            title = await tab.page.title()
            url = tab.page.url
        except Exception:  # noqa: BLE001 页面已关闭
            pass
        if tab.tab_id == session.active_tab_id:
            tab.title = title
            tab.url = url
        await self._broadcast_text(session, json.dumps(
            {"type": "meta", "url": url, "title": title,
             "active_tab_id": session.active_tab_id}, ensure_ascii=False,
        ))

    async def _broadcast_bytes(self, session: BrowserSession, payload: bytes) -> None:
        clients = list(session.clients)
        if not clients:
            return
        # 并发发送 + 单客户端超时：慢客户端直接断开（丢帧），不拖慢其他人的实时画面
        results = await asyncio.gather(
            *(asyncio.wait_for(ws.send_bytes(payload), timeout=1.5) for ws in clients),
            return_exceptions=True,
        )
        for websocket, result in zip(clients, results):
            if isinstance(result, Exception):
                session.clients.discard(websocket)
                try:
                    await websocket.close(code=1013)
                except Exception:  # noqa: BLE001 客户端可能已断开
                    pass

    async def _broadcast_text(self, session: BrowserSession, payload: str) -> None:
        for websocket in list(session.clients):
            try:
                await websocket.send_text(payload)
            except Exception:  # noqa: BLE001 客户端断开后移除
                session.clients.discard(websocket)

    # ── Chromium 生命周期 ─────────────────────────────────────────────────
    async def _ensure_browser(self) -> None:
        if not self.token:
            raise BrowserDisabledError("内置浏览器未启用（BROWSER_SERVICE_TOKEN 为空）")
        from playwright.async_api import async_playwright

        if self._playwright is None:
            self._playwright = await async_playwright().start()
        if self.cdp_url:
            # Computer 模式：Chromium 由 AIO 在容器内启动，本服务只通过 CDP 连接；
            # 页面、Tab、下载与用户 VNC 看到的是同一个浏览器进程。
            if self._browser is not None and self._browser.is_connected():
                return
            self._browser = None
            last_error: Optional[Exception] = None
            for _ in range(30):
                try:
                    self._browser = await self._playwright.chromium.connect_over_cdp(
                        self.cdp_url, timeout=10_000,
                    )
                    break
                except Exception as exc:  # noqa: BLE001 Chromium 可能仍在启动
                    last_error = exc
                    await asyncio.sleep(1.0)
            if self._browser is None:
                raise BrowserDisabledError(
                    f"无法连接 Computer 内 Chromium（CDP {self.cdp_url}）：{last_error}"
                )
            logger.info("已连接 Computer 内 Chromium（CDP %s）", self.cdp_url)
            return

        # 旧独立 browser-service 已物理下线：不得在 Backend/宿主机另起 Chromium。
        raise BrowserDisabledError(
            "Computer 浏览器未配置 CDP（COMPUTER_BROWSER_CDP_URL）；"
            "拒绝回退到 Backend 本机启动浏览器"
        )

    async def _reset_browser(self) -> None:
        for session_id in list(self._sessions):
            await self.close_session(session_id)
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception:  # noqa: BLE001 关闭失败不阻断重建
                pass
            self._browser = None
        self._empty_since = None

    def _allowed_url(self, url: str) -> bool:
        """Preview 模式：只允许 Preview Proxy 内部域名。"""
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            return False
        host = (parts.hostname or "").lower()
        return host == self.preview_domain or host.endswith("." + self.preview_domain)

    # 同容器控制面端口：浏览器绝不能访问（AIO / CDP / 自动化 / MCP / Agent）
    _LOCAL_BLOCKED_PORTS = frozenset({8080, 8100, 8091, 8092, 8200, 8888, 9222, 9300, 9310, 19999})

    def _allowed_local(self, url: str, origins: list[str]) -> bool:
        """local 模式：只允许 Backend 授权的同容器项目服务 Origin。"""
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            return False
        host = (parts.hostname or "").lower()
        if host not in ("127.0.0.1", "localhost", "::1"):
            return False
        try:
            port = parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError:
            return False
        if port in self._LOCAL_BLOCKED_PORTS:
            return False
        origin = f"{parts.scheme}://{host}:{port}"
        allowed = {item.rstrip("/") for item in (origins or [])}
        return origin in allowed or origin.replace("localhost", "127.0.0.1") in allowed

    def _check_agent_static(self, url: str) -> None:
        """Agent 模式：静态 URL 检查（DNS/IP 由 Egress Proxy 在出口二次校验）。"""
        if self.test_allow_private:
            return
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            raise BrowserPolicyBlocked(f"只允许 HTTP(S) 地址（收到 {parts.scheme}）")
        if parts.username or parts.password:
            raise BrowserPolicyBlocked("URL 中不允许携带用户名或密码")
        host = (parts.hostname or "").strip().lower().rstrip(".")
        if not host:
            raise BrowserPolicyBlocked("URL 缺少主机名")
        try:
            port = parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError:
            raise BrowserPolicyBlocked("URL 端口非法") from None
        try:
            self._agent_policy.static_check(host, port)
        except EgressPolicyError as exc:
            raise BrowserPolicyBlocked(str(exc)) from exc

    def _should_reap(self, session: BrowserSession, now: float) -> bool:
        """会话回收判定。

        Agent 会话不能按“无观看客户端”短空闲回收：模型写长报告期间可能数分钟
        不调用浏览器工具，前端也不一定一直连着画面；此时回收会让后续步骤全部
        失败。Agent 会话只受会话 TTL 约束，Preview 会话仍按空闲时间回收。
        """
        ttl = int(getattr(session, "ttl_seconds", 0) or self.session_ttl)
        if now - session.created_at > ttl:
            return True
        if session.mode in ("agent", "local") or session.persistent:
            return False
        return not session.clients and now - session.last_active > self.idle_timeout

    async def _reap_loop(self) -> None:
        while True:
            await asyncio.sleep(15)
            now = time.monotonic()
            expired: list[str] = []
            async with self._lock:
                for session_id, session in self._sessions.items():
                    if self._should_reap(session, now):
                        expired.append(session_id)
            for session_id in expired:
                await self.close_session(session_id)
            if self._sessions:
                self._empty_since = None
                continue
            if self._empty_since is None:
                self._empty_since = now
            elif self._browser is not None and now - self._empty_since > self.empty_browser_timeout:
                logger.info("长时间无浏览器会话，释放服务端 Chromium")
                await self._reset_browser()
