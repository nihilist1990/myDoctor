"""用户数据导出与删除服务。

设计重点
--------
1. 这是敏感个人信息场景的基础合规能力:
   - 数据可导出(可携权)
   - 数据可删除(被遗忘权)
2. 删除医疗记录时必须同步清理向量索引,否则用户以为删除了,
   但 Chroma 里仍残留隐私文本,这是严重问题。
3. 公共知识库(medical_knowledge_chunks)不属于用户隐私,不随用户数据删除。

多用户约定
----------
- 所有 ``_fetch_all(table, user_id)`` / 概览 / 导出 / 清除 都带 user_id
  并加 ``WHERE user_id=?``(E14)。
- 每个 user_id 独立一份 Chroma medical_records collection,清除时按 uid
  drop 自己那份(走 chromadb 原生 client,不需要 embedding),不动其他人的。

Java 开发者注意
---------------
- 这相当于一个 DataPrivacyService / GDPRService。
- 导出 payload 用 dict 组装,类似 Java 里 Map<String, Object> 然后 Jackson 序列化。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

from services.diet_service import list_plans as list_diet_plans
from services.fitness_service import list_plans as list_fitness_plans
from services.profile_service import get_profile, save_profile
from services.proposal_service import list_proposals_by_status
from services.record_service import list_records
from storage.db import get_connection

logger = logging.getLogger(__name__)


# ============================================================
# 查询/导出
# ============================================================

def get_data_overview(user_id: int) -> dict[str, int | bool]:
    """返回当前本地用户数据概览。"""
    profile = get_profile(user_id)
    meaningful_profile = any(
        v not in (None, "", 0)
        for k, v in profile.items()
        if k not in ("id", "user_id", "updated_at")
    )

    with get_connection() as conn:
        rehab_count = conn.execute(
            "SELECT COUNT(*) FROM rehab_plans WHERE user_id = ?", (user_id,)
        ).fetchone()[0]
        posture_assessment_count = conn.execute(
            "SELECT COUNT(*) FROM posture_assessments WHERE user_id = ?", (user_id,)
        ).fetchone()[0]

    all_proposals = list_proposals_by_status(user_id, None)
    return {
        "has_profile": meaningful_profile,
        "medical_records": len(list_records(user_id)),
        "fitness_plans": len(list_fitness_plans(user_id)),
        "diet_plans": len(list_diet_plans(user_id)),
        "rehab_plans": int(rehab_count),
        "posture_assessments": int(posture_assessment_count),
        "proposals": len(all_proposals),
    }


# 允许 _fetch_all 使用的表白名单;table 参数由本模块内部调用,
# 不接用户输入,但仍做白名单校验避免未来误用导致 SQL 注入。
_ALLOWED_TABLES = frozenset({
    "medical_records", "fitness_plans", "diet_plans", "rehab_plans",
    "posture_plans", "posture_assessments", "pending_proposals",
    "rehab_plan_feedback", "plan_tasks",
})


def _fetch_all(table: str, user_id: int) -> list[dict[str, Any]]:
    """读取某张表中属于给定 user_id 的所有数据。"""
    if table not in _ALLOWED_TABLES:
        raise ValueError(f"_fetch_all: 不允许访问表 {table!r}")
    with get_connection() as conn:
        rows = conn.execute(
            f"SELECT * FROM {table} WHERE user_id = ? ORDER BY id DESC",
            (user_id,),
        ).fetchall()
        return [{key: row[key] for key in row.keys()} for row in rows]


def build_export_payload(user_id: int) -> dict[str, Any]:
    """构造完整数据导出 JSON。"""
    return {
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "project": "myDoctor",
        "version": "local-prototype",
        "user_id": user_id,
        "profile": get_profile(user_id),
        "medical_records": _fetch_all("medical_records", user_id),
        "fitness_plans": _fetch_all("fitness_plans", user_id),
        "diet_plans": _fetch_all("diet_plans", user_id),
        "rehab_plans": _fetch_all("rehab_plans", user_id),
        "posture_plans": _fetch_all("posture_plans", user_id),
        "posture_assessments": _fetch_all("posture_assessments", user_id),
        "pending_proposals": _fetch_all("pending_proposals", user_id),
        "rehab_plan_feedback": _fetch_all("rehab_plan_feedback", user_id),
        "plan_tasks": _fetch_all("plan_tasks", user_id),
    }


def export_as_json_bytes(user_id: int) -> bytes:
    """导出为 UTF-8 JSON bytes,供 st.download_button 使用。"""
    payload = build_export_payload(user_id)
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")


# ============================================================
# 删除
# ============================================================

def clear_profile(user_id: int) -> None:
    """清空当前用户的档案字段,保留 user_profiles 那一行(便于后续再填)。"""
    profile = get_profile(user_id)
    fields = {
        k: None
        for k in profile.keys()
        if k not in ("id", "user_id", "updated_at")
    }
    save_profile(user_id, fields)


def clear_medical_records(user_id: int) -> None:
    """删除当前用户的所有医疗记录,并清空对应向量索引。"""
    with get_connection() as conn:
        conn.execute("DELETE FROM medical_records WHERE user_id = ?", (user_id,))

    # 同步清理当前用户的医疗记录向量 collection(不是公共知识库)。
    # reset 走 chromadb 原生 client,不需要 embedding 配置,
    # 因此"清空过 API key 后删数据"也能把隐私向量清干净。
    try:
        from agents.retrieval.vector_store import reset_collection

        reset_collection(user_id)
    except Exception:  # noqa: BLE001
        # 主数据已删,不能因向量库异常阻断删除流程;但必须留痕,
        # 不能静默 pass——否则用户以为删干净了实际还有隐私残留。
        logger.exception(
            "reset vector collection failed after clearing medical records: "
            "user=%d,向量库可能有残留,需排查后手动重建索引",
            user_id,
        )


def clear_plan_tasks(user_id: int) -> None:
    """删除当前用户的计划生成任务记录(含待确认/历史)。"""
    with get_connection() as conn:
        conn.execute("DELETE FROM plan_tasks WHERE user_id = ?", (user_id,))


def clear_plans(user_id: int) -> None:
    """删除当前用户的所有健身/饮食/康复/体态计划。"""
    with get_connection() as conn:
        conn.execute("DELETE FROM fitness_plans WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM diet_plans WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM rehab_plans WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM posture_plans WHERE user_id = ?", (user_id,))
        conn.execute(
            "DELETE FROM rehab_plan_feedback WHERE user_id = ?", (user_id,)
        )
    clear_plan_tasks(user_id)


def clear_proposals(user_id: int) -> None:
    """删除当前用户的所有 AI 提议历史。"""
    with get_connection() as conn:
        conn.execute(
            "DELETE FROM pending_proposals WHERE user_id = ?", (user_id,)
        )


def clear_posture_assessments(user_id: int) -> None:
    """删除当前用户的所有体态照片评估记录。

    评估不进向量库(只存结构化文本),所以这里删表即可,无需清理 chroma。
    原图从不落盘,不存在图片残留。
    """
    with get_connection() as conn:
        conn.execute(
            "DELETE FROM posture_assessments WHERE user_id = ?", (user_id,)
        )


def clear_all_user_data(user_id: int) -> None:
    """清空当前用户的全部个人数据。

    不删除公共知识库 collection。
    """
    clear_profile(user_id)
    clear_medical_records(user_id)
    clear_plans(user_id)
    clear_proposals(user_id)
    clear_posture_assessments(user_id)
