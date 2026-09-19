"""测试知识库 RAG 系统。

基于 FEATURE_LIST.md 功能 29/30 的功能描述：
- 知识库包含食物成分表 + 营养知识包 + 康复知识包
- 支持语义检索和精确查询
"""

from pathlib import Path


class TestKnowledgeSourceFiles:
    """知识库源文件完整性测试"""

    def test_nutrition_markdown_exists(self):
        md_files = list(Path("data/knowledge_sources/nutrition").glob("*.md"))
        assert len(md_files) >= 2, "营养知识包不足2个"

    def test_rehab_markdown_exists(self):
        md_files = list(Path("data/knowledge_sources/rehab").glob("*.md"))
        assert len(md_files) >= 2, "康复知识包不足2个"

    def test_nutrition_markdown_has_frontmatter(self):
        md = next(Path("data/knowledge_sources/nutrition").glob("*.md"))
        text = md.read_text(encoding="utf-8")
        assert text.startswith("---"), "Markdown 缺少 frontmatter"


class TestFoodSearch:
    """食物查询功能测试"""

    def test_find_food_by_name_exact(self):
        from agents.retrieval.knowledge_indexer import find_food_by_name

        results = find_food_by_name("鸡蛋")
        assert len(results) > 0, "未找到鸡蛋"
        assert results[0].get("food_name") == "鸡蛋"

    def test_find_food_by_name_partial(self):
        from agents.retrieval.knowledge_indexer import find_food_by_name

        results = find_food_by_name("鸡")
        assert len(results) > 0, "关键词'鸡'未找到任何食物"

    def test_find_food_empty_returns_empty(self):
        from agents.retrieval.knowledge_indexer import find_food_by_name

        results = find_food_by_name("")
        assert len(results) == 0, "空查询应返回空列表"


class TestKnowledgeIndexer:
    """知识库索引器测试"""

    def test_load_food_rows(self):
        from agents.retrieval.knowledge_indexer import load_food_rows

        rows = load_food_rows()
        assert len(rows) >= 150, f"食物数据不足150条，实际{len(rows)}"

    def test_reindex_all_knowledge_returns_stats(self, tmp_path, monkeypatch):
        """全量重建索引返回统计。

        必须隔离:
        - CHROMA_DIR 指向 tmp,reset_knowledge_collection() 不能 drop 生产库;
        - get_embeddings 打桩成 FakeEmbeddings,不触达 Ollama/HF,也不花钱。
        """
        from langchain_core.embeddings import FakeEmbeddings

        from agents.retrieval import embeddings, vector_store
        from agents.retrieval.knowledge_indexer import reindex_all_knowledge

        monkeypatch.setattr(vector_store, "CHROMA_DIR", tmp_path / "chroma")
        monkeypatch.setattr(
            embeddings, "get_embeddings", lambda: FakeEmbeddings(size=1024)
        )

        stats = reindex_all_knowledge()
        assert "food_rows_indexed" in stats
        assert "markdown_chunks_indexed" in stats
        assert "chunks_total" in stats
        assert stats["chunks_total"] == (
            stats["food_rows_indexed"] + stats["markdown_chunks_indexed"]
        )
        # 真的写进了 tmp 而不是生产目录
        assert (tmp_path / "chroma").exists()