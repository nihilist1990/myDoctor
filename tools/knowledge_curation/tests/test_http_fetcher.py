"""HttpDirectFetcher:本地 http.server 全离线覆盖 robots/限速/blocked/超限/超时。"""

from __future__ import annotations

import time

import pytest

from tools.knowledge_curation import config
from tools.knowledge_curation.fetchers.http_direct import (
    HttpDirectFetcher,
    filename_from_headers,
    validate_url,
)
from tools.knowledge_curation.models import (
    BLOCKED,
    FETCHED,
    FETCH_ERROR,
    ROBOTS_DISALLOWED,
    TOO_LARGE,
    FetchRequest,
)


def _fetch(base_url: str, path: str):
    return HttpDirectFetcher().fetch(FetchRequest(f"{base_url}{path}"))


class TestFilename:
    def test_url_basename_kept(self):
        assert filename_from_headers(
            None, "https://x.gov/a/b.pdf", "application/pdf"
        ) == "b.pdf"

    def test_root_url_gets_html_suffix(self):
        name = filename_from_headers(None, "https://example.com/", "text/html; charset=utf-8")
        assert name.startswith("artifact")
        assert name.endswith((".html", ".htm"))

    def test_basename_without_suffix_gets_ext(self):
        name = filename_from_headers(None, "https://x.gov/download", "application/pdf")
        assert name == "download.pdf"

    def test_content_disposition_overrides_url(self):
        cd = 'attachment; filename="guide_2023.pdf"'
        assert filename_from_headers(cd, "https://x.gov/x", None) == "guide_2023.pdf"


class TestHappyPath:
    def test_fetch_html(self, make_server):
        base_url, _ = make_server("allow")
        result = _fetch(base_url, "/page.html")
        assert result.status == FETCHED
        assert result.final_url.endswith("/page.html")
        assert result.size_bytes and result.size_bytes > 0
        assert result.content and "健康饮食".encode("utf-8").decode("utf-8") in result.content.decode()
        assert result.content_type.startswith("text/html")
        # UA 已实际发送
        assert "MyDoctorKnowledgeBot" in result.content.decode()

    def test_redirect_followed(self, make_server):
        base_url, _ = make_server("allow")
        result = _fetch(base_url, "/redirect")
        assert result.status == FETCHED
        assert result.final_url.endswith("/page.html")


class TestBlockedAndRobots:
    def test_403_is_blocked_with_manual_hint(self, make_server):
        base_url, _ = make_server("allow")  # robots 允许,但页面 403
        result = _fetch(base_url, "/forbidden")
        assert result.status == BLOCKED
        assert result.http_status == 403
        assert "import" in result.error_message

    def test_412_is_blocked(self, make_server):
        base_url, _ = make_server("allow")
        result = _fetch(base_url, "/waf")
        assert result.status == BLOCKED
        assert result.http_status == 412

    def test_robots_disallow_path(self, make_server):
        base_url, _ = make_server("deny_private")
        result = _fetch(base_url, "/private/x.html")
        assert result.status == ROBOTS_DISALLOWED
        assert result.content is None

    def test_robots_403_means_disallow_all(self, make_server):
        base_url, _ = make_server("forbidden")
        result = _fetch(base_url, "/page.html")
        assert result.status == ROBOTS_DISALLOWED

    def test_robots_unreachable_allows_with_note(self, monkeypatch):
        # 1 端口:连接被拒绝 → robots 不可达,放行留痕;正文抓取同样失败但留了 note
        result = _fetch("http://127.0.0.1:1", "/page.html")
        assert result.status == FETCH_ERROR
        assert result.error_code == "network"
        assert result.robots_note and result.robots_note.startswith("robots_unreachable")


class TestLimits:
    def test_too_large_aborts_streaming(self, make_server, monkeypatch):
        monkeypatch.setattr(config, "fetch_max_bytes", lambda: 64 * 1024)
        base_url, _ = make_server("allow")
        result = _fetch(base_url, "/big")
        assert result.status == TOO_LARGE
        assert result.content is None
        assert result.size_bytes and result.size_bytes > 64 * 1024

    def test_timeout(self, make_server, monkeypatch):
        monkeypatch.setattr(config, "fetch_timeout", lambda: 0.3)
        base_url, _ = make_server("allow")
        result = _fetch(base_url, "/slow")
        assert result.status == FETCH_ERROR
        assert result.error_code == "timeout"

    @pytest.mark.parametrize("url,code", [
        ("ftp://example.com/a.pdf", "unsupported_scheme"),
        ("file:///etc/passwd", "unsupported_scheme"),
        ("not a url", "invalid_url"),
    ])
    def test_bad_url_never_requests(self, url, code):
        assert validate_url(url) == code
        result = HttpDirectFetcher().fetch(FetchRequest(url))
        assert result.status == FETCH_ERROR
        assert result.error_code == code


class TestThrottle:
    def test_same_origin_interval(self, make_server, monkeypatch):
        monkeypatch.setattr(config, "fetch_min_interval", lambda: 0.3)
        base_url, _ = make_server("allow")
        start = time.monotonic()
        _fetch(base_url, "/page.html")
        _fetch(base_url, "/page.html")
        elapsed = time.monotonic() - start
        assert elapsed >= 0.3

    def test_interval_isolated_between_origins(self, make_server, monkeypatch):
        monkeypatch.setattr(config, "fetch_min_interval", lambda: 0.5)
        a, _ = make_server("allow")
        b, _ = make_server("allow")
        start = time.monotonic()
        _fetch(a, "/page.html")
        _fetch(b, "/page.html")  # 不同 origin,不等待
        elapsed = time.monotonic() - start
        assert elapsed < 0.4
