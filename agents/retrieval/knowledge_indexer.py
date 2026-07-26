"""权威知识库索引器。

当前支持:
- 食物成分表示例 CSV
- nutrition/ 和 rehab/ 下的 Markdown 知识包(frontmatter + 正文)

设计重点
--------
1. 权威知识库和用户私有医疗记录分开 collection,避免权限/语义混淆。
2. CSV 行转自然语言文本 + metadata,适合精确营养查询。
3. Markdown frontmatter 提供 domain/source/authority 等 metadata,正文按段落切分。
"""

from __future__ import annotations

import csv
import logging
from pathlib import Path
from typing import Any

from agents.retrieval import vector_store

logger = logging.getLogger(__name__)

KNOWLEDGE_ROOT = Path("data/knowledge_sources")
FOOD_CSV_PATH = KNOWLEDGE_ROOT / "food_composition_sample.csv"


def _safe_float(value: str | None) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except ValueError:
        return None


# ============================================================
# CSV:食物成分表
# ============================================================

def load_food_rows(path: Path = FOOD_CSV_PATH) -> list[dict[str, Any]]:
    """读取食物成分表 CSV。

    兼容旧路径 data/knowledge_sources/food_composition_sample.csv。
    后续如果迁移到 nutrition/food_composition_sample.csv,也可以扩展这里。
    """
    if not path.exists():
        alt = KNOWLEDGE_ROOT / "nutrition" / "food_composition_sample.csv"
        path = alt if alt.exists() else path
    if not path.exists():
        logger.warning("food composition csv not found: %s", path)
        return []

    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if not row.get("food_name"):
                continue
            rows.append(row)
    return rows


def find_food_by_name(food_name: str) -> list[dict[str, Any]]:
    """按食物名做本地精确/包含查询。"""
    keyword = (food_name or "").strip()
    if not keyword:
        return []
    rows = load_food_rows()
    return [r for r in rows if keyword in r.get("food_name", "")]


def _row_to_text(row: dict[str, Any]) -> str:
    food = row.get("food_name", "")
    category = row.get("category", "")
    notes = row.get("notes", "")
    return (
        f"{food}({category})的营养成分,按每100克可食部计:"
        f"能量{row.get('energy_kcal','')}千卡,"
        f"蛋白质{row.get('protein_g','')}克,"
        f"脂肪{row.get('fat_g','')}克,"
        f"碳水化合物{row.get('carb_g','')}克,"
        f"膳食纤维{row.get('fiber_g','')}克,"
        f"钠{row.get('sodium_mg','')}毫克。"
        f"备注:{notes}。"
        f"数据来源:食物成分表示例数据。"
    )


def _row_to_metadata(row: dict[str, Any], idx: int) -> dict[str, Any]:
    return {
        "domain": "nutrition",
        "source": "food_composition_table_sample",
        "source_authority": "reference_sample",
        "chunk_type": "structured_food_row",
        "row_index": idx,
        "food_name": row.get("food_name", ""),
        "category": row.get("category", ""),
        "energy_kcal": _safe_float(row.get("energy_kcal")) or 0.0,
        "protein_g": _safe_float(row.get("protein_g")) or 0.0,
        "fat_g": _safe_float(row.get("fat_g")) or 0.0,
        "carb_g": _safe_float(row.get("carb_g")) or 0.0,
        "fiber_g": _safe_float(row.get("fiber_g")) or 0.0,
        "sodium_mg": _safe_float(row.get("sodium_mg")) or 0.0,
    }


def _knowledge_id(idx: int, food_name: str) -> str:
    clean = "".join(ch for ch in food_name if ch.isalnum()) or str(idx)
    return f"food-{idx}-{clean}"


def _build_food_chunks() -> tuple[list[str], list[dict[str, Any]], list[str]]:
    rows = load_food_rows()
    texts: list[str] = []
    metadatas: list[dict[str, Any]] = []
    ids: list[str] = []
    for idx, row in enumerate(rows):
        texts.append(_row_to_text(row))
        metadatas.append(_row_to_metadata(row, idx))
        ids.append(_knowledge_id(idx, row.get("food_name", "")))
    return texts, metadatas, ids


# ============================================================
# Markdown 知识包:frontmatter + 正文
# ============================================================

def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """解析极简 YAML frontmatter。

    只支持 key: value,够当前知识包使用;不引入 PyYAML 依赖。
    """
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    raw = text[3:end].strip()
    body = text[end + len("\n---"):].strip()
    meta: dict[str, str] = {}
    for line in raw.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        meta[key.strip()] = value.strip().strip('"').strip("'")
    return meta, body


