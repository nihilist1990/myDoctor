"""向量删除/重置不依赖 embedding 的回归测试(隐私硬约定)。

复现最危险的场景:用户配着 embedding 建了向量索引,后来清空了 API key
(或换机器没配),此时删除医疗记录 / 清空全部数据,Chroma 里的隐私文本
**仍然必须**能被清掉。删除走 chromadb 原生 client,全程不调 embedding。
"""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def isolated_chroma(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """隔离 Chroma 目录 + 关闭 embedding,返回 vector_store 模块。"""
    from retrieval import vector_store
    from config import settings
    from services import record_service

    chroma_dir = tmp_path / "chroma"
    chroma_dir.mkdir()
    monkeypatch.setattr(vector_store, "CHROMA_DIR", chroma_dir)
    # 固定 local 模式:本机 .env 可能是 server(采集入库时切的),但隔离测试
    # 不起 chroma 服务,模式必须在 fixture 里显式锁死,不能依赖 .env 默认。
    monkeypatch.setattr(vector_store, "get_chroma_mode", lambda: "local")
    # 名字绑定:settings 与 record_service 两边都 patch
    monkeypatch.setattr(settings, "is_embedding_available", lambda: False)
    monkeypatch.setattr(record_service, "is_embedding_available", lambda: False)

    return vector_store


def _seed_chunks(vector_store, user_id: int, record_ids: list[int]):
    """用原生 client 直接种入假向量(显式 embeddings,不触达任何模型)。

    client 必须从生产代码的 _get_raw_client() 拿,不能自己再 new 一个
    PersistentClient:chromadb 内部按数据路径缓存 System,同一目录以不同
    settings 二次构造会直接 ValueError。
    """
    client = vector_store._get_raw_client()
    name = vector_store._medical_records_collection_name(user_id)
    collection = client.get_or_create_collection(name)
    ids = [f"rec-{rid}-c0" for rid in record_ids]
    collection.add(
        ids=ids,
        documents=[f"用户{user_id}的隐私病历片段{r}" for r in record_ids],
        metadatas=[{"record_id": rid, "user_id": user_id} for rid in record_ids],
        embeddings=[[0.1] * 8 for _ in record_ids],
    )
    return client, name


class TestDeleteWithoutEmbedding:
    def test_delete_one_record_keeps_other(self, isolated_chroma):
        vs = isolated_chroma
        client, name = _seed_chunks(vs, user_id=7, record_ids=[101, 102])

        vs.delete_by_record_id(7, 101)  # 全程没有 embedding 配置

        remaining = client.get_collection(name).get()["ids"]
        assert remaining == ["rec-102-c0"]

    def test_delete_from_never_indexed_collection_is_noop(self, isolated_chroma):
        vs = isolated_chroma
        # collection 不存在 = 没有向量可删,不应抛错
        vs.delete_by_record_id(999, 1)

    def test_reset_drops_collection_and_is_idempotent(self, isolated_chroma):
        vs = isolated_chroma
        client, name = _seed_chunks(vs, user_id=7, record_ids=[101])

        vs.reset_collection(7)
        assert name not in [c.name for c in client.list_collections()]

        vs.reset_collection(7)  # 再删一次也不抛(幂等)

    def test_user_collections_are_isolated(self, isolated_chroma):
        vs = isolated_chroma
        client, alice_name = _seed_chunks(vs, user_id=1, record_ids=[10])
        _seed_chunks(vs, user_id=2, record_ids=[20])

        vs.delete_by_record_id(1, 10)

        # alice 清空后 collection 仍在但为空;bob 的向量原封不动
        assert client.get_collection(alice_name).get()["ids"] == []
        bob = client.get_collection(vs._medical_records_collection_name(2))
        assert bob.get()["ids"] == ["rec-20-c0"]


class TestServiceDeleteHooks:
    def test_delete_record_removes_vectors_with_embedding_off(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_chroma
    ):
        """service 层删除记录时,不能被 is_embedding_available=False 短路。"""
        from services import auth_service, record_service
        from storage import db as db_module

        monkeypatch.setattr(db_module, "DB_PATH", tmp_path / "cleanup.db")
        db_module.init_db()
        user = auth_service.register("alice", "Test1234")
        uid = user["id"]

        # embedding 关闭时建记录:SQLite 有行,但没有向量
        rid = record_service.create_record(
            uid,
            {
                "record_type": "就诊记录",
                "title": "敏感就诊",
                "original_text": "隐私内容",
            },
        )
        # 模拟"之前配着 key 时建过索引":手动种入向量
        vs = isolated_chroma
        client, name = _seed_chunks(vs, user_id=uid, record_ids=[rid])
        assert client.get_collection(name).get()["ids"] == [f"rec-{rid}-c0"]

        # 现在 embedding 仍关闭,删记录 → 向量必须一起没
        record_service.delete_record(uid, rid)
        assert client.get_collection(name).get()["ids"] == []

    def test_clear_medical_records_drops_collection_with_embedding_off(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_chroma
    ):
        """数据管理页'清空医疗记录':embedding 关闭也要真的 drop 向量 collection。"""
        from services import auth_service, data_management_service
        from storage import db as db_module

        monkeypatch.setattr(db_module, "DB_PATH", tmp_path / "clear.db")
        db_module.init_db()
        user = auth_service.register("bob", "Test1234")
        uid = user["id"]

        vs = isolated_chroma
        client, name = _seed_chunks(vs, user_id=uid, record_ids=[1, 2])

        data_management_service.clear_medical_records(uid)

        assert name not in [c.name for c in client.list_collections()]
