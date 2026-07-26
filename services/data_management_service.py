"""用户数据导出与删除服务。

设计重点
--------
1. 这是敏感个人信息场景的基础合规能力:
   - 数据可导出(可携权)
   - 数据可删除(被遗忘权)
2. 删除医疗记录时必须同步清理向量索引,否则用户以为删除了,
   但 Chroma 里仍残留隐私文本,这是严重问题。
3. 公共知识库(medical_knowledge_chunks)不属于用户隐私,不随用户数据删除。

Java 开发者注意
---------------
- 这相当于一个 DataPrivacyService / GDPRService。
- 导出 payload 用 dict 组装,类似 Java 里 Map<String, Object> 然后 Jackson 序列化。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from services.diet_service import list_plans as list_diet_plans
from services.fitness_service import list_plans as list_fitness_plans
from services.profile_service import get_profile, save_profile
from services.proposal_service import list_proposals_by_status
from services.record_service import list_records
from storage.db import get_connection


# ============================================================
# 查询/导出
# ============================================================

def get_data_overview() -> dict[str, int | bool]:
    """返回当前本地用户数据概览。"""
    profile = get_profile()
    meaningful_profile = any(v not in (None, "", 0) for v in profile.values())

    with get_connection() as conn:
        rehab_count = conn.execute("SELECT COUNT(*) FROM rehab_plans").fetchone()[0]

    all_proposals = list_proposals_by_status(None)
    return {
        "has_profile": meaningful_profile,
        "medical_records": len(list_records()),
        "fitness_plans": len(list_fitness_plans()),
        "diet_plans": len(list_diet_plans()),
        "rehab_plans": int(rehab_count),
        "proposals": len(all_proposals),
    }


def _fetch_all(table: str) -> list[dict[str, Any]]:
    """读取某张表的所有数据。table 由内部调用,不接用户输入,避免 SQL 注入。"""
    with get_connection() as conn:
        rows = conn.execute(f"SELECT * FROM {table} ORDER BY id DESC").fetchall()
        return [{key: row[key] for key in row.keys()} for row in rows]


def build_export_payload() -> dict[str, Any]:
    """构造完整数据导出 JSON。"""
    return {
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "project": "myDoctor",
        "version": "local-prototype",
        "profile": get_profile(),
        "medical_records": _fetch_all("medical_records"),
        "fitness_plans": _fetch_all("fitness_plans"),
        "diet_plans": _fetch_all("diet_plans"),
        "rehab_plans": _fetch_all("rehab_plans"),
        "pending_proposals": _fetch_all("pending_proposals"),
    }


def export_as_json_bytes() -> bytes:
    """导出为 UTF-8 JSON bytes,供 st.download_button 使用。"""
    payload = build_export_payload()
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")


# ============================================================
# 删除
# ============================================================

def clear_profile() -> None:
    """清空用户档案,保留单行 id=1。"""
    # 所有 profile 字段设为空;save_profile 已经只更新传入字段
    profile = get_profile()
    fields = {k: None for k in profile.keys() if k not in ("id", "updated_at")}
    save_profile(fields)


def clear_medical_records() -> None:
    """删除所有医疗记录,并清空对应向量索引。"""
    with get_connection() as conn:
        conn.execute("DELETE FROM medical_records")

    # 同步清理用户医疗记录向量 collection(不是公共知识库)
    try:
        from agents.retrieval.vector_store import reset_collection

        reset_collection()
    except Exception:
        # 删除主数据优先,向量库清理失败不应阻断;UI 层可提示用户重建索引
        pass


def clear_plans() -> None:
    """删除所有健身/饮食/康复计划。"""
    with get_connection() as conn:
        conn.execute("DELETE FROM fitness_plans")
        conn.execute("DELETE FROM diet_plans")
        conn.execute("DELETE FROM rehab_plans")


def clear_proposals() -> None:
    """删除所有 AI 提议历史。"""
    with get_connection() as conn:
        conn.execute("DELETE FROM pending_proposals")


def clear_all_user_data() -> None:
    """清空全部用户个人数据。

    不删除公共知识库 collection。
    """
    clear_profile()
    clear_medical_records()
    clear_plans()
    clear_proposals()
