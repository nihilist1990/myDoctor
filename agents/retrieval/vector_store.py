"""向量库封装(本地 Chroma)。

设计重点
--------
1. 单一职责:只负责"向量存取",不关心数据来自哪里、切分逻辑是什么。
   领域逻辑(医疗记录如何索引)放在 medical_record_indexer.py。
2. 持久化:本地文件目录,和 SQLite 同一种"零部署"风格。
3. lru_cache 单例:Chroma 客户端不要重复创建。
4. 暴露 LangChain 标准 Document 接口,让 LLM agent 工具能直接拿到带 metadata 的结果。

Java 开发者注意
---------------
- Chroma 在这里类似一个本地 Elasticsearch:文档 + metadata + 相似度检索。
- `Document(page_content, metadata)` 是 LangChain 通用的"文档"抽象,
  类似 Spring Data 里 Generic Entity + 一个 String body。
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# 本地 Chroma 持久化目录,和 SQLite 同级,统一放在 data/ 下
CHROMA_DIR = Path("data/chroma")

# 医疗记录的 collection 名,不同领域(档案、记录等)应该用不同 collection
MEDICAL_RECORDS_COLLECTION = "medical_records_chunks"

# 权威知识库 collection:食物成分表、指南、药品说明书等
MEDICAL_KNOWLEDGE_COLLECTION = "medical_knowledge_chunks"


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


@lru_cache(maxsize=1)
def get_medical_records_store() -> Any:
    """返回医疗记录的 Chroma vector store(单例)。"""
    return _build_chroma(MEDICAL_RECORDS_COLLECTION)


@lru_cache(maxsize=1)
def get_medical_knowledge_store() -> Any:
    """返回权威医学知识库的 Chroma vector store(单例)。"""
    return _build_chroma(MEDICAL_KNOWLEDGE_COLLECTION)


def _invalidate_store_cache() -> None:
    """清掉 store 的单例缓存。在做完全重建索引时用。"""
    get_medical_records_store.cache_clear()
    get_medical_knowledge_store.cache_clear()


# ============================================================
# 通用增删查
# ============================================================

def add_chunks(
    texts: list[str],
    metadatas: list[dict[str, Any]],
    ids: list[str],
) -> None:
    """把一批文本片段写入向量库。

    ids 必须显式提供,这样后续可以按 id 精确删除/更新,而不是猜。
    """
    if not texts:
        return
    store = get_medical_records_store()
    store.add_texts(texts=texts, metadatas=metadatas, ids=ids)


def delete_by_record_id(record_id: int) -> None:
    """删除某条 record_id 对应的所有 chunk。

    Chroma 支持 where 条件删除。我们的 chunk id 约定是 "rec-{record_id}-c{chunk_idx}",
    所以也可以按前缀删,但用 where filter 更稳。
    """
    store = get_medical_records_store()
    try:
        store.delete(where={"record_id": int(record_id)})
    except Exception as exc:  # noqa: BLE001
        logger.exception("delete vectors for record %s failed: %s", record_id, exc)


def similarity_search(query: str, k: int = 4) -> list[Any]:
    """语义检索,返回 LangChain `Document` 列表。

    每个 Document:
    - page_content: 命中的 chunk 文本
    - metadata: {"record_id": ..., "title": ..., "record_type": ...,
                 "record_date": ..., "chunk_index": ..., "chunk_total": ...}
    """
    store = get_medical_records_store()
    return store.similarity_search(query=query, k=k)


def similarity_search_with_score(query: str, k: int = 4) -> list[tuple[Any, float]]:
    """带相似度分数的检索。

    Chroma 默认返回的是距离(越小越相似),不同距离度量需要换算才能解读,
    这里直接透传,UI/工具按需展示。
    """
    store = get_medical_records_store()
    return store.similarity_search_with_score(query=query, k=k)


def reset_collection() -> None:
    """完全清空医疗记录 collection,用于"重建索引"功能。"""
    _reset_store(get_medical_records_store)


def _reset_store(store_factory) -> None:
    """重置任意 Chroma collection 的公共逻辑。"""
    try:
        store = store_factory()
        if hasattr(store, "reset_collection"):
            store.reset_collection()
        else:
            store.delete(where={})
    except Exception as exc:  # noqa: BLE001
        logger.exception("reset collection failed, will rebuild from scratch: %s", exc)
    finally:
        _invalidate_store_cache()


# ============================================================
# 权威知识库 collection 的增删查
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
    """在权威知识库中做语义检索。"""
    store = get_medical_knowledge_store()
    return store.similarity_search_with_score(query=query, k=k)


def reset_knowledge_collection() -> None:
    """清空权威知识库 collection。"""
    _reset_store(get_medical_knowledge_store)