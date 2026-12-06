"""Browser URL / 网络 / 动作风险策略（任务书 §9 / §8）。

设计原则：
- 两种模式严格隔离：``preview`` 只允许 Preview Proxy 内部域名；``agent`` 只允许公网；
- 初始导航、重定向、子资源、iframe、WebSocket 都必须在同一策略下检查
  （Backend 负责初始 URL 与 ToolPolicy；Browser Service 逐请求拦截；
  Egress Proxy 在实际网络出口按 DNS 解析结果再校验一次，防 DNS Rebinding）；
- 未显式授权的内网地址一律拒绝；企业内网只能由管理员精确 Allowlist 开放；
- 禁止 ``file://`` / ``chrome://`` / ``devtools://`` / FTP 等非 HTTP(S) Scheme。
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from urllib.parse import urlsplit

from app.core.config import settings


class BrowserPolicyError(Exception):
    """浏览器 URL / 网络 / 动作策略拒绝。"""

    code = "browser_policy_denied"

    def __init__(self, message: str, *, code: str = ""):
        super().__init__(message)
        if code:
            self.code = code


# 云元数据 / 平台内部服务名（禁止 DNS 解析到这些目标）
_METADATA_HOSTS = frozenset({
    "metadata.google.internal", "metadata.goog", "169.254.169.254",
    "metadata.azure.com", "instance-data",
})

# 只能由预览/内部网络访问的域名后缀（Agent 模式一律拒绝）
_INTERNAL_SUFFIXES = (
    ".localhost", ".local", ".internal", ".intranet", ".lan", ".home",
    ".home.arpa", ".corp", ".localdomain", ".docker", ".svc",
    ".cluster.local", ".consul", ".preview.internal",
)

# 平台内部 Docker 服务名（单标签域名同样按内网处理）
_DOCKER_SERVICE_NAMES = frozenset({
    "backend", "frontend", "mysql", "redis", "qdrant", "checkpoint_pg",
    "preview-proxy", "preview_proxy", "browser-service", "browser_service",
    "knowledge-worker", "knowledge_worker", "sandbox-runner", "sandbox_runner",
    "project_verifier", "langfuse", "grafana", "prometheus", "minio",
    "host.docker.internal", "gateway.docker.internal",
})

_DANGEROUS_TEXT = re.compile(
    r"付款|支付|转账|汇款|购买|下单|结账|充值|提现|删除|移除|注销|清空|"
    r"发送|提交|发布|上传|授权|同意|确认支付|确认购买|"
    r"\b(?:pay|payment|purchase|checkout|transfer|delete|remove|destroy|"
    r"send|submit|publish|post|upload|authorize|confirm)\b",
    re.I,
)

# 用户消息中的浏览器任务信号：服务端据此在“未显式传入开关”时启用 Browser Tools。
# 这是用户意图识别，不是模型自行授权；显式 browser_enabled=false 仍然优先。
_BROWSER_TASK = re.compile(
    r"打开(?:一个|这个|该)?(?:网站|网页|页面|链接|网址)|访问(?:网站|网页|网址)"
    r"|浏览器|登录(?:网站|网页|系统|页面)|注册账号|填写(?:表单|页面|信息)"
    r"|点击(?:按钮|链接)|网页截图|抓取(?:网页|页面)|网页下载"
    r"|(?:下载|上传)(?:文件|附件|表格).{0,10}(?:网站|网页|页面|系统)"
    r"|\b(?:browser|website|web ?page|webpage|open (?:the )?(?:url|site|website)|"
    r"visit (?:the )?(?:site|website|url)|fill (?:the )?form|click (?:the )?(?:button|link)|"
    r"sign ?in|log ?in to)\b",
    re.I,
)

# 直链 / 域名：用户经常直接贴 URL，而不说“网页/网站”。
_URL_PATTERN = re.compile(
    r"https?://[^\s<>\"']+"
    r"|www\.[^\s<>\"']+"
    r"|(?<![\w@.-])(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"(?:com|cn|net|org|io|co|ai|app|dev|me|tv|info|biz|xyz|top|site|online|"
    r"shop|store|edu|gov|mil|cc|so)"
    r"(?::\d{1,5})?(?:/[^\s<>\"']*)?",
    re.I,
)

# 浏览器交互动作（与 URL 同时出现时命中；不把“总结链接”误判为浏览器任务）
_BROWSER_ACTION = re.compile(
    r"打开|访问|进入|浏览|看看|看下|看一下|查看|检查|逛|登录|登陆|注册|填写|填表|"
    r"点击|选择|搜索|查找|下载|上传|购买|下单|预订|订票|买票|预约|抢购|比价|"
    r"提交|申请|操作|截图|抓取|"
    r"\b(?:open|visit|browse|goto|go to|log ?in|sign ?in|fill|click|download|upload|"
    r"buy|order|book|search|check|submit)\b",
    re.I,
)

# 无需 URL 也能确定的网页任务（下单 / 订票 / 抢购 / 比价等只可能发生在网页）
_WEB_ONLY_ACTION = re.compile(
    r"打开浏览器|操作网页|使用网页|网页截图|抓取网页|网页下载|"
    r"下单|订票|买票|抢票|抢购|比价|填写表单|提交表单|登录账号|注册账号|"
    r"订.{0,10}票|买.{0,10}票|"
    r"预约(?:挂号|门票|酒店|机票)",
    re.I,
)


# 用户明确要求“使用内置浏览器完成本轮任务”（比普通浏览器意图更强）：
# 命中后服务端会隐藏 web_search / fetch_webpage 等替代工具，避免模型用搜索工具冒充浏览器操作。
_BROWSER_REQUIRED = re.compile(
    r"(?:使用|用|通过|在|打开)\s*(?:平台)?(?:内置)?浏览器"
    r"|内置浏览器|浏览器(?:中|里)|用浏览器"
    r"|\b(?:use|open|in)\s+(?:the\s+)?browser\b",
    re.I,
)


def browser_required(text: str) -> bool:
    """用户是否明确要求用内置浏览器完成本轮任务。"""
    return bool(_BROWSER_REQUIRED.search(text or ""))


# 用户要求“用浏览器验收项目页面”的信号：只有这类任务才需要 preview 会话
# 与操作前后快照对比；普通“用浏览器查资料/打开外部网站”不应被该门禁拦截。
_PREVIEW_VERIFICATION = re.compile(
    r"预览|localhost|127\.0\.0\.1|\bpreview\b|"
    r"项目.{0,12}(?:验收|验证|预览|页面|网站|服务|界面)|"
    r"(?:验收|验证|预览).{0,12}项目|"
    r"(?:验收|验证).{0,12}(?:页面|界面|功能|效果)|"
    r"(?:页面|界面|功能|效果).{0,12}(?:验收|验证)|"
    r"\b(?:verify|validate|check)\b.{0,20}\b(?:project|preview|page|site|ui|service)\b",
    re.I,
)


def preview_verification_required(text: str) -> bool:
    """用户是否要求用内置浏览器验收项目预览页面（而非普通外部网站浏览）。"""
    return bool(_PREVIEW_VERIFICATION.search(text or ""))


def looks_like_browser_task(text: str) -> bool:
    """用户文本是否明确要求浏览器交互（用于决定是否装配 Browser Tools）。

    覆盖三类表达：网页/网站名词、直链或裸域名 + 交互动作、只能发生在网页的操作。
    """
    raw = text or ""
    if _BROWSER_TASK.search(raw) or _WEB_ONLY_ACTION.search(raw):
        return True
    return bool(_URL_PATTERN.search(raw) and _BROWSER_ACTION.search(raw))


def _env_list(raw: str) -> list[str]:
    return [item.strip().lower() for item in (raw or "").split(",") if item.strip()]


def _split_allow_entry(raw: str) -> tuple[str, int]:
    """解析 ``host[:port]`` 形式的内网授权条目。"""
    text = raw.strip().lower()
    if not text:
        return "", 0
    if text.startswith("["):  # [IPv6]:port
        host, _, rest = text[1:].partition("]")
        port = int(rest.lstrip(":")) if rest.lstrip(":") else 0
        return host, port
    if text.count(":") == 1:
        host, _, port_text = text.partition(":")
        try:
            return host, int(port_text)
        except ValueError:
            return host, 0
    return text, 0


def _normalize_host(host: str) -> str:
    return (host or "").strip().lower().rstrip(".")


_PREVIEW_TOKEN_RE = re.compile(r"^[a-z0-9_-]{16,64}$")


def preview_token(raw_url: str) -> str:
    """从平台预览地址提取 Grant Token（子域优先，``/p/{token}/`` 兜底）。

    只做地址形状判断；Grant 有效期 / Sandbox / Service / 项目 ACL 必须由
    ``session_service._preview_target`` 在服务端再次校验。用于工具层在通用
    URL 策略拦截前识别“这是本平台项目预览，应交给 preview 会话处理”。
    """
    try:
        parts = urlsplit(raw_url)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https"):
        return ""
    host = _normalize_host(parts.hostname or "")
    internal = _normalize_host(settings.PREVIEW_INTERNAL_BASE_DOMAIN or "preview.internal")
    public = _normalize_host(settings.PREVIEW_BASE_DOMAIN or "localhost")
    if host.endswith("." + internal):
        token = host[: -len("." + internal)]
    elif parts.path.startswith("/p/"):
        token = parts.path[3:].split("/", 1)[0]
    elif host.endswith("." + public):
        token = host[: -len("." + public)]
    else:
        return ""
    return token if _PREVIEW_TOKEN_RE.fullmatch(token or "") else ""


def _ip_blocked(ip: ipaddress._BaseAddress) -> str:
    """返回阻断原因；公网地址返回空字符串。"""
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


def is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def suspicious_host_reason(host: str, *, mode: str) -> str:
    """不依赖 DNS 的静态主机名风险判断（Browser Service 逐请求拦截用）。"""
    host = _normalize_host(host)
    if not host:
        return "URL 缺少主机名"
    if host in _METADATA_HOSTS:
        return "禁止访问云元数据地址"
    if mode == "agent":
        if host == "localhost" or host.endswith(_INTERNAL_SUFFIXES):
            return "禁止访问内网 / 回环域名"
        if host in _DOCKER_SERVICE_NAMES:
            return "禁止访问平台内部服务"
        if is_ip_literal(host):
            reason = _ip_blocked(ipaddress.ip_address(host))
            if reason:
                return f"禁止访问{reason}"
        elif "." not in host:
            # 单标签主机名通常是 Docker / 内网主机
            return "禁止访问单标签内网主机名"
        return ""
    # preview：由 check_preview_url 做域名白名单，这里只做基础检查
    if is_ip_literal(host):
        return "Preview 会话不允许直接使用 IP 地址"
    return ""


def check_preview_url(url: str, *, domain: str = "", port: int = 0) -> None:
    """Preview 模式：只允许 Preview Proxy 内部域名 / 端口。"""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise BrowserPolicyError(f"Preview 只允许 HTTP(S) 地址（收到 {parts.scheme}）")
    host = _normalize_host(parts.hostname or "")
    preview_domain = _normalize_host(domain or settings.PREVIEW_INTERNAL_BASE_DOMAIN)
    preview_port = int(port or settings.PREVIEW_PROXY_PORT)
    if not host or not (host == preview_domain or host.endswith("." + preview_domain)):
        raise BrowserPolicyError("Preview 只允许打开平台 Preview Proxy 的内部地址")
    try:
        parsed_port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise BrowserPolicyError("Preview 地址端口非法") from None
    if parsed_port != preview_port:
        raise BrowserPolicyError(
            f"Preview 只允许访问 Preview Proxy 端口 {preview_port}（收到 {parsed_port}）"
        )


class BrowserUrlPolicy:
    """Agent 模式公网访问策略（初始导航 + 工具侧复核）。"""

    def __init__(
        self,
        *,
        allowed_domains: list[str] | None = None,
        blocked_domains: list[str] | None = None,
        allowed_ports: set[int] | None = None,
        internal_allowlist: list[str] | None = None,
    ) -> None:
        self.allowed_domains = [d for d in (allowed_domains or []) if d]
        self.blocked_domains = [d for d in (blocked_domains or []) if d]
        raw_ports = allowed_ports if allowed_ports is not None else {
            int(item) for item in (settings.BROWSER_AGENT_ALLOWED_PORTS or "").split(",")
            if item.strip().isdigit()
        }
        self.allowed_ports = raw_ports or {80, 443}
        self._internal_entries = [
            _split_allow_entry(item) for item in (internal_allowlist or [])
        ]

    @classmethod
    def from_settings(cls) -> "BrowserUrlPolicy":
        return cls(
            allowed_domains=_env_list(settings.BROWSER_AGENT_ALLOWED_DOMAINS),
            blocked_domains=_env_list(settings.BROWSER_AGENT_BLOCKED_DOMAINS),
            internal_allowlist=[
                item.strip()
                for item in (settings.BROWSER_INTERNAL_ALLOWLIST or "").split(",")
                if item.strip()
            ],
        )

    # ── 基础解析 ──────────────────────────────────────────────────────────

    def _internal_allowed(self, host: str, port: int) -> bool:
        for entry_host, entry_port in self._internal_entries:
            if not entry_host:
                continue
            if host != entry_host and not host.endswith("." + entry_host):
                continue
            if entry_port and entry_port != port:
                continue
            return True
        return False

    def _check_ports(self, host: str, port: int) -> None:
        if self._internal_allowed(host, port):
            return
        if port not in self.allowed_ports:
            raise BrowserPolicyError(
                f"端口 {port} 不在允许的公网访问端口列表内"
                f"（BROWSER_AGENT_ALLOWED_PORTS）"
            )

    def check_domains(self, host: str) -> None:
        host = _normalize_host(host)
        for blocked in self.blocked_domains:
            if host == blocked or host.endswith("." + blocked):
                raise BrowserPolicyError(f"目标域名 {host} 在封禁列表内")
        if self.allowed_domains:
            if not any(host == item or host.endswith("." + item)
                       for item in self.allowed_domains):
                raise BrowserPolicyError(
                    f"目标域名 {host} 不在管理员允许的浏览器访问域名列表内"
                )

    @staticmethod
    def parse(url: str) -> tuple[str, str, int]:
        """解析并返回 (scheme, host, port)；拒绝非法 URL。"""
        raw = (url or "").strip()
        if not raw:
            raise BrowserPolicyError("URL 不能为空")
        if len(raw) > 4096:
            raise BrowserPolicyError("URL 过长")
        parts = urlsplit(raw)
        if parts.scheme not in ("http", "https"):
            raise BrowserPolicyError(
                f"只允许 HTTP(S) 地址（收到 {parts.scheme or '空 scheme'}）；"
                "禁止 file:// / chrome:// / devtools:// / FTP 等 Scheme"
            )
        if parts.username or parts.password:
            raise BrowserPolicyError("URL 中不允许携带用户名或密码")
        host = _normalize_host(parts.hostname or "")
        if not host:
            raise BrowserPolicyError("URL 缺少主机名")
        try:
            port = parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError:
            raise BrowserPolicyError("URL 端口非法") from None
        return parts.scheme, host, port

    # ── 对外检查 ──────────────────────────────────────────────────────────

    def check_static(self, url: str) -> None:
        """不解析 DNS 的静态检查（Browser Service 逐请求拦截使用）。"""
        _scheme, host, port = self.parse(url)
        if self._internal_allowed(host, port):
            # 管理员精确授权的内网目标（host[:port]）跳过内网/公网判定
            return
        reason = suspicious_host_reason(host, mode="agent")
        if reason:
            raise BrowserPolicyError(reason)
        self.check_domains(host)
        self._check_ports(host, port)

    async def check_navigation(self, url: str) -> None:
        """初始导航完整检查：静态规则 + DNS 解析结果（Backend 侧第一层防护）。"""
        self.check_static(url)
        _scheme, host, port = self.parse(url)
        if self._internal_allowed(host, port):
            return  # 管理员显式授权的内网目标不再做公网 IP 校验
        if is_ip_literal(host):
            return  # 已在 check_static 中校验
        try:
            infos = await asyncio.to_thread(
                socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM,
            )
        except OSError as exc:
            raise BrowserPolicyError(f"DNS 解析失败：{host}（{exc}）") from exc
        if not infos:
            raise BrowserPolicyError(f"DNS 解析失败：{host} 无结果")
        for info in infos:
            raw_ip = str(info[4][0]).split("%", 1)[0]
            try:
                ip = ipaddress.ip_address(raw_ip)
            except ValueError:
                continue
            reason = _ip_blocked(ip)
            if reason:
                raise BrowserPolicyError(f"目标 {host} 解析到{reason}（{ip}），已拒绝")

    def sanitize_url(self, url: str) -> str:
        """日志/事件中的 URL：去掉 userinfo，保留路径便于排查。"""
        try:
            parts = urlsplit(url)
        except ValueError:
            return ""
        host = parts.hostname or ""
        if not host:
            return ""
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://{host}{port}{parts.path}"


def is_dangerous_action_text(text: str) -> bool:
    """基于可见文本的风险语义判断（DOM 侧判断的第二道兜底）。"""
    return bool(_DANGEROUS_TEXT.search(text or ""))


def redact_action_value(value: str) -> str:
    """动作参数脱敏：只保留长度提示，不把填写内容写入事件/日志。"""
    if not value:
        return ""
    return f"<{len(value)} 字符，已脱敏>"
