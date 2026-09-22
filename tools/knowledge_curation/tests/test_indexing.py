"""indexing.py 的离线测试:假后端注入,全程不碰 chromadb/embedding/网络。"""

from __future__ import annotations

from pathlib import Path

import pytest

from tools.knowledge_curation import curation, indexing, store
from tools.knowledge_curation.models import INDEX_INDEXED, INDEX_NOT_INDEXED, INDEX_STALE

ORIGIN = "https://www.nhc.gov.cn/sps/s7891/202302/xxx.shtml"


def _approved(
    tmp_path: Path, name: str, body: bytes, origin: str = ORIGIN, **approve_overrides
) -> dict:
    """ingest → approve,返回已批准(not_indexed)item。"""
    f = tmp_path / name
    f.write_bytes(body)
    admitted = curation.ingest_file(
        f, actor="tester", origin_url=origin, channel="browser",
    )
    assert admitted["ok"], admitted
    fields = dict(
        summary="国家卫生健康委成人慢性病食养指南测试条目内容",
        domain="nutrition",
        authority_tier="B",
        license="government_public_cite",
        attribution="国家卫生健康委(测试)",
        language="zh",
        condition="diabetes",
        edition="2023",
        chunk_type="guideline_section",
        note="",
    )
    fields.update(approve_overrides)
    return curation.approve(admitted["item"]["item_id"], actor="boss", fields=fields)


class FakeBackend:
    """记录调用的假向量后端;不连任何库。"""

    def __init__(self) -> None:
        self.replaced: list[tuple[str, int, list[dict]]] = []
        self.deleted: list[str] = []
        self._ids: set[str] = set()
        self.raise_for: str | None = None

    def replace_item(self, item_id, texts, metadatas, ids):
        if item_id == self.raise_for:
            raise RuntimeError("simulated chroma outage")
        assert len(texts) == len(metadatas) == len(ids)
        self.replaced.append((item_id, len(texts), metadatas))
        self._ids.add(item_id)

    def delete_item(self, item_id):
        self.deleted.append(item_id)
        self._ids.discard(item_id)
        return 1

    def indexed_item_ids(self):
        return set(self._ids)


@pytest.fixture
def fake_backend(monkeypatch) -> FakeBackend:
    backend = FakeBackend()
    monkeypatch.setattr(indexing, "get_backend", lambda: backend)
    return backend


class TestBuildChunks:
    def test_ids_metadata_and_header(self, isolated_root: Path, tmp_path: Path):
        body = ("糖尿病患者应控制总能量摄入,合理分配三餐。" * 30).encode("utf-8")
        item = _approved(tmp_path, "g.txt", body)
        built = indexing.build_chunks_for_item(item)

        assert len(built) > 1
        first = built[0]
        assert first["id"] == f"cur-{item['item_id']}-0000"
        assert first["text"].startswith("来源:国家卫生健康委(测试);领域:nutrition")
        meta = first["metadata"]
        assert meta["item_id"] == item["item_id"]
        assert meta["source_id"] == item["source_id"]
        assert meta["source_url"] == ORIGIN
        assert meta["authority_tier"] == "B"
        assert meta["license"] == "government_public_cite"
        assert meta["chunk_type"] == "guideline_section"
        assert meta["chunk_index"] == 0
        assert meta["chunk_total"] == len(built)
        assert isinstance(meta["chunk_index"], int)
        # metadata 全部是 Chroma 接受的标量,且没有 None
        assert all(v is not None and isinstance(v, (str, int, float, bool))
                   for v in meta.values())

    def test_chunk_indices_sequential(self, isolated_root: Path, tmp_path: Path):
        body = ("低盐低脂饮食,多吃蔬菜。" * 50).encode("utf-8")
        item = _approved(tmp_path, "g2.txt", body)
        built = indexing.build_chunks_for_item(item)
        assert [b["metadata"]["chunk_index"] for b in built] == list(range(len(built)))


