"""normalize.py 的离线测试:HTML/文本/PDF(stub pdfplumber)→ 单元 → chunk。"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

from retrieval.chunking import SPECS
from tools.knowledge_curation import curation, normalize


def _ingest(tmp_path: Path, name: str, content: bytes, origin: str = "https://x.gov/p"):
    f = tmp_path / name
    f.write_bytes(content)
    result = curation.ingest_file(f, actor="tester", origin_url=origin)
    assert result["ok"], result
    return result["item"]


APPROVE_FIELDS = dict(
    summary="这是一份测试用的权威知识内容用于审批校验",
    domain="nutrition",
    authority_tier="B",
    license="government_public_cite",
    attribution="测试来源",
    language="zh",
    condition="",
    edition="2023",
    chunk_type="guideline_section",
    note="",
)


class TestReadUnits:
    def test_text_file_single_unit(self, isolated_root: Path, tmp_path: Path):
        body = "这是正文第一段。\n这是第二段。".encode("utf-8")
        item = _ingest(tmp_path, "a.txt", body)
        units = normalize.read_units(item)
        assert len(units) == 1
        assert "这是正文第一段" in units[0].text

    def test_html_strips_scripts(self, isolated_root: Path, tmp_path: Path):
        html = (
            "<html><head><title>T</title><script>var s=1;</script></head>"
            "<body><h1>标题</h1><p>糖尿病患者应控制总能量摄入。</p></body></html>"
        ).encode("utf-8")
        item = _ingest(tmp_path, "a.html", html)
        units = normalize.read_units(item)
        text = units[0].text
        assert "糖尿病" in text
        assert "var s" not in text

    def test_unsupported_kind_raises(self, isolated_root: Path, tmp_path: Path):
        item = _ingest(tmp_path, "a.bin", b"binary")
        with pytest.raises(normalize.ExtractionEmptyError, match="暂不支持索引"):
            normalize.read_units(item)

    def test_empty_text_raises(self, isolated_root: Path, tmp_path: Path):
        item = _ingest(tmp_path, "a.txt", b"   \n  ")
        with pytest.raises(normalize.ExtractionEmptyError):
            normalize.read_units(item)


@pytest.fixture
def stub_pdfplumber(monkeypatch, request):
    """把 pdfplumber 替换成内存 stub;参数是每页 extract_text() 的返回值列表。"""
    pages = request.param

    class _Page:
        def __init__(self, text):
            self._text = text

        def extract_text(self):
            return self._text

    class _Pdf:
        def __init__(self, _data):
            self.pages = [_Page(t) for t in pages]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    module = types.ModuleType("pdfplumber")
    module.open = _Pdf  # 签名 (file-like) -> context manager
    monkeypatch.setitem(sys.modules, "pdfplumber", module)


class TestPdf:
    """pdfplumber 用 stub 注入,测试不安装真实 pdfplumber、不读真实 PDF。"""

    @pytest.mark.parametrize("stub_pdfplumber", [["第一页文本", "第二页文本"]], indirect=True)
    def test_pages_become_units(
        self, isolated_root: Path, tmp_path: Path, stub_pdfplumber
    ):
        item = _ingest(tmp_path, "guide.pdf", b"%PDF fake")
        units = normalize.read_units(item)
        assert [u.label for u in units] == ["page 1", "page 2"]
        assert units[0].text == "第一页文本"

    @pytest.mark.parametrize(
        "stub_pdfplumber", [["这是第一行内容\n第二行紧接\n12\n第三行。"]], indirect=True
    )
    def test_join_cjk_lines_and_drop_page_no(
        self, isolated_root: Path, tmp_path: Path, stub_pdfplumber
    ):
        item = _ingest(tmp_path, "guide.pdf", b"%PDF fake")
        text = normalize.read_units(item)[0].text
        assert "这是第一行内容第二行紧接" in text
        assert "12" not in text
        assert text.endswith("第三行。")

    @pytest.mark.parametrize("stub_pdfplumber", [[None, ""]], indirect=True)
    def test_scanned_pdf_raises(
        self, isolated_root: Path, tmp_path: Path, stub_pdfplumber
    ):
        item = _ingest(tmp_path, "scan.pdf", b"%PDF fake")
        with pytest.raises(normalize.ExtractionEmptyError, match="扫描"):
            normalize.read_units(item)

    def test_missing_dependency_hint(
        self, isolated_root: Path, tmp_path: Path, monkeypatch
    ):
        # sys.modules[name]=None 时,`import pdfplumber` 会抛 ImportError
        monkeypatch.setitem(sys.modules, "pdfplumber", None)
        item = _ingest(tmp_path, "guide.pdf", b"%PDF fake")
        with pytest.raises(normalize.ExtractionEmptyError, match="pdfplumber"):
            normalize.read_units(item)


class TestChunkUnits:
    def test_guideline_registered_in_chunking(self):
        """guideline_section 必须在 chunking.py SPECS 注册(唯一事实来源)。"""
        spec = SPECS["guideline_section"]
        assert spec.chunk_size == 500 and spec.chunk_overlap == 100
        assert spec.atomic is False

    def test_guideline_long_text_splits(self):
        long_text = "糖尿病患者应控制总能量摄入。" * 100  # >500 字
        chunks = normalize.chunk_units(
            [normalize.Unit(long_text)], "guideline_section"
        )
        assert len(chunks) > 1
        assert all(c.strip() for c in chunks)

    def test_markdown_keeps_sections(self):
        body = "## 第一节 原则\n内容甲\n## 第二节 配餐\n内容乙"
        chunks = normalize.chunk_units([normalize.Unit(body)], "markdown_section")
        assert any("第一节" in c for c in chunks)
        assert any("第二节" in c for c in chunks)

    def test_atomic_food_row(self):
        row = "鸡蛋(蛋类)营养成分:能量143千卡,蛋白质13克。"
        chunks = normalize.chunk_units([normalize.Unit(row)], "structured_food_row")
        assert chunks == [row]

    def test_unknown_chunk_type(self):
        with pytest.raises(ValueError):
            normalize.chunk_units([normalize.Unit("x")], "no_such_type")

    def test_blank_units_skipped(self):
        chunks = normalize.chunk_units(
            [normalize.Unit("  "), normalize.Unit("有效内容")],
            "guideline_section",
        )
        assert chunks == ["有效内容"]
