"""医疗记录的"索引器":负责把一条 medical_record 切分成 chunk 并写入向量库。

设计重点
--------
1. 这一层是"领域逻辑",负责决定:
   - 一条记录的哪些字段进入 chunk(标题、摘要、原文)
   - 切分策略(字符数滑窗)
   - chunk id 编码方式(便于按 record_id 删除)
   - metadata 放什么(让检索结果能反向定位原记录)
2. 向量库的具体存取细节封装在 vector_store 里,这里只调它的接口。
3. 任何对外的"建索引/删索引/重建"动作都收敛到这个模块,
   service 层只调它,不直接碰向量库。

多用户约定
----------
- 每个函数首参 ``user_id: int``,漏传 → TypeError。
- 向量库按用户隔离,每个 uid 一个 collection(见 vector_store.py)。
- metadata 里也埋一份 ``user_id``,便于日后跨 collection 排查/审计。

Java 开发者注意
---------------
- 这相当于"Indexer Service",在 Java 项目里通常会写成 `MedicalRecordIndexService`。
- chunk 的 id 编码("rec-{id}-c{idx}")是工程上很常见的小技巧:
  让 id 可读、可排序、可按前缀过滤。
"""

from __future__ import annotations

import logging
from typing import Any

from agents.retrieval import vector_store

logger = logging.getLogger(__name__)


# 字符数切分,500 字一段,前后留 100 字 overlap 防止把句子切碎。
# 中文场景下用字符级别,英文场景下应该用 token 级别。
CHUNK_SIZE = 500
CHUNK_OVERLAP = 100


def _build_full_text(record: dict[str, Any]) -> str:
    """把一条记录的可索引字段拼成一段连贯文本。

    顺序很重要:title 和 ai_summary 放前面,这样即使被切分到第一个 chunk,
    也能携带足够的"这是什么"上下文,提高单 chunk 的可解释性。
    """
    parts: list[str] = []
    title = (record.get("title") or "").strip()
    record_type = (record.get("record_type") or "").strip()
    record_date = (record.get("record_date") or "").strip()
    ai_summary = (record.get("ai_summary") or "").strip()
    risk_notes = (record.get("risk_notes") or "").strip()
    original_text = (record.get("original_text") or "").strip()

    header_bits = [b for b in [record_type, record_date, title] if b]
    if header_bits:
        parts.append(" / ".join(header_bits))
    if ai_summary:
        parts.append(f"摘要:{ai_summary}")
    if risk_notes:
        parts.append(f"风险提示:{risk_notes}")
    if original_text:
        parts.append(f"原文:\n{original_text}")
    return "\n\n".join(parts)


def _split(text: str) -> list[str]:
    """字符数滑窗切分。

    用 LangChain 的 RecursiveCharacterTextSplitter,中文友好。
    """
    from langchain_text_splitters import RecursiveCharacterTextSplitter

    splitter = RecursiveCharacterTextSplitter(
        chunk_size=CHUNK_SIZE,
        chunk_overlap=CHUNK_OVERLAP,
        # 默认 separators 是 ["\n\n", "\n", " ", ""],中文里 "" 兜底很重要
        # 我们额外加上中文标点,切分更自然
        separators=["\n\n", "\n", "。", "!", "?", ";", ",", " ", ""],
    )
    return splitter.split_text(text)


def _chunk_id(record_id: int, idx: int) -> str:
    """chunk 的稳定 id。

    约定:rec-{record_id}-c{chunk_idx}
    - 可读
    - 同一条记录的所有 chunk 共享前缀,排查方便
    - 重新索引时同样的 chunk_idx 会得到同样的 id,Chroma 自然 upsert
    """
    return f"rec-{int(record_id)}-c{int(idx)}"


# ============================================================
# 对外接口
# ============================================================

def index_record(user_id: int, record: dict[str, Any]) -> int:
    """为一条医疗记录建立(或更新)向量索引。

    流程:
    1. 先按 record_id 删除老 chunk(防止反复编辑后留下脏数据)
    2. 拼接全文 → 切分 → embed 入库
    3. 返回写入的 chunk 数(便于日志/UI 展示)
    """
    record_id = record.get("id")
    if record_id is None:
        logger.warning("index_record skipped: record has no id")
        return 0

    full_text = _build_full_text(record)
    if not full_text.strip():
        logger.info("record %s has no indexable content, skip", record_id)
        # 仍然要清掉旧的(原文可能被改空)
        vector_store.delete_by_record_id(user_id, int(record_id))
        return 0

    chunks = _split(full_text)
    if not chunks:
        return 0

    # 先删后写,等价于 upsert,避免"原文从 500 字改成 200 字"后残留旧 chunk
    vector_store.delete_by_record_id(user_id, int(record_id))

    metadatas = []
    ids = []
    for i, _chunk in enumerate(chunks):
        metadatas.append(
            {
                "user_id": int(user_id),
                "record_id": int(record_id),
                "title": record.get("title") or "",
                "record_type": record.get("record_type") or "",
                "record_date": record.get("record_date") or "",
                "risk_level": record.get("risk_level") or "",
                "chunk_index": i,
                "chunk_total": len(chunks),
            }
        )
        ids.append(_chunk_id(record_id, i))

    vector_store.add_chunks(user_id, texts=chunks, metadatas=metadatas, ids=ids)
    logger.info(
        "indexed record %s for user=%d into %d chunks",
        record_id, user_id, len(chunks),
    )
    return len(chunks)


def remove_record(user_id: int, record_id: int) -> None:
    """删除某条记录对应的所有 chunk(在 delete_record 后调用)。"""
    vector_store.delete_by_record_id(user_id, int(record_id))


def reindex_all(user_id: int, records: list[dict[str, Any]]) -> dict[str, int]:
    """全量重建指定用户的医疗记录索引。

    用于"重建索引"按钮,或者第一次启用 RAG 时把存量记录补进向量库。
    """
    vector_store.reset_collection(user_id)
    total_chunks = 0
    indexed = 0
    skipped = 0
    for record in records:
        added = index_record(user_id, record)
        if added > 0:
            indexed += 1
            total_chunks += added
        else:
            skipped += 1
    logger.info(
        "reindex_all done for user=%d: %d records indexed (%d chunks), %d skipped",
        user_id, indexed, total_chunks, skipped,
    )
    return {
        "records_indexed": indexed,
        "records_skipped": skipped,
        "chunks_total": total_chunks,
    }