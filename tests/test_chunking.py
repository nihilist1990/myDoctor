"""切分策略集中化测试(agents/retrieval/chunking.py)。

覆盖三类元数据特征的策略:
- medical_record:自由文本递归切分(500/100,中文标点)
- markdown_section:保 ## 小节完整,超长递归兜底并携带标题
- structured_food_row:原子单元,不切
"""

from __future__ import annotations

from agents.retrieval.chunking import (
    MEDICAL_RECORD_SPEC,
    split_atomic,
    split_markdown,
    split_prose,
)


class TestProseSplitting:
    def test_long_text_splits_into_multiple_chunks(self):
        text = "体检报告显示各项指标大致正常。" * 100  # 1500 字
        chunks = split_prose(text, MEDICAL_RECORD_SPEC)
        assert len(chunks) >= 2
        # 每个 chunk 不应显著超过目标长度(有标点可切时)
        assert all(len(c) <= MEDICAL_RECORD_SPEC.chunk_size + 20 for c in chunks)

    def test_short_text_is_single_chunk(self):
        assert split_prose("短文本", MEDICAL_RECORD_SPEC) == ["短文本"]

    def test_blank_text_returns_empty(self):
        assert split_prose("   ", MEDICAL_RECORD_SPEC) == []


class TestMarkdownSplitting:
    def test_short_sections_kept_intact(self):
        body = (
            "# 知识包\n引言部分\n\n"
            "## 第一节\n这是第一节内容。\n\n"
            "## 第二节\n第二节内容。"
        )
        chunks = split_markdown(body)
        # 引言 + 两个小节,共 3 个 chunk,小节没有被切碎
        assert len(chunks) == 3
        assert chunks[0].startswith("# 知识包")
        assert chunks[1].startswith("## 第一节")
        assert chunks[2].startswith("## 第二节")

    def test_oversized_section_split_and_carries_header(self):
        long_body = "这是很长的康复注意事项说明。" * 60  # 840 字,超过 500
        chunks = split_markdown(f"## 长节\n{long_body}")
        assert len(chunks) >= 2
        # 递归切出的每个片段都要带得回 ## 标题上下文
        assert all(c.startswith("## 长节") for c in chunks)

    def test_blank_body_returns_empty(self):
        assert split_markdown("  \n  ") == []


class TestAtomicSplitting:
    def test_structured_row_never_split(self):
        long_row = "鸡蛋(蛋类)的营养成分,按每100克可食部计:" + "数据" * 200
        assert split_atomic(long_row) == [long_row]

    def test_blank_row_returns_empty(self):
        assert split_atomic("") == []
        assert split_atomic("   ") == []
