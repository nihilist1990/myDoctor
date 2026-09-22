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
        from retrieval.knowledge_indexer import find_food_by_name

        results = find_food_by_name("鸡蛋")
        assert len(results) > 0, "未找到鸡蛋"
        assert results[0].get("food_name") == "鸡蛋"

    def test_find_food_by_name_partial(self):
        from retrieval.knowledge_indexer import find_food_by_name

        results = find_food_by_name("鸡")
        assert len(results) > 0, "关键词'鸡'未找到任何食物"

    def test_find_food_empty_returns_empty(self):
        from retrieval.knowledge_indexer import find_food_by_name

        results = find_food_by_name("")
        assert len(results) == 0, "空查询应返回空列表"


class TestKnowledgeIndexer:
    """知识库索引器测试"""

    def test_load_food_rows(self):
        from retrieval.knowledge_indexer import load_food_rows

        rows = load_food_rows()
        assert len(rows) >= 150, f"食物数据不足150条，实际{len(rows)}"

    def test_reindex_all_knowledge_returns_stats(self, tmp_path, monkeypatch):
        """全量重建索引返回统计。

        必须隔离:
        - CHROMA_DIR 指向 tmp,reset_knowledge_collection() 不能 drop 生产库;
        - get_embeddings 打桩成 FakeEmbeddings,不触达 Ollama/HF,也不花钱。
        """
        from langchain_core.embeddings import FakeEmbeddings

        from retrieval import embeddings, vector_store
        from retrieval.knowledge_indexer import reindex_all_knowledge

        monkeypatch.setattr(vector_store, "CHROMA_DIR", tmp_path / "chroma")
        # 同 test_vector_cleanup:隔离测试锁 local,不吃 .env 的 server 模式
        monkeypatch.setattr(vector_store, "get_chroma_mode", lambda: "local")
        monkeypatch.setattr(
            embeddings, "get_embeddings", lambda: FakeEmbeddings(size=1024)
        )

        stats = reindex_all_knowledge()
        assert "food_rows_indexed" in stats
        assert "markdown_chunks_indexed" in stats
        assert "chunks_total" in stats

    def _seed_knowledge_vectors(self, vector_store, *, ids_meta: list[tuple[str, dict]]):
        """原生 client 直接种向量(无盖章),模拟库里已有的 md-/cur- chunk。"""
        client = vector_store._get_raw_client()
        collection = client.get_or_create_collection(
            vector_store.MEDICAL_KNOWLEDGE_COLLECTION
        )
        collection.add(
            ids=[i for i, _ in ids_meta],
            embeddings=[[0.01] * 1024 for _ in ids_meta],
            documents=[f"doc-{i}" for i, _ in ids_meta],
            metadatas=[m for _, m in ids_meta],
        )

    def _patch_1024(self, monkeypatch, vector_store, embeddings):
        from langchain_core.embeddings import FakeEmbeddings

        from retrieval.embeddings import EmbeddingIdentity

        monkeypatch.setattr(
            embeddings, "get_embedding_identity",
            lambda: EmbeddingIdentity("test", "m", 1024),
        )
        monkeypatch.setattr(
            embeddings, "get_embeddings", lambda: FakeEmbeddings(size=1024)
        )

    def test_reindex_all_preserves_curated_chunks(self, tmp_path, monkeypatch):
        """全量重建只替换 food-/md- 命名空间,cur-* 采集向量原样保留。"""
        from retrieval import embeddings, vector_store
        from retrieval.knowledge_indexer import reindex_all_knowledge

        monkeypatch.setattr(vector_store, "CHROMA_DIR", tmp_path / "chroma")
        monkeypatch.setattr(vector_store, "get_chroma_mode", lambda: "local")
        self._seed_knowledge_vectors(
            vector_store,
            ids_meta=[("cur-itemkeep-0000", {"item_id": "itemkeep"})],
        )
        self._patch_1024(monkeypatch, vector_store, embeddings)

        reindex_all_knowledge()

        raw = vector_store._get_raw_collection(
            vector_store.MEDICAL_KNOWLEDGE_COLLECTION
        )
        ids = raw.get(include=[])["ids"]
        assert "cur-itemkeep-0000" in ids            # 采集向量保住
        assert any(i.startswith("food-") for i in ids)  # 内置确实重建
        # 老库补盖章成功
        assert raw.metadata["emb_dim"] == 1024

    def test_reindex_food_preserves_md_and_curated(self, tmp_path, monkeypatch):
        """只重建食物表时,md-* Markdown 知识与 cur-* 采集向量都不能动。"""
        from retrieval import embeddings, vector_store
        from retrieval.knowledge_indexer import reindex_food_composition

        monkeypatch.setattr(vector_store, "CHROMA_DIR", tmp_path / "chroma")
        monkeypatch.setattr(vector_store, "get_chroma_mode", lambda: "local")
        self._seed_knowledge_vectors(vector_store, ids_meta=[
            ("md-mdlfile-0", {"chunk_type": "markdown_section"}),
            ("cur-itemkeep-0000", {"item_id": "itemkeep"}),
        ])
        self._patch_1024(monkeypatch, vector_store, embeddings)

        reindex_food_composition()

        raw = vector_store._get_raw_collection(
            vector_store.MEDICAL_KNOWLEDGE_COLLECTION
        )
        ids = set(raw.get(include=[])["ids"])
        assert "md-mdlfile-0" in ids
        assert "cur-itemkeep-0000" in ids
        assert any(i.startswith("food-") for i in ids)