class TestRunIndex:
    def test_happy_path_marks_indexed(
        self, isolated_root: Path, tmp_path: Path, fake_backend: FakeBackend
    ):
        item = _approved(tmp_path, "a.txt", "食养原则第一条。".encode("utf-8") * 20)
        report = indexing.run_index()

        assert report["errors"] == []
        assert report["chunks_added"] >= 1
        assert report["indexed"][0]["item_id"] == item["item_id"]
        assert store.get_item(item["item_id"])["index_status"] == INDEX_INDEXED
        assert store.get_item(item["item_id"])["indexed_at"]
        assert fake_backend.replaced[0][0] == item["item_id"]

    def test_stale_item_reindexed_replace(
        self, isolated_root: Path, tmp_path: Path, fake_backend: FakeBackend
    ):
        item = _approved(tmp_path, "a.txt", "初版内容。".encode("utf-8") * 20)
        indexing.run_index()
        assert store.get_item(item["item_id"])["index_status"] == INDEX_INDEXED

        # reopen → 再批准:状态回到 stale,要求重建向量
        curation.reopen(item["item_id"])
        curation.approve(
            item["item_id"], actor="boss",
            fields=dict(
                summary="国家卫生健康委成人慢性病食养指南测试条目内容",
                domain="nutrition", authority_tier="B",
                license="government_public_cite", attribution="国家卫生健康委(测试)",
                language="zh", condition="diabetes", edition="2023",
                chunk_type="guideline_section", note="",
            ),
        )
        assert store.get_item(item["item_id"])["index_status"] == INDEX_STALE

        report = indexing.run_index()
        assert report["errors"] == []
        item_ids_replaced = [r[0] for r in fake_backend.replaced]
        assert item_ids_replaced.count(item["item_id"]) == 2
        assert store.get_item(item["item_id"])["index_status"] == INDEX_INDEXED

    def test_backend_failure_leaves_not_indexed_and_continues(
        self, isolated_root: Path, tmp_path: Path, fake_backend: FakeBackend
    ):
        first = _approved(
            tmp_path, "first.txt", "第一条内容。".encode("utf-8") * 20,
            condition="hypertension",
        )
        second = _approved(
            tmp_path, "second.txt", "第二条内容。".encode("utf-8") * 20,
            condition="diabetes",
        )
        # iter_indexable 按 created_at 倒序:second 在前;让它失败,first 必须照常成功
        fake_backend.raise_for = second["item_id"]

        report = indexing.run_index()
        codes = {e["item_id"]: e["code"] for e in report["errors"]}
        assert codes.get(second["item_id"]) == "failed"
        indexed_ids = {e["item_id"] for e in report["indexed"]}
        assert first["item_id"] in indexed_ids
        assert store.get_item(second["item_id"])["index_status"] == INDEX_NOT_INDEXED
        assert store.get_item(first["item_id"])["index_status"] == INDEX_INDEXED

    def test_extraction_empty_code(
        self, isolated_root: Path, tmp_path: Path, fake_backend: FakeBackend
    ):
        # .bin → extract.kind=other,normalize 明确报错,不当成功
        f = tmp_path / "blob.bin"
        f.write_bytes(b"\x00\x01\x02binary")
        admitted = curation.ingest_file(f, actor="tester", origin_url=ORIGIN)
        curation.approve(
            admitted["item"]["item_id"], actor="boss",
            fields=dict(
                summary="国家卫生健康委成人慢性病食养指南测试条目内容",
                domain="general", authority_tier="B",
                license="government_public_cite", attribution="测试",
                language="zh", condition="", edition="2023",
                chunk_type="guideline_section", note="",
            ),
        )
        report = indexing.run_index()
        assert len(report["errors"]) == 1
        assert report["errors"][0]["code"] == "extraction_empty"
        assert report["chunks_added"] == 0

    def test_orphan_reaped(
        self, isolated_root: Path, tmp_path: Path, fake_backend: FakeBackend
    ):
        item = _approved(tmp_path, "a.txt", "孤儿回收测试内容。".encode("utf-8") * 10)
        # 向量库里有一个已经不属任何 approved 条目的 item_id
        fake_backend._ids.add("item_ghost1234567")
        report = indexing.run_index()
        assert "item_ghost1234567" in report["reaped"]
        assert "item_ghost1234567" in fake_backend.deleted
        # 当前条目没被误删
        assert item["item_id"] not in fake_backend.deleted

    def test_dry_run_writes_nothing(
        self, isolated_root: Path, tmp_path: Path, monkeypatch
    ):
        _approved(tmp_path, "a.txt", "干跑测试内容。".encode("utf-8") * 20)

        def _boom():
            raise AssertionError("dry-run 不应实例化后端")

        monkeypatch.setattr(indexing, "get_backend", _boom)
        report = indexing.run_index(dry_run=True)

        assert report["processed"] == 1
        assert report["planned"][0]["chunks"] >= 1
        assert report["indexed"] == [] and report["chunks_added"] == 0
        # 状态保持 not_indexed
        assert len(store.iter_indexable_items()) == 1

    def test_source_filter_and_limit(
        self, isolated_root: Path, tmp_path: Path, fake_backend: FakeBackend
    ):
        a = _approved(
            tmp_path, "a.txt", "甲源内容。".encode() * 20,
            attribution="甲", condition="diabetes",
        )
        _approved(
            tmp_path, "b.txt", "乙源内容。".encode() * 20,
            origin="https://www.sport.gov.cn/guide.shtml",
            attribution="乙", condition="gout",
        )
        report = indexing.run_index(source_id=a["source_id"])
        assert report["processed"] == 1
        assert report["indexed"][0]["item_id"] == a["item_id"]

    def test_empty_queue(self, isolated_root: Path, fake_backend: FakeBackend):
        report = indexing.run_index()
        assert report["processed"] == 0
        assert report["errors"] == [] and report["reaped"] == []