def _split_markdown(body: str) -> list[str]:
    """按 Markdown 二级标题粗切分;每段太长时再简单滑窗。"""
    sections: list[str] = []
    current: list[str] = []
    for line in body.splitlines():
        if line.startswith("## ") and current:
            sections.append("\n".join(current).strip())
            current = [line]
        else:
            current.append(line)
    if current:
        sections.append("\n".join(current).strip())

    chunks: list[str] = []
    for sec in sections:
        sec = sec.strip()
        if not sec:
            continue
        if len(sec) <= 900:
            chunks.append(sec)
        else:
            # 简单字符滑窗,避免大段超过 embedding 舒适长度
            step = 700
            overlap = 100
            start = 0
            while start < len(sec):
                chunks.append(sec[start:start + step])
                start += step - overlap
    return chunks


def _build_markdown_chunks() -> tuple[list[str], list[dict[str, Any]], list[str]]:
    texts: list[str] = []
    metadatas: list[dict[str, Any]] = []
    ids: list[str] = []

    md_files = sorted(KNOWLEDGE_ROOT.glob("**/*.md"))
    for file_idx, path in enumerate(md_files):
        raw = path.read_text(encoding="utf-8")
        meta, body = _parse_frontmatter(raw)
        chunks = _split_markdown(body)
        for chunk_idx, chunk in enumerate(chunks):
            domain = meta.get("domain") or path.parent.name
            source = meta.get("source") or path.stem
            text = (
                f"来源:{source}; 领域:{domain}; 权威类型:{meta.get('authority','unknown')};\n"
                f"{chunk}"
            )
            texts.append(text)
            metadatas.append({
                "domain": domain,
                "source": source,
                "source_authority": meta.get("authority", "unknown"),
                "language": meta.get("language", "unknown"),
                "source_url": meta.get("source_url", ""),
                "copyright_note": meta.get("copyright_note", ""),
                "condition": meta.get("condition", ""),
                "body_part": meta.get("body_part", ""),
                "chunk_type": "markdown_section",
                "file_path": str(path).replace("\\", "/"),
                "chunk_index": chunk_idx,
                "chunk_total": len(chunks),
            })
            ids.append(f"md-{file_idx}-{path.stem}-{chunk_idx}")
    return texts, metadatas, ids


# ============================================================
# 对外接口
# ============================================================

def reindex_food_composition() -> dict[str, int]:
    """仅重建食物成分表知识库索引。"""
    vector_store.reset_knowledge_collection()
    texts, metadatas, ids = _build_food_chunks()
    vector_store.add_knowledge_chunks(texts=texts, metadatas=metadatas, ids=ids)
    logger.info("food knowledge indexed: %d rows", len(texts))
    return {"food_rows_indexed": len(texts), "chunks_total": len(texts)}


def reindex_all_knowledge() -> dict[str, int]:
    """重建所有权威知识库索引(CSV + Markdown)。"""
    vector_store.reset_knowledge_collection()

    food_texts, food_meta, food_ids = _build_food_chunks()
    md_texts, md_meta, md_ids = _build_markdown_chunks()

    texts = food_texts + md_texts
    metadatas = food_meta + md_meta
    ids = food_ids + md_ids

    vector_store.add_knowledge_chunks(texts=texts, metadatas=metadatas, ids=ids)
    logger.info(
        "all knowledge indexed: food=%d, markdown=%d, total=%d",
        len(food_texts), len(md_texts), len(texts),
    )
    return {
        "food_rows_indexed": len(food_texts),
        "markdown_chunks_indexed": len(md_texts),
        "chunks_total": len(texts),
    }


def search_knowledge(query: str, k: int = 4, domain: str | None = None) -> list[dict[str, Any]]:
    """语义检索权威知识库,返回简化 dict。"""
    # 当前 Chroma wrapper 这里先不加 where filter,避免不同版本兼容问题;
    # 先检索更多再在 Python 侧过滤 domain。
    raw_k = k * 3 if domain else k
    results = vector_store.knowledge_similarity_search_with_score(query=query, k=raw_k)
    simplified: list[dict[str, Any]] = []
    for doc, score in results:
        meta = doc.metadata or {}
        if domain and meta.get("domain") != domain:
            continue
        simplified.append({
            "content": doc.page_content,
            "score": float(score),
            "domain": meta.get("domain"),
            "source": meta.get("source"),
            "source_authority": meta.get("source_authority"),
            "source_url": meta.get("source_url"),
            "food_name": meta.get("food_name"),
            "category": meta.get("category"),
            "energy_kcal": meta.get("energy_kcal"),
            "protein_g": meta.get("protein_g"),
            "fat_g": meta.get("fat_g"),
            "carb_g": meta.get("carb_g"),
            "fiber_g": meta.get("fiber_g"),
            "sodium_mg": meta.get("sodium_mg"),
            "condition": meta.get("condition"),
            "body_part": meta.get("body_part"),
            "chunk_type": meta.get("chunk_type"),
        })
        if len(simplified) >= k:
            break
    return simplified
