"""采集工具测试的共享夹具:隔离数据根目录 + 本地 HTTP 服务器(全程不联网)。"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from tools.knowledge_curation import config
from tools.knowledge_curation.fetchers import http_direct

_PAGE_HTML = (
    "<!doctype html><html><head><meta charset='utf-8'>"
    "<title>测试页面 Healthy Diet</title>"
    "<script>var secret = 1;</script>"
    "<style>.x {{color: red}}</style></head>"
    "<body><h1>你好</h1><p>这是一份健康饮食的权威知识正文内容,用于检索与预览测试。</p>"
    "<p>UA_MARKER:{ua}</p></body></html>"
)


class _LocalHandler(BaseHTTPRequestHandler):
    robots_mode = "allow"  # allow / deny_private / forbidden

    def log_message(self, *args):  # 安静测试输出
        pass

    def do_GET(self):
        path = urlsplit(self.path).path

        if path == "/robots.txt":
            if self.robots_mode == "forbidden":
                self.send_response(403)
                self.end_headers()
                return
            if self.robots_mode == "deny_private":
                body = "User-agent: *\nDisallow: /private\n"
            else:
                body = "User-agent: *\nAllow: /\n"
            data = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/page.html":
            body = _PAGE_HTML.format(ua=self.headers.get("User-Agent", "")).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/private/x.html":
            body = b"<html><body>secret</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/forbidden":
            self.send_response(403)
            self.end_headers()
            return

        if path == "/waf":
            self.send_response(412)
            self.end_headers()
            return

        if path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/page.html")
            self.end_headers()
            return

        if path == "/big":
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.end_headers()
            try:
                for _ in range(100000):
                    self.wfile.write(b"x" * 65536)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return

        if path == "/slow":
            import time
            time.sleep(2)
            self.send_response(200)
            self.end_headers()
            return

        self.send_response(404)
        self.end_headers()


@pytest.fixture
def isolated_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """把采集数据根目录指到临时目录,并关闭限速。"""
    root = tmp_path / "knowledge_sources"
    monkeypatch.setattr(config, "STORE_ROOT", root)
    monkeypatch.setattr(config, "fetch_min_interval", lambda: 0.0)
    return root


@pytest.fixture
def make_server():
    """工厂:start_server(robots_mode) → (base_url, httpd);用完自动关闭。"""
    servers: list[ThreadingHTTPServer] = []

    def _start(robots_mode: str = "allow") -> tuple[str, ThreadingHTTPServer]:
        handler = type("ConfiguredHandler", (_LocalHandler,), {"robots_mode": robots_mode})
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        servers.append(httpd)
        return f"http://127.0.0.1:{httpd.server_address[1]}", httpd

    yield _start
    for httpd in servers:
        httpd.shutdown()
        httpd.server_close()


@pytest.fixture(autouse=True)
def _reset_fetcher_caches():
    """每个用例前后清空 robots / 限速缓存,避免用例间相互污染。"""
    http_direct.reset_caches()
    yield
    http_direct.reset_caches()
