"""标准库 urllib 直连抓取器(零第三方依赖)。

合规护栏
--------
1. 只允许 http/https;自定义 opener **不装 File/FTP/Data handler**,
   杜绝 http→file 跳转之类的意外。
2. 抓取前查 robots.txt(RFC 9309):403 → 全站禁爬;其他 4xx/网络失败 →
   放行但留 ``robots_note``(拿不到禁令不等于禁止,显式策略选择)。
3. 同域名请求间隔 ≥ ``KNOWLEDGE_FETCH_MIN_INTERVAL``(默认 2s),并尊重
   robots 的 Crawl-delay(取两者较大值)。
4. 流式读取,超过大小上限(默认 20 MiB)立即断流,返回 ``too_large``,不写盘。
5. 403/412 视为反爬/WAF,返回 ``blocked``(正常结果对象,不是异常),
   引导操作者改用人工下载 + ``import`` 通道;**不重试**——WAF 有意拒绝时
   重试只会加重封禁,失败动作在 CLI 里一键再来即可。
"""

from __future__ import annotations

import logging
import mimetypes
import socket
import threading
import time
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from urllib.parse import unquote, urlsplit
from urllib.robotparser import RobotFileParser

from tools.knowledge_curation import config
from tools.knowledge_curation.models import (
    BLOCKED,
    CHANNEL_HTTP,
    FETCHED,
    FETCH_ERROR,
    ROBOTS_DISALLOWED,
    TOO_LARGE,
    FetchRequest,
    FetchResult,
)

logger = logging.getLogger(__name__)

_READ_CHUNK = 64 * 1024

BLOCKED_HINT = (
    "目标站点拒绝非浏览器访问(HTTP {code}),通常是反爬/WAF。"
    "请在浏览器中手动打开该 URL 下载文件,再用 "
    "`python -m tools.knowledge_curation import <本地文件> --origin <原URL>` 入队。"
)

# origin(netloc) -> (RobotFileParser, note)
_robots_cache: dict[str, tuple[RobotFileParser, str | None]] = {}
# netloc -> 上次请求发出的 monotonic 时间(限速)
_last_request_at: dict[str, float] = {}
_cache_lock = threading.Lock()


def reset_caches() -> None:
    """测试用:清空 robots 缓存与限速计时。"""
    with _cache_lock:
        _robots_cache.clear()
        _last_request_at.clear()


# ============================================================
# URL / 文件名
# ============================================================

