"""第 6 段(向量化)的内容归一化:raw 原件 → 可切分的文本单元。

输入是采集队列里的 item(见 ``store.load_items()`` 的结构),输出是一组
带标签的文本单元(PDF 一页一个单元,HTML/文本整件一个),再由
:func:`chunk_units` 按审批时选定的 ``chunk_type`` 交给
``retrieval/chunking.py``(切分策略的唯一事实来源)处理。

支持的原件种类
--------------
- ``pdf``:pdfplumber 逐页提取(延迟 import 的可选依赖)。中文政府 PDF
  多为可选文本,按页提取;**扫描件(提取为空)直接抛
  :class:`ExtractionEmptyError` 放弃**,不做 OCR、不靠猜(规划文档 §4 约定)。
- ``html``:标准库 HTMLParser 抽可见全文(复用 extract 里的解析器)。
- ``text``(txt/md/csv):按声明编码解码,整件一个单元。

Java 开发者注意:``@dataclass`` 近似 Lombok ``@Data``;这里 Unit 是普通
(可变)数据载体,不是 frozen record,因为调用方偶尔会补 label。
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass

from tools.knowledge_curation import store
from tools.knowledge_curation.extract import (
    KIND_HTML,
    KIND_PDF,
    KIND_TEXT,
    _PreviewHTMLParser,
    _decode,
)

# 句末/停顿标点:PDF 视觉行若以此结尾,认为是真换行(段落结束)
_LINE_END_PUNCT = "。!?；;：:、,.)】》”’"
# 行首像列表/标题标记的,换行保留
_LINE_START_MARKER = re.compile(r"^\s*((\d+[.、)）]\s*)|([一二三四五六七八九十]+[、.]\s*)|[•·▪-]\s*)")
# 页码/页眉页脚常见形态:纯数字、短横线包数字
_PAGE_NO = re.compile(r"^\s*[-—–]?\s*\d{1,4}\s*[-—–]?\s*$")


class ExtractionEmptyError(RuntimeError):
    """原件提不出任何可索引文本(典型:扫描版 PDF)。按规划不自动 OCR,显式失败。"""


@dataclass
class Unit:
    """一个待切分的文本单元(标签仅用于日志/排错,不进向量库)。"""

    text: str
    label: str = ""


# ============================================================
# PDF(pdfplumber,可选依赖)
# ============================================================

def _join_cjk_lines(page_text: str) -> str:
    """把 PDF 页内的"视觉换行"还原成段落。

    PDF 里每一行都是版面行,不代表语义换行。规则(保守):
    - 空行 = 段落边界;
    - 上一行以句末标点结尾,或下一行像列表项 → 保留换行;
    - 否则首尾相接(中文不加空格;两侧都是拉丁字母/数字时补一个空格);
    - 纯数字的"行"视为页码丢弃。
    """
    paragraphs: list[list[str]] = [[]]
    for raw_line in page_text.splitlines():
        line = raw_line.strip()
        if not line:
            if paragraphs[-1]:
                paragraphs.append([])
            continue
        if _PAGE_NO.match(line):
            continue
        current = paragraphs[-1]
        if not current:
            current.append(line)
            continue
        prev = current[-1]
        keep_break = (
            prev[-1] in _LINE_END_PUNCT
            or bool(_LINE_START_MARKER.match(line))
        )
        if keep_break:
            paragraphs.append([line])
        else:
            # 两侧都是 ASCII 字母/数字才补空格(英文排版),中文直接粘连
            sep = " " if (prev[-1].isascii() and line[0].isascii()) else ""
            current[-1] = prev + sep + line
    return "\n".join("".join(p).strip() for p in paragraphs if p).strip()


def _pdf_units(data: bytes) -> list[Unit]:
    try:
        import pdfplumber  # 延迟 import:只有真有 PDF 条目时才需要这个依赖
    except ImportError as exc:
        raise ExtractionEmptyError(
            "解析 PDF 需要 pdfplumber(pip install pdfplumber);"
            "安装前无法索引 PDF 条目(不会跳过文本校验静默入库)。"
        ) from exc

    units: list[Unit] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for idx, page in enumerate(pdf.pages, start=1):
            text = (page.extract_text() or "").strip()
            if not text:
                continue
            units.append(Unit(text=_join_cjk_lines(text), label=f"page {idx}"))
    if not units:
        raise ExtractionEmptyError(
            "PDF 未提取到任何文本——很可能是扫描件/图片版。"
            "按管线约定不自动 OCR:请人工摘录后走 import 手工通道,或更换文字版 PDF。"
        )
    return units


# ============================================================
# HTML / 纯文本
# ============================================================

def _html_units(data: bytes, content_type: str | None) -> list[Unit]:
    parser = _PreviewHTMLParser()
    parser.feed(_decode(data, content_type))
    parser.close()
    text = parser.text().strip()
    if not text:
        raise ExtractionEmptyError("HTML 未解析出可见文本(可能是 JS 渲染页/反爬空壳)。")
    return [Unit(text=text, label="html")]


def _text_units(data: bytes, content_type: str | None, filename: str) -> list[Unit]:
    # CSV 等也走这里;是否原子不切由 chunk_type=structured_food_row 决定
    text = _decode(data, content_type).strip()
    if not text:
        raise ExtractionEmptyError(f"文本原件为空:{filename}")
    return [Unit(text=text, label=filename)]


# ============================================================
# 对外入口
# ============================================================

def read_units(item: dict) -> list[Unit]:
    """读 item 的 raw 原件并归一化成文本单元(不切分)。

    提不出文本时抛 :class:`ExtractionEmptyError`;调用方让条目留在
    not_indexed,等人工处理,绝不静默"索引成功"。
    """
    kind = item.get("extract", {}).get("kind", "other")
    content_type = item.get("source_snapshot", {}).get("content_type")
    filename = item.get("source_snapshot", {}).get("filename", "")
    data = store.read_raw(item)

    if kind == KIND_PDF:
        return _pdf_units(data)
    if kind == KIND_HTML:
        return _html_units(data, content_type)
    if kind == KIND_TEXT:
        return _text_units(data, content_type, filename)
    raise ExtractionEmptyError(
        f"暂不支持索引 {kind!r} 类型原件(文件:{filename});"
        "目前支持 PDF/HTML/txt/md/csv。"
    )


def chunk_units(units: list[Unit], chunk_type: str) -> list[str]:
    """按审批选定的 chunk_type 把文本单元切成 chunk(策略全部来自 chunking.py)。

    - ``structured_food_row``:原子不切(一个单元 = 一个 chunk);
    - ``markdown_section``:先保 ``##`` 小节、超长递归兜底;
    - ``guideline_section``:PDF 纯文本,直接自由文本递归切分;
    - 其余类型:KeyError 式显式报错(chunk_type 是审批闭集,不该出现未知值)。
    """
    # 延迟 import:本工具保持"采集部分纯标准库",只有向量化时才碰主应用依赖
    from retrieval.chunking import SPECS, split_atomic, split_markdown, split_prose

    try:
        spec = SPECS[chunk_type]
    except KeyError as exc:
        raise ValueError(f"chunking.py 未注册的 chunk_type:{chunk_type}") from exc

    chunks: list[str] = []
    for unit in units:
        text = unit.text.strip()
        if not text:
            continue
        if spec.atomic:
            chunks.extend(split_atomic(text))
        elif chunk_type == "markdown_section":
            chunks.extend(split_markdown(text, spec))
        else:
            # guideline_section 及未来同类"纯文本递归"类型
            chunks.extend(split_prose(text, spec))
    return chunks
