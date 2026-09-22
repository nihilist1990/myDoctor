"""第 6 段:把已批准的知识条目向量化,写入 ``medical_knowledge_chunks``。

数据流(规划文档 §4 的最后一段)::

    approved + not_indexed/stale  ← store.iter_indexable_items() 唯一消费入口
      → normalize.py 提取文本单元
      → chunking.py 按 chunk_type 切 chunk(唯一切分事实来源)
      → 稳定 id + 标量 metadata 投影
      → 按 item_id **先删旧向量(原生 client,不要 embedding)**再写新
      → store.mark_indexed 回写状态

关键约定
--------
1. **删除不依赖 embedding**(CLAUDE.md 硬约定):条目下架/被拒绝后清向量走
   chromadb 原生 client 按 ``item_id`` 元数据删;每次写入也"先删后写",
   保证重新索引后不残留旧 chunk。
2. **稳定 id**:``cur-{item_id}-{chunk_idx:04d}``,与主应用内置知识的
   ``food-*`` / ``md-*`` id 前缀错开,同库共存、互不删除(孤儿回收只认
   带 ``item_id`` 元数据的采集条目 chunk)。
3. **失败条目留在 not_indexed/stale**,不标 indexed,下次 ``index`` 可重试;
   扫描版 PDF 等:class:`ExtractionEmptyError` 与其他异常分开统计。
4. 重依赖(chromadb / langchain / embedding)全部延迟 import,保持采集
   模块的 fetch/import/approve 和它们的离线测试不被重依赖污染。

Java 开发者注意:这一层相当于一个批量同步 Job(JPA ``saveAll`` 的近亲),
只是目的地是向量库;run 一次是声明式的"让向量库 == 已批准集合"。
"""

from __future__ import annotations

import logging
import os
from typing import Any

# 批处理命令不挂 LangSmith:弱网下 trace 后台上报会让 LangChain 调用链挂起
# (见 2026-09-18 server 化踩坑记录)。必须在 import langchain 之前设置。
os.environ.setdefault("LANGCHAIN_TRACING_V2", "false")
os.environ.setdefault("LANGCHAIN_DISABLED", "true")

from tools.knowledge_curation import store  # noqa: E402
from tools.knowledge_curation.models import REVIEW_APPROVED  # noqa: E402
from tools.knowledge_curation.normalize import (  # noqa: E402
    ExtractionEmptyError,
    chunk_units,
    read_units,
)

logger = logging.getLogger(__name__)

# 采集条目 chunk 的 id 前缀(与内置 food-/md- 知识错开)
ID_PREFIX = "cur"


# ============================================================
# 文本 / metadata / id 构造
# ============================================================

def _source_url(item: dict[str, Any]) -> str:
    snap = item.get("source_snapshot", {})
    return snap.get("final_url") or snap.get("origin_url") or snap.get("requested_url") or ""


def _review(item: dict[str, Any], key: str) -> str:
    return str(item.get("review", {}).get(key, "") or "")


def build_chunks_for_item(item: dict[str, Any]) -> list[dict[str, Any]]:
    """单条目:raw → 单元 → chunks → (id, text, metadata) 列表。"""
    chunk_type = _review(item, "chunk_type") or "guideline_section"
    units = read_units(item)
    pieces = chunk_units(units, chunk_type)

    review = item.get("review", {})
    attribution = _review(item, "attribution")
    domain = _review(item, "domain")
    title = item.get("extract", {}).get("title", "")

    header_bits = [f"来源:{attribution}" if attribution else "",
                   f"领域:{domain}" if domain else ""]
    if title:
        header_bits.append(f"标题:{title}")
    header = ";".join(b for b in header_bits if b)

    item_id = item["item_id"]
    total = len(pieces)
    built: list[dict[str, Any]] = []
    for idx, piece in enumerate(pieces):
        meta: dict[str, Any] = {
            "item_id": item_id,
            "origin": "curated",
            "source_id": item.get("source_id", ""),
            "source_url": _source_url(item),
            # 与内置知识 schema 对齐:search_knowledge() 返回 dict 会读
            # source/source_authority,采集条目此前缺这两个键。
            "source": str(review.get("attribution", "") or ""),
            "source_authority": str(review.get("authority_tier", "") or ""),
            "attribution": str(review.get("attribution", "") or ""),
            "domain": str(review.get("domain", "") or ""),
            "authority_tier": str(review.get("authority_tier", "") or ""),
            "license": str(review.get("license", "") or ""),
            "language": str(review.get("language", "") or "zh"),
            "condition": str(review.get("condition", "") or ""),
            "edition": str(review.get("edition", "") or ""),
            "chunk_type": chunk_type,
            "title": str(item.get("extract", {}).get("title", "") or ""),
            "reviewed_by": str(review.get("reviewed_by", "") or ""),
            "raw_sha256": item.get("raw", {}).get("sha256", ""),
            "chunk_index": idx,
            "chunk_total": total,
        }
        # 再兜一层:None 值不允许进 Chroma metadata
        meta = {k: v for k, v in meta.items() if v is not None}
        text = f"{header}\n{piece}" if header else piece
        built.append({
            "id": f"{ID_PREFIX}-{item_id}-{idx:04d}",
            "text": text,
            "metadata": meta,
        })
    return built


