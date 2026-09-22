"""规则提取(零第三方依赖):文件类型判断 + HTML 标题/正文预览。

PDF / Word 等二进制本期**不提取文本**(不引 pdfplumber),审批时由人工打开
raw 原件审阅;HTML 用标准库 :class:`html.parser.HTMLParser` 粗提取,目的是
在队列里一眼看出"这是什么",不是做正文清洗。
"""

from __future__ import annotations

import logging
from email.message import Message
from html.parser import HTMLParser
from pathlib import Path

logger = logging.getLogger(__name__)

# 预览文本长度上限(队列展示用,不是切分窗口)
PREVIEW_MAX_LEN = 1000
TITLE_MAX_LEN = 200

KIND_HTML = "html"
KIND_PDF = "pdf"
KIND_TEXT = "text"
KIND_OTHER = "other"


def _content_type_main(content_type: str | None) -> str:
    """从 ``Content-Type`` 头取主类型(如 text/html;charset=gbk → text/html)。

    Java 开发者注意:``email.message.Message`` 是标准库解析 MIME 头的工具,
    Python 3.13 已删除 ``cgi`` 模块,Content-Disposition 也得用它解析。
    """
    if not content_type:
        return ""
    msg = Message()
    msg["Content-Type"] = content_type
    return (msg.get_content_type() or "").lower()


def detect_kind(content_type: str | None, filename: str = "") -> str:
    """按 Content-Type 为主、文件后缀兜底判断种类:html/pdf/text/other。"""
    main = _content_type_main(content_type)
    if main in {"text/html", "application/xhtml+xml"}:
        return KIND_HTML
    if main == "application/pdf":
        return KIND_PDF
    if main == "text/plain":
        return KIND_TEXT

    suffix = Path(filename).suffix.lower()
    if suffix in {".html", ".htm", ".xhtml"}:
        return KIND_HTML
    if suffix == ".pdf":
        return KIND_PDF
    if suffix in {".txt", ".md", ".csv"}:
        return KIND_TEXT
    return KIND_OTHER


def _decode(data: bytes, content_type: str | None) -> str:
    """按 Content-Type 声明的 charset 解码;未声明按 utf-8(errors=replace)。"""
    charset = ""
    if content_type:
        msg = Message()
        msg["Content-Type"] = content_type
        charset = (msg.get_param("charset") or "").strip()
    for encoding in ([charset] if charset else []) + ["utf-8"]:
        try:
            return data.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", errors="replace")


class _PreviewHTMLParser(HTMLParser):
    """收集 <title> 与可见文本;丢弃 script/style/noscript/注释,折叠空白。"""

    _SKIP_TAGS = {"script", "style", "noscript", "head"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self._text_parts: list[str] = []
        self._skip_depth = 0
        self._in_title = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
        if tag == "title":
            self._in_title += 1

    def handle_endtag(self, tag):
        if tag in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        if tag == "title" and self._in_title > 0:
            self._in_title -= 1

    def handle_data(self, data):
        if self._in_title:
            self.title_parts.append(data)
        elif self._skip_depth == 0:
            self._text_parts.append(data)

    def title(self) -> str:
        return " ".join("".join(self.title_parts).split())[:TITLE_MAX_LEN]

    def text(self) -> str:
        return " ".join("".join(self._text_parts).split())


def extract_html_preview(
    data: bytes, content_type: str | None, max_len: int = PREVIEW_MAX_LEN
) -> dict[str, str]:
    """抽 HTML 的 title + 正文前 max_len 字(空白折叠)。解析失败也不抛。"""
    html = _decode(data, content_type)
    parser = _PreviewHTMLParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception as exc:  # noqa: BLE001 — 脏 HTML 很常见,预览退化即可
        logger.debug("HTML 预览提取失败,返回空预览: %s", exc)
    preview = parser.text()
    return {
        "kind": KIND_HTML,
        "title": parser.title(),
        "text_preview": (preview[:max_len] + "…") if len(preview) > max_len else preview,
    }


def summarize_content(
    data: bytes, content_type: str | None, filename: str = "",
    max_len: int = PREVIEW_MAX_LEN,
) -> dict[str, str]:
    """统一入口:按文件种类产出 ``{kind, title, text_preview}``。"""
    kind = detect_kind(content_type, filename)
    if kind == KIND_HTML:
        return extract_html_preview(data, content_type, max_len)
    if kind == KIND_TEXT:
        text = " ".join(_decode(data, content_type).split())
        return {
            "kind": KIND_TEXT,
            "title": "",
            "text_preview": (text[:max_len] + "…") if len(text) > max_len else text,
        }
    # pdf / other:本期不提取文本,审批时人工打开 raw 原件
    return {"kind": kind, "title": "", "text_preview": ""}
