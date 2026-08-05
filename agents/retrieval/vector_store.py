"""向量库封装(本地 Chroma)。

设计重点
--------
1. 单一职责:只负责"向量存取",不关心数据来自哪里、切分逻辑是什么。
   领域逻辑(医疗记录如何索引)放在 medical_record_indexer.py。
2. 持久化:本地文件目录,和 SQLite 同一种"零部署"风格。
3. 每用户一个 collection:``u{uid}_medical_records``(Q16 决策)。
   老的 ``medical_records_chunks`` 只作为 legacy 常量保留,
   scripts/migrate_multiuser.py 把它搬到 ``u{admin_id}_medical_records`` 后 drop。
4. 缓存:store 实例按 uid 缓存到 ``_MEDICAL_RECORDS_STORES`` dict,
   不再用 ``@lru_cache(maxsize=1)``——那种单例会跨用户共享。
5. 暴露 LangChain 标准 Document 接口,让 LLM agent 工具能直接拿到带 metadata 的结果。

多用户约定(防漏)
------------------
- 所有针对用户医疗记录 collection 的 helper 都必须传 ``user_id: int``。
  签名上不给默认值,漏传直接 TypeError(fail loud)。
- 公共知识库(``medical_knowledge_chunks``)不隔离,不需要 user_id——
  它装的是食物成分表、临床指南等公共数据。

Java 开发者注意
---------------
- Chroma 在这里类似一个本地 Elasticsearch:文档 + metadata + 相似度检索。
- ``Document(page_content, metadata)`` 是 LangChain 通用的"文档"抽象,
  类似 Spring Data 里 Generic Entity + 一个 String body。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# 本地 Chroma 持久化目录,和 SQLite 同级,统一放在 data/ 下
CHROMA_DIR = Path("data/chroma")

# 【legacy】老的、全用户共享的医疗记录 collection 名。
# 仅供迁移脚本用来搬迁 + drop;新代码不要读这个 collection。
LEGACY_MEDICAL_RECORDS_COLLECTION = "medical_records_chunks"

# 权威知识库 collection:食物成分表、指南、药品说明书等(不隔离,公共)
MEDICAL_KNOWLEDGE_COLLECTION = "medical_knowledge_chunks"


def _medical_records_collection_name(user_id: int) -> str:
    """按用户 id 生成 collection 名。

    命名格式:``u{uid}_medical_records``
    Chroma collection 名必须 3~63 字符 + 只允许字母数字下划线连字符 +
    以字母/数字开头,格式满足。
    """
    if not isinstance(user_id, int):
        raise TypeError(
            f"user_id 必须是 int,收到 {type(user_id).__name__}={user_id!r}"
        )
    return f"u{user_id}_medical_records"


def _build_chroma(collection_name: str) -> Any:
    """构造 Chroma store 的公共逻辑。"""
    from langchain_chroma import Chroma

    from agents.retrieval.embeddings import get_embeddings

    CHROMA_DIR.mkdir(parents=True, exist_ok=True)
    return Chroma(
        collection_name=collection_name,
        embedding_function=get_embeddings(),
        persist_directory=str(CHROMA_DIR),
    )


# ============================================================
# 按用户缓存的 store
# ============================================================

# uid -> Chroma store 实例。首次拿的时候构造,之后复用。
# 用 dict 而不是 @lru_cache,因为要按 key 精确清除(reset 单个用户时)。
_MEDICAL_RECORDS_STORES: dict[int, Any] = {}


def get_medical_records_store(user_id: int) -> Any:
    """返回指定用户的医疗记录 Chroma vector store(按 uid 缓存)。"""
    store = _MEDICAL_RECORDS_STORES.get(user_id)
    if store is None:
        store = _build_chroma(_medical_records_collection_name(user_id))
        _MEDICAL_RECORDS_STORES[user_id] = store
    return store


# 权威知识库是全局共享的,继续用简单的模块级单例(不涉及用户隔离)
_MEDICAL_KNOWLEDGE_STORE: Any = None


def get_medical_knowledge_store() -> Any:
    """返回权威医学知识库的 Chroma vector store(公共,不隔离)。"""
    global _MEDICAL_KNOWLEDGE_STORE
    if _MEDICAL_KNOWLEDGE_STORE is None:
        _MEDICAL_KNOWLEDGE_STORE = _build_chroma(MEDICAL_KNOWLEDGE_COLLECTION)
    return _MEDICAL_KNOWLEDGE_STORE


def _invalidate_medical_records_cache(user_id: int) -> None:
    """清掉指定用户的 medical_records store 缓存(reset 后调用)。"""
    _MEDICAL_RECORDS_STORES.pop(user_id, None)


def _invalidate_knowledge_cache() -> None:
    global _MEDICAL_KNOWLEDGE_STORE
    _MEDICAL_KNOWLEDGE_STORE = None


# ============================================================
# 通用增删查(全部按用户隔离)
# ============================================================

def add_chunks(
    user_id: int,
    texts: list[str],
    metadatas: list[dict[str, Any]],
    ids: list[str],
) -> None:
    """把一批文本片段写入指定用户的向量库。

    ids 必须显式提供,这样后续可以按 id 精确删除/更新,而不是猜。
    """
    if not texts:
        return
    store = get_medical_records_store(user_id)
    store.add_texts(texts=texts, metadatas=metadatas, ids=ids)


def delete_by_record_id(user_id: int, record_id: int) -> None:
    """删除某条 record_id 对应的所有 chunk(在该用户的 collection 里)。

    Chroma 支持 where 条件删除。我们的 chunk id 约定是 "rec-{record_id}-c{chunk_idx}",
    所以也可以按前缀删,但用 where filter 更稳。
    """
    store = get_medical_records_store(user_id)
    try:
        store.delete(where={"record_id": int(record_id)})
    except Exception as exc:  # noqa: BLE001
        logger.exception(
            "delete vectors for user=%d record=%s failed: %s",
            user_id, record_id, exc,
        )


def similarity_search(user_id: int, query: str, k: int = 4) -> list[Any]:
    """在指定用户的 collection 里做语义检索,返回 LangChain ``Document`` 列表。

    每个 Document:
    - page_content: 命中的 chunk 文本
    - metadata: {"record_id": ..., "title": ..., "record_type": ...,
                 "record_date": ..., "chunk_index": ..., "chunk_total": ...}
    """
    store = get_medical_records_store(user_id)
    return store.similarity_search(query=query, k=k)


def similarity_search_with_score(
    user_id: int, query: str, k: int = 4
) -> list[tuple[Any, float]]:
    """在指定用户的 collection 里做带相似度分数的检索。

    Chroma 默认返回的是距离(越小越相似),不同距离度量需要换算才能解读,
    这里直接透传,UI/工具按需展示。
    """
    store = get_medical_records_store(user_id)
    return store.similarity_search_with_score(query=query, k=k)


def reset_collection(user_id: int) -> None:
    """完全清空指定用户的医疗记录 collection,用于"重建索引"/"清空数据"。"""
    try:
        store = get_medical_records_store(user_id)
        if hasattr(store, "reset_collection"):
            store.reset_collection()
        else:
            store.delete(where={})
    except Exception as exc:  # noqa: BLE001
        logger.exception(
            "reset medical_records collection for user=%d failed: %s",
            user_id, exc,
        )
    finally:
        _invalidate_medical_records_cache(user_id)


# ============================================================
# 迁移辅助(供 scripts/migrate_multiuser.py 调用)
# ============================================================

def open_legacy_medical_records_store() -> Any:
    """打开老的全用户共享 collection(仅迁移用)。

    新代码不要用它;PR#4 之后应该只有 scripts/migrate_multiuser.py 会 import。
    """
    return _build_chroma(LEGACY_MEDICAL_RECORDS_COLLECTION)


def drop_legacy_medical_records_collection() -> None:
    """删除老的全用户共享 collection(迁移完成后调用)。"""
    try:
        store = open_legacy_medical_records_store()
        if hasattr(store, "reset_collection"):
            store.reset_collection()
        else:
            store.delete(where={})
    except Exception as exc:  # noqa: BLE001
        logger.exception("drop legacy medical_records collection failed: %s", exc)


# ============================================================
# 权威知识库 collection 的增删查(公共,不需要 user_id)
# ============================================================

def add_knowledge_chunks(
    texts: list[str],
    metadatas: list[dict[str, Any]],
    ids: list[str],
) -> None:
    """把权威知识 chunk 写入 medical_knowledge_chunks collection。"""
    if not texts:
        return
    store = get_medical_knowledge_store()
    store.add_texts(texts=texts, metadatas=metadatas, ids=ids)


def knowledge_similarity_search_with_score(
    query: str, k: int = 4
) -> list[tuple[Any, float]]:
    """在权威知识库中做语义检索(公共知识库,不需要 user_id)。"""
    store = get_medical_knowledge_store()
    return store.similarity_search_with_score(query=query, k=k)


def reset_knowledge_collection() -> None:
    """清空权威知识库 collection(公共)。"""
    try:
        store = get_medical_knowledge_store()
        if hasattr(store, "reset_collection"):
            store.reset_collection()
        else:
            store.delete(where={})
    except Exception as exc:  # noqa: BLE001
        logger.exception("reset knowledge collection failed: %s", exc)
    finally:
        _invalidate_knowledge_cache()