# ============================================================
# Chroma 后端(延迟重依赖,测试 monkeypatch get_backend 替换假后端)
# ============================================================

class ChromaKnowledgeBackend:
    """真实向量库后端:写走 LangChain(要 embedding),删/枚举走原生 client。"""

    def __init__(self) -> None:
        from config.settings import is_embedding_available

        if not is_embedding_available():
            raise RuntimeError(
                "Embedding 未配置:采集向量化需要可用的 embedding"
                "(.env 的 EMBEDDING_PROVIDER,本机当前约定 Ollama bge-m3)。"
            )
        # 仅 import 不预热:首次写入时才真正构造 client/embedding
        from retrieval import vector_store

        self._vector_store = vector_store

    def replace_item(
        self,
        item_id: str,
        texts: list[str],
        metadatas: list[dict[str, Any]],
        ids: list[str],
    ) -> None:
        """先按 item_id 删净旧 chunk(stale 重建/分片数变化都不残留),再写新的。"""
        self._vector_store.delete_knowledge_by_item_id(item_id)
        self._vector_store.add_knowledge_chunks(
            texts=texts, metadatas=metadatas, ids=ids
        )

    def delete_item(self, item_id: str) -> int:
        return self._vector_store.delete_knowledge_by_item_id(item_id)

    def indexed_item_ids(self) -> set[str]:
        return self._vector_store.list_knowledge_curated_item_ids()


def get_backend() -> ChromaKnowledgeBackend:
    """工厂;测试 monkeypatch 这个函数注入假后端(完全不碰 chromadb)。"""
    return ChromaKnowledgeBackend()


# ============================================================
# 不依赖 embedding / backend 的下架与回收(CLI reject/reopen/reap 用)
# ============================================================

def delete_item_vectors(item_id: str) -> int:
    """立即删除单条目全部向量,走原生 client,不构造 backend、不要 embedding。

    reject/reopen 后调用(CLAUDE.md"删除不依赖 embedding"):条目状态已
    变更,向量必须同步下架,不能等下次 run_index 顺便回收。返回删除的
    chunk 数(0 = 本来就没有,天然幂等);删除失败直接上抛。
    """
    from retrieval import vector_store

    return vector_store.delete_knowledge_by_item_id(item_id)


def reap_orphans() -> dict[str, Any]:
    """纯原生 client 回收"向量库里有、但已不在 approved 集合"的孤儿条目。

    与 ``run_index`` 末尾的回收同款逻辑,但独立可用:embedding 没配置、
    backend 构造不出来时照样能跑。返回 ``{"reaped": [...], "errors": [...]}``。
    """
    from retrieval import vector_store

    approved_ids = {
        it["item_id"] for it in store.query_items(review_status=REVIEW_APPROVED)
    }
    try:
        indexed_ids = vector_store.list_knowledge_curated_item_ids()
    except Exception as exc:  # noqa: BLE001 — 枚举失败以 error 形式上抛
        return {
            "reaped": [],
            "errors": [{
                "item_id": "", "code": "reap_enumerate_failed", "message": str(exc),
            }],
        }

    result: dict[str, Any] = {"reaped": [], "errors": []}
    for orphan_id in sorted(indexed_ids - approved_ids):
        try:
            vector_store.delete_knowledge_by_item_id(orphan_id)
            result["reaped"].append(orphan_id)
        except Exception as exc:  # noqa: BLE001
            logger.exception("孤儿向量删除失败:%s", orphan_id)
            result["errors"].append({
                "item_id": orphan_id, "code": "reap_failed", "message": str(exc),
            })
    return result


# ============================================================
# 批量同步:让向量库与"已批准集合"对齐
# ============================================================