class TestNativeReap:
    """P1:backend 构造失败(embedding 不可用)时,原生 client 回收仍必须工作。"""

    def _isolated_vector_store(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        from langchain_core.embeddings import FakeEmbeddings

        from retrieval import embeddings, vector_store
        from retrieval.embeddings import EmbeddingIdentity

        monkeypatch.setattr(vector_store, "CHROMA_DIR", tmp_path / "chroma-vs")
        monkeypatch.setattr(vector_store, "get_chroma_mode", lambda: "local")
        monkeypatch.setattr(
            embeddings, "get_embedding_identity",
            lambda: EmbeddingIdentity("test", "m", 1024),
        )
        monkeypatch.setattr(
            embeddings, "get_embeddings", lambda: FakeEmbeddings(size=1024)
        )
        return vector_store

    def _seed_curated_vector(self, vector_store, item_id: str) -> None:
        vector_store.add_knowledge_chunks(
            texts=["curated orphan"],
            metadatas=[{"item_id": item_id}],
            ids=[f"cur-{item_id}-0000"],
        )

    def test_reap_orphans_without_backend(
        self, isolated_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        vs = self._isolated_vector_store(tmp_path, monkeypatch)
        self._seed_curated_vector(vs, "item_orphan")  # items.jsonl 无此条 → 孤儿

        result = indexing.reap_orphans()

        assert result["errors"] == []
        assert result["reaped"] == ["item_orphan"]
        assert vs.list_knowledge_curated_item_ids() == set()

    def test_run_index_backend_unavailable_still_reaps(
        self, isolated_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        vs = self._isolated_vector_store(tmp_path, monkeypatch)
        self._seed_curated_vector(vs, "item_orphan")

        def _boom() -> object:
            raise RuntimeError("embedding off")

        monkeypatch.setattr(indexing, "get_backend", _boom)
        report = indexing.run_index()

        assert report["processed"] == 0
        assert report["reaped"] == ["item_orphan"]

    def test_run_index_backend_down_marks_items_and_reaps(
        self, isolated_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        vs = self._isolated_vector_store(tmp_path, monkeypatch)
        self._seed_curated_vector(vs, "item_orphan")
        approved = _approved(tmp_path, "guide.txt", "食养指导内容。".encode() * 20)

        def _boom() -> object:
            raise RuntimeError("embedding off")

        monkeypatch.setattr(indexing, "get_backend", _boom)
        report = indexing.run_index()

        assert report["processed"] == 1
        assert report["errors"][0]["code"] == "embedding_unavailable"
        assert report["reaped"] == ["item_orphan"]
        # 条目未被误标 indexed,修好配置后可重跑
        assert store.get_item(approved["item_id"])["index_status"] == INDEX_NOT_INDEXED