def validate_url(url: str) -> str | None:
    """返回错误码;合法返回 None。"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "invalid_url"
    if parts.scheme and parts.scheme not in ("http", "https"):
        return "unsupported_scheme"
    if not parts.scheme or not parts.netloc:
        return "invalid_url"
    return None


def filename_from_headers(
    content_disposition: str | None, url: str, content_type: str | None = None
) -> str:
    """文件名优先级:Content-Disposition > URL path basename(按 content-type 补后缀)。

    例如 https://example.com/ 这种根路径没有 basename,Content-Type 是 text/html
    时补成 ``artifact.html``,方便人工打开审阅。
    """
    if content_disposition:
        msg = Message()
        msg["Content-Disposition"] = content_disposition
        name = msg.get_filename()
        if name:
            return Path(unquote(name).replace("\\", "/")).name

    path_name = Path(unquote(urlsplit(url).path)).name
    main_type = content_type.split(";", 1)[0].strip() if content_type else ""
    suffix = mimetypes.guess_extension(main_type) if main_type else None
    if not path_name:
        return f"artifact{suffix}" if suffix else "artifact.bin"
    if Path(path_name).suffix == "" and suffix:
        return path_name + suffix
    return path_name


# ============================================================
# robots
# ============================================================

def _robots_policy(origin: str, ua: str, timeout: float) -> tuple[RobotFileParser, str | None]:
    """取(或拉取并缓存)某 origin 的 robots 策略。"""
    with _cache_lock:
        cached = _robots_cache.get(origin)
    if cached is not None:
        return cached

    robots_url = f"{origin}/robots.txt"
    rp = RobotFileParser()
    note: str | None = None
    request = urllib.request.Request(
        robots_url,
        headers={"User-Agent": ua, "Accept": "text/plain, */*;q=0.5"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            raw = resp.read(512 * 1024)  # robots 不需要读全,512KB 足够
        rp.parse(raw.decode("utf-8", errors="replace").splitlines())
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            # RFC 9309:403 = 禁止一切自动抓取
            rp.disallow_all = True
        else:
            # 其他 4xx(含 404):无限制
            rp.allow_all = True
    except (urllib.error.URLError, TimeoutError, socket.timeout) as exc:
        # 拿不到 robots:放行但留痕,保守与可用性的显式取舍
        rp.allow_all = True
        note = f"robots_unreachable:{type(exc).__name__}"
        logger.info("robots 不可达,放行并留痕: %s (%s)", robots_url, note)

    with _cache_lock:
        _robots_cache[origin] = (rp, note)
    return rp, note


def _throttle(netloc: str, ua: str, rp: RobotFileParser) -> None:
    """同域名两次请求之间至少间隔 min_interval(秒);robots Crawl-delay 取大值。"""
    interval = config.fetch_min_interval()
    crawl_delay = rp.crawl_delay(ua)
    if isinstance(crawl_delay, (int, float)) and crawl_delay > interval:
        interval = float(crawl_delay)
    with _cache_lock:
        last = _last_request_at.get(netloc)
        now = time.monotonic()
        wait = 0.0 if last is None else max(0.0, interval - (now - last))
        if wait > 0:
            time.sleep(wait)
        _last_request_at[netloc] = time.monotonic()


def _build_opener():
    """只装必要 handler 的 opener:排除 File/FTP/Data,保留 HTTP 重定向/错误/代理。"""
    opener = urllib.request.OpenerDirector()
    opener.add_handler(urllib.request.UnknownHandler())
    opener.add_handler(urllib.request.HTTPHandler())
    try:
        import ssl  # noqa: F401
        opener.add_handler(urllib.request.HTTPSHandler())
    except ImportError:  # pragma: no cover - 现代 Python 都带 ssl
        pass
    opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
    opener.add_handler(urllib.request.HTTPRedirectHandler())
    opener.add_handler(urllib.request.HTTPErrorProcessor())
    opener.add_handler(urllib.request.ProxyHandler())  # 仍尊重 HTTP(S)_PROXY 环境变量
    return opener


# ============================================================
# 主流程
# ============================================================

class HttpDirectFetcher:
    channel = CHANNEL_HTTP

    def __init__(self) -> None:
        self._opener = _build_opener()

    def fetch(self, request: FetchRequest) -> FetchResult:
        url = request.url
        error_code = validate_url(url)
        if error_code:
            return FetchResult(
                status=FETCH_ERROR,
                requested_url=url,
                error_code=error_code,
                error_message=f"URL 不合法或协议不支持(仅 http/https):{url}",
                channel=self.channel,
            )

        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        ua = config.fetch_user_agent()
        timeout = config.fetch_timeout()

        # ---- robots -------------------------------------------------
        rp, robots_note = _robots_policy(origin, ua, timeout)
        if not rp.can_fetch(ua, url):
            return FetchResult(
                status=ROBOTS_DISALLOWED,
                requested_url=url,
                final_url=url,
                error_message="robots.txt 禁止自动抓取该 URL,请走人工下载 + import 通道。",
                robots_note=robots_note,
                channel=self.channel,
            )

        # ---- 限速 ---------------------------------------------------
        _throttle(parts.netloc, ua, rp)

        # ---- 请求 ---------------------------------------------------
        http_request = urllib.request.Request(
            url,
            headers={
                "User-Agent": ua,
                "Accept": "text/html,application/xhtml+xml,application/pdf,text/plain,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
        )
        try:
            resp = self._opener.open(http_request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 412):
                return FetchResult(
                    status=BLOCKED,
                    requested_url=url,
                    final_url=exc.geturl(),
                    http_status=exc.code,
                    error_code=f"http_{exc.code}",
                    error_message=BLOCKED_HINT.format(code=exc.code),
                    robots_note=robots_note,
                    channel=self.channel,
                )
            return FetchResult(
                status=FETCH_ERROR,
                requested_url=url,
                http_status=exc.code,
                error_code=f"http_{exc.code}",
                error_message=f"HTTP {exc.code}: {exc.reason}",
                robots_note=robots_note,
                channel=self.channel,
            )
        except (urllib.error.URLError, TimeoutError, socket.timeout) as exc:
            reason = getattr(exc, "reason", exc)
            is_timeout = isinstance(reason, (TimeoutError, socket.timeout))
            return FetchResult(
                status=FETCH_ERROR,
                requested_url=url,
                error_code="timeout" if is_timeout else "network",
                error_message=f"网络错误:{reason}",
                robots_note=robots_note,
                channel=self.channel,
            )

        # ---- 流式下载 + 大小上限 ------------------------------------
        with resp:
            max_bytes = config.fetch_max_bytes()
            chunks: list[bytes] = []
            total = 0
            too_large = False
            while True:
                chunk = resp.read(_READ_CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    too_large = True
                    break
                chunks.append(chunk)

            if too_large:
                return FetchResult(
                    status=TOO_LARGE,
                    requested_url=url,
                    final_url=resp.geturl(),
                    http_status=getattr(resp, "status", None),
                    content_type=resp.headers.get("Content-Type"),
                    size_bytes=total,
                    error_code="max_bytes_exceeded",
                    error_message=(
                        f"文件超过大小上限 {max_bytes} 字节,已主动中断下载,不入队。"
                        "可调高环境变量 KNOWLEDGE_FETCH_MAX_BYTES。"
                    ),
                    robots_note=robots_note,
                    channel=self.channel,
                )

            content = b"".join(chunks)
            return FetchResult(
                status=FETCHED,
                requested_url=url,
                final_url=resp.geturl(),
                http_status=getattr(resp, "status", None),
                content_type=resp.headers.get("Content-Type"),
                content=content,
                size_bytes=total,
                etag=resp.headers.get("ETag"),
                last_modified=resp.headers.get("Last-Modified"),
                robots_note=robots_note,
                channel=self.channel,
            )