def run_index(
    *,
    source_id: str | None = None,
    limit: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """索引所有 approved + not_indexed/stale 条目,并回收失去批准的孤儿向量。

    返回报告 dict::

        {
          "dry_run": bool, "processed": int, "chunks_added": int,
          "indexed": [{item_id, source_id, chunks}],
          "planned": [...],          # dry_run
          "errors": [{item_id, code, message}],
          "reaped": [item_id, ...],
        }
    """
    items = store.iter_indexable_items()
    if source_id:
        items = [it for it in items if it.get("source_id") == source_id]
    if limit is not None:
        items = items[:limit]

    report: dict[str, Any] = {
        "dry_run": dry_run,
        "processed": len(items),
        "chunks_added": 0,
        "indexed": [],
        "planned": [],
        "errors": [],
        "reaped": [],
    }

    # backend 构造失败(embedding 未配置/chroma 连不上)不再让整个 run 崩:
    # 写入会全部失败,但下面的孤儿回收走原生 client 仍必须执行(P1 修复)。
    backend = None
    backend_error = ""
    if not dry_run:
        try:
            backend = get_backend()
        except Exception as exc:  # noqa: BLE001
            logger.warning("index backend unavailable, writes will be skipped: %s", exc)
            backend_error = str(exc)

    for item in items:
        item_id = item["item_id"]
        if backend is None and not dry_run:
            # 不做无谓的切分计算;条目留在 not_indexed/stale,修好配置后重跑
            report["errors"].append({
                "item_id": item_id,
                "source_id": item.get("source_id", ""),
                "code": "embedding_unavailable",
                "message": f"向量化后端不可用,跳过写入:{backend_error}",
            })
            continue
        try:
            built = build_chunks_for_item(item)
            if not built:
                # 正常走不到(normalize 已对空文本抛错),留一道防御
                report["errors"].append({
                    "item_id": item_id,
                    "source_id": item.get("source_id", ""),
                    "code": "empty_chunks",
                    "message": "切分后没有任何 chunk",
                })
                continue

            if dry_run:
                report["planned"].append({
                    "item_id": item_id,
                    "source_id": item.get("source_id", ""),
                    "chunks": len(built),
                })
                continue

            backend.replace_item(  # type: ignore[union-attr]
                item_id,
                texts=[b["text"] for b in built],
                metadatas=[b["metadata"] for b in built],
                ids=[b["id"] for b in built],
            )
            store.mark_indexed(item_id)
            report["chunks_added"] += len(built)
            report["indexed"].append({
                "item_id": item_id,
                "source_id": item.get("source_id", ""),
                "chunks": len(built),
            })
        except ExtractionEmptyError as exc:
            # 扫描件/空壳页:显式失败,条目留在 not_indexed 等人工处理
            logger.warning("条目 %s 文本提取失败:%s", item_id, exc)
            report["errors"].append({
                "item_id": item_id,
                "source_id": item.get("source_id", ""),
                "code": "extraction_empty",
                "message": str(exc),
            })
        except Exception as exc:  # noqa: BLE001 — 单条失败不拖垮整批
            logger.exception("条目 %s 索引失败", item_id)
            report["errors"].append({
                "item_id": item_id,
                "source_id": item.get("source_id", ""),
                "code": "failed",
                "message": str(exc),
            })

    # 孤儿回收:向量库里有、但条目已不在 approved(被拒/撤回)——删除不依赖 embedding
    if not dry_run and backend is None:
        # backend 不可用:纯原生 client 回收(P1:embedding 关了也必须删得掉)
        native = reap_orphans()
        report["reaped"].extend(native["reaped"])
        report["errors"].extend(native["errors"])
    elif not dry_run:
        approved_ids = {
            it["item_id"] for it in store.query_items(review_status=REVIEW_APPROVED)
        }
        try:
            orphans = sorted(backend.indexed_item_ids() - approved_ids)  # type: ignore[union-attr]
        except Exception as exc:  # noqa: BLE001 — 枚举失败不应抹掉已成功的索引结果
            logger.warning("枚举孤儿向量失败,跳过回收:%s", exc)
            orphans = []
        for orphan_id in orphans:
            try:
                backend.delete_item(orphan_id)  # type: ignore[union-attr]
                report["reaped"].append(orphan_id)
            except Exception as exc:  # noqa: BLE001
                logger.exception("孤儿向量删除失败:%s", orphan_id)
                report["errors"].append({
                    "item_id": orphan_id, "source_id": "",
                    "code": "reap_failed", "message": str(exc),
                })

    return report
