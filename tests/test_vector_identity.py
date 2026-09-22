"""统一写入内核的 embedding 身份盖章 / 一致性拦截回归测试。

覆盖 ``retrieval/vector_store.py::_ensure_collection_identity`` 的四种分支:
1. collection 不存在 → 带盖章创建;
2. 已盖章 → 身份全等放行,否则抛 EmbeddingIdentityMismatchError;
3. 老库未盖章有向量 → 探测维度,一致补盖章,不一致抛错;
4. 老库未盖章为空 → 直接盖章。

全部用临时目录 + FakeEmbeddings,不触达真实 embedding 服务。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from langchain_core.embeddings import FakeEmbeddings

from retrieval import embeddings, vector_store
from retrieval.embeddings import EmbeddingIdentity
from retrieval.vector_store import EmbeddingIdentityMismatchError


@pytest.fixture
def local_vs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """锁 local 模式 + 临时 Chroma 目录,返回 vector_store 模块。"""
    monkeypatch.setattr(vector_store, "CHROMA_DIR", tmp_path / "chroma")
    monkeypatch.setattr(vector_store, "get_chroma_mode", lambda: "local")
    return vector_store


def _use_identity(
    monkeypatch: pytest.MonkeyPatch,
    *,
    provider: str = "test",
    model: str = "m",
    dimension: int,
) -> None:
    """把当前 embedding 身份与 embedding 实例一起打桩。

    get_embedding_identity 给写入闸门用;get_embeddings 给 LangChain
    store 实际写向量用(FakeEmbeddings 指定维度)。
    """
    identity = EmbeddingIdentity(provider=provider, model=model, dimension=dimension)
    monkeypatch.setattr(embeddings, "get_embedding_identity", lambda: identity)
    monkeypatch.setattr(
        embeddings, "get_embeddings", lambda: FakeEmbeddings(size=dimension)
    )


class TestFirstWriteStamps:
    def test_knowledge_collection_created_with_stamp(self, local_vs, monkeypatch):
        _use_identity(monkeypatch, provider="p", model="mdl", dimension=128)
        local_vs.add_knowledge_chunks(
            texts=["hello"], metadatas=[{}], ids=["cur-itemx-0000"]
        )

        raw = local_vs._get_raw_collection(vector_store.MEDICAL_KNOWLEDGE_COLLECTION)
        assert raw is not None
        assert raw.metadata == {
            "emb_provider": "p", "emb_model": "mdl", "emb_dim": 128
        }

    def test_user_collection_created_with_stamp(self, local_vs, monkeypatch):
        _use_identity(monkeypatch, dimension=64)
        local_vs.add_chunks(
            user_id=9, texts=["rec"], metadatas=[{}], ids=["rec-1-c0"]
        )

        raw = local_vs._get_raw_collection("u9_medical_records")
        assert raw is not None
        assert raw.metadata["emb_dim"] == 64


class TestStampedMismatch:
    def test_dimension_mismatch_raises(self, local_vs, monkeypatch):
        _use_identity(monkeypatch, model="first", dimension=1024)
        local_vs.add_knowledge_chunks(
            texts=["a"], metadatas=[{}], ids=["cur-i-0000"]
        )

        # 换一个 512 维 embedding 再写 → 硬拦截,且信息含双方身份
        _use_identity(monkeypatch, model="second", dimension=512)
        with pytest.raises(EmbeddingIdentityMismatchError) as exc_info:
            local_vs.add_knowledge_chunks(
                texts=["b"], metadatas=[{}], ids=["cur-j-0000"]
            )
        message = str(exc_info.value)
        assert "first" in message and "second" in message
        assert "1024" in message and "512" in message

        # 被拦截的写入没有落库
        raw = local_vs._get_raw_collection(vector_store.MEDICAL_KNOWLEDGE_COLLECTION)
        assert raw.count() == 1

    def test_same_dimension_different_model_raises(self, local_vs, monkeypatch):
        _use_identity(monkeypatch, model="modelA", dimension=512)
        local_vs.add_knowledge_chunks(
            texts=["a"], metadatas=[{}], ids=["cur-i-0000"]
        )
        _use_identity(monkeypatch, model="modelB", dimension=512)
        with pytest.raises(EmbeddingIdentityMismatchError):
            local_vs.add_knowledge_chunks(
                texts=["b"], metadatas=[{}], ids=["cur-k-0000"]
            )

    def test_identical_identity_passes(self, local_vs, monkeypatch):
        _use_identity(monkeypatch, model="stable", dimension=512)
        local_vs.add_knowledge_chunks(
            texts=["a"], metadatas=[{}], ids=["cur-i-0000"]
        )
        local_vs.add_knowledge_chunks(
            texts=["b"], metadatas=[{}], ids=["cur-k-0000"]
        )
        raw = local_vs._get_raw_collection(vector_store.MEDICAL_KNOWLEDGE_COLLECTION)
        assert raw.count() == 2


class TestLegacyUnstamped:
    def test_backfills_stamp_when_dimension_matches(self, local_vs, monkeypatch):
        client = local_vs._get_raw_client()
        # 模拟盖章机制上线前的老 collection:无 metadata,已有 512 维向量
        legacy = client.create_collection("legacy_ok")
        legacy.add(ids=["old"], embeddings=[[0.01] * 512], documents=["old text"])

        _use_identity(monkeypatch, dimension=512)
        # 直接往老 collection 写(内核不区分 collection 用途)
        local_vs._write_chunks(
            "legacy_ok",
            texts=["new"], metadatas=[{}], ids=["new-0"],
        )

        meta = client.get_collection("legacy_ok").metadata
        assert meta["emb_dim"] == 512
        assert client.get_collection("legacy_ok").count() == 2

    def test_dimension_mismatch_raises(self, local_vs, monkeypatch):
        client = local_vs._get_raw_client()
        legacy = client.create_collection("legacy_bad")
        legacy.add(ids=["old"], embeddings=[[0.01] * 1024], documents=["old text"])

        _use_identity(monkeypatch, dimension=512)
        with pytest.raises(EmbeddingIdentityMismatchError) as exc_info:
            local_vs._write_chunks(
                "legacy_bad",
                texts=["new"], metadatas=[{}], ids=["new-0"],
            )
        assert "1024" in str(exc_info.value)
        # 失败写入不落库,老 metadata 维持未盖章(创建时未给 → None)
        assert client.get_collection("legacy_bad").metadata is None

    def test_empty_collection_stamped_directly(self, local_vs, monkeypatch):
        client = local_vs._get_raw_client()
        client.create_collection("legacy_empty")  # 空 + 无 metadata

        _use_identity(monkeypatch, dimension=256)
        local_vs._write_chunks(
            "legacy_empty",
            texts=["x"], metadatas=[{}], ids=["x-0"],
        )

        meta = client.get_collection("legacy_empty").metadata
        assert meta == {"emb_provider": "test", "emb_model": "m", "emb_dim": 256}

    def test_modify_preserves_existing_metadata(self, local_vs, monkeypatch):
        """补盖章是合并语义:collection 原有的其它 metadata 键不能被抹掉。"""
        client = local_vs._get_raw_client()
        client.create_collection(
            "legacy_keep", metadata={"custom_key": "keep-me"}
        )  # 空但有自定义 metadata

        _use_identity(monkeypatch, dimension=128)
        local_vs._write_chunks(
            "legacy_keep",
            texts=["x"], metadatas=[{}], ids=["x-0"],
        )

        meta = client.get_collection("legacy_keep").metadata
        assert meta["custom_key"] == "keep-me"
        assert meta["emb_dim"] == 128
