"""extract.py:类型判断与 HTML 规则提取(含 GBK 编码、脚本剔除)。"""

from __future__ import annotations

from tools.knowledge_curation import extract


class TestDetectKind:
    def test_content_type(self):
        assert extract.detect_kind("text/html; charset=utf-8") == "html"
        assert extract.detect_kind("application/pdf") == "pdf"
        assert extract.detect_kind("text/plain") == "text"
        assert extract.detect_kind("application/octet-stream") == "other"

    def test_suffix_fallback(self):
        assert extract.detect_kind(None, "a.PDF") == "pdf"
        assert extract.detect_kind(None, "page.htm") == "html"
        assert extract.detect_kind(None, "notes.md") == "text"
        assert extract.detect_kind(None, "x.docx") == "other"


class TestHTMLExtract:
    def test_title_script_style_dropped(self):
        html = (
            "<html><head><title>  健康&nbsp;饮食  </title>"
            "<script>alert(1)</script><style>p{}</style></head>"
            "<body><p>正文内容</p></body></html>"
        ).encode("utf-8")
        result = extract.extract_html_preview(html, "text/html; charset=utf-8")
        assert result["kind"] == "html"
        assert result["title"] == "健康 饮食"
        assert "正文内容" in result["text_preview"]
        assert "alert" not in result["text_preview"]
        assert "p{}" not in result["text_preview"]

    def test_gbk_charset(self):
        html = "<html><head><title>中文标题</title></head><body>糖尿病食养</body></html>"
        data = html.encode("gbk")
        result = extract.extract_html_preview(data, "text/html; charset=gbk")
        assert result["title"] == "中文标题"
        assert "糖尿病食养" in result["text_preview"]

    def test_preview_truncated(self):
        long_body = "<body>" + ("知识" * 1000) + "</body>"
        result = extract.extract_html_preview(
            long_body.encode("utf-8"), "text/html", max_len=100,
        )
        assert result["text_preview"].endswith("…")
        assert len(result["text_preview"]) <= 101

    def test_broken_html_does_not_raise(self):
        result = extract.extract_html_preview(b"<html><title>x", "text/html")
        assert result["kind"] == "html"
        assert result["title"] == "x"


class TestSummarize:
    def test_pdf_has_empty_preview(self):
        result = extract.summarize_content(b"%PDF-1.4", "application/pdf", "a.pdf")
        assert result == {"kind": "pdf", "title": "", "text_preview": ""}

    def test_text(self):
        result = extract.summarize_content(b"hello world", "text/plain", "a.txt")
        assert result["kind"] == "text"
        assert "hello world" in result["text_preview"]
