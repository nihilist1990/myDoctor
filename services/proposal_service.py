"""AI 提议(写操作)服务层。

设计重点
--------
1. AI 的所有写操作必须先经过"提议 → 用户确认"两步,
   不允许 Agent 工具直接写数据库,这是医疗场景的安全红线。
2. 字段白名单严格限定:只允许更新对个性化有意义、且不涉及身份/审计的字段。
3. 提议持久化到 pending_proposals 表,便于审计和延迟确认。
4. 应用提议时支持两种合并策略:append(追加)和 overwrite(覆盖)。
   AI 默认走 append,UI 上用户可显式选 overwrite。

多用户约定
----------
- 每个函数首参 ``user_id: int``。
- 所有 SQL 带 ``AND user_id = ?``。
- IDOR:``get_proposal`` / ``accept_proposal`` / ``reject_proposal`` /
  ``restore_proposal`` 遇到"不存在或跨用户"时返回相同 error
  ``"提议 #X 不存在或无权访问"``,不泄漏是哪种情况(Q12)。

Java 开发者注意
---------------
- 这层等价于 Java 里的"业务校验 + 审计" Service,
  关键是把"权限决策点"从 LLM 手里剥离出来。
- ALLOWED_FIELDS 类似 Spring Security 的字段级 ACL。
"""

from __future__ import annotations

import logging
from typing import Any

from services.profile_service import PROFILE_FIELDS, get_profile, save_profile
from storage.db import get_connection, row_to_dict

logger = logging.getLogger(__name__)


# AI 允许提议修改的字段白名单(用户档案中那些"可增量、对个性化有意义"的字段)
ALLOWED_PROFILE_FIELDS: set[str] = {
    "chronic_conditions",
    "allergies",
    "current_medications",
    "surgery_history",
    "family_history",
    "contraindications",
    "fitness_goal",
    "training_level",
    "available_equipment",
    "preferred_exercises",
    "disliked_exercises",
    "injuries",
    "diet_preferences",
    "lifestyle_notes",
    "response_preference",
}

# 字段中文标签,UI 展示更友好
FIELD_LABELS: dict[str, str] = {
    "chronic_conditions": "慢性病",
    "allergies": "过敏史",
    "current_medications": "当前用药",
    "surgery_history": "手术史",
    "family_history": "家族病史",
    "contraindications": "禁忌/医生限制",
    "fitness_goal": "健身目标",
    "training_level": "训练水平",
    "available_equipment": "可用器械",
    "preferred_exercises": "喜欢的运动",
    "disliked_exercises": "不喜欢的运动",
    "injuries": "运动伤病/限制",
    "diet_preferences": "饮食偏好",
    "lifestyle_notes": "生活方式备注",
    "response_preference": "AI 回答偏好",
}


def field_label(field: str) -> str:
    """返回字段的中文标签。"""
    return FIELD_LABELS.get(field, field)


def is_field_allowed(field: str) -> bool:
    """字段是否允许 AI 提议修改。"""
    return field in ALLOWED_PROFILE_FIELDS


def _not_found_error(proposal_id: int) -> dict[str, Any]:
    """IDOR-safe 错误:不区分"不存在"和"跨用户"。"""
    return {"ok": False, "error": f"提议 #{proposal_id} 不存在或无权访问"}


# ============================================================
# 提议的创建、查询
# ============================================================

def create_profile_proposal(
    user_id: int, field: str, proposed_value: str, reason: str = ""
) -> dict[str, Any]:
    """创建一条档案更新提议。

    返回 dict 而非 model_id,便于 LLM 看到完整反馈(决定后续怎么说)。
    """
    if not is_field_allowed(field):
        return {
            "ok": False,
            "error": (
                f"字段 '{field}' 不在 AI 可提议修改的白名单内。"
                f"允许的字段: {sorted(ALLOWED_PROFILE_FIELDS)}"
            ),
        }
    if field not in PROFILE_FIELDS:
        return {
            "ok": False,
            "error": f"字段 '{field}' 不存在于档案 schema 中。",
        }

    profile = get_profile(user_id)
    current_value = profile.get(field) or ""

    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO pending_proposals (
                user_id, proposal_type, target_field, current_value,
                proposed_value, reason, status
            ) VALUES (?, 'profile_update', ?, ?, ?, ?, 'pending')
            """,
            (user_id, field, current_value, proposed_value, reason),
        )
        proposal_id = int(cursor.lastrowid)

    return {
        "ok": True,
        "proposal_id": proposal_id,
        "field": field,
        "field_label": field_label(field),
        "current_value": current_value,
        "proposed_value": proposed_value,
        "status": "pending",
        "message": (
            f"已创建提议 #{proposal_id}。请用户在 AI 助手页面顶部的"
            f"'待确认提议'卡片中点击保存或忽略。"
        ),
    }


def list_pending_proposals(user_id: int) -> list[dict[str, Any]]:
    """列出所有 status=pending 的提议(用于 UI 渲染)。"""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM pending_proposals "
            "WHERE user_id = ? AND status='pending' "
            "ORDER BY created_at DESC, id DESC",
            (user_id,),
        ).fetchall()
    return [row_to_dict(row) for row in rows if row]


def list_proposals_by_status(
    user_id: int, status: str | None = None
) -> list[dict[str, Any]]:
    """列出指定状态的提议;status=None 返回全部。

    支持的 status 值:'pending' / 'accepted' / 'rejected' / None(全部)。
    """
    with get_connection() as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM pending_proposals "
                "WHERE user_id = ? AND status = ? "
                "ORDER BY created_at DESC, id DESC",
                (user_id, status),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM pending_proposals WHERE user_id = ? "
                "ORDER BY created_at DESC, id DESC",
                (user_id,),
            ).fetchall()
    return [row_to_dict(row) for row in rows if row]


def count_proposals_by_status(user_id: int) -> dict[str, int]:
    """各状态计数,用于审计页顶部展示。"""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM pending_proposals "
            "WHERE user_id = ? GROUP BY status",
            (user_id,),
        ).fetchall()
    counts = {row["status"]: int(row["cnt"]) for row in rows if row}
    # 保证三种状态都有 key,UI 拿不到时不用判断 None
    for s in ("pending", "accepted", "rejected"):
        counts.setdefault(s, 0)
    return counts


def get_proposal(user_id: int, proposal_id: int) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM pending_proposals WHERE id = ? AND user_id = ?",
            (proposal_id, user_id),
        ).fetchone()
    return row_to_dict(row)


# ============================================================
# 提议的应用与拒绝
# ============================================================

def _merge_value(current: str | None, proposed: str, mode: str) -> str:
    """根据合并策略生成最终要写入档案的值。

    - overwrite: 直接用 proposed
    - append: current 非空时拼接 "; proposed",否则直接 proposed
    """
    current = (current or "").strip()
    proposed = (proposed or "").strip()
    if mode == "overwrite" or not current:
        return proposed
    if proposed in current:
        # 已经包含同样的内容,避免重复追加
        return current
    return f"{current}; {proposed}"


def accept_proposal(
    user_id: int, proposal_id: int, mode: str = "append"
) -> dict[str, Any]:
    """接受提议:把提议值写入档案,并把 proposal 标记为 accepted。

    mode:
    - "append":追加到现有值后面(默认,适合 allergies/injuries 等列表型字段)
    - "overwrite":直接覆盖
    """
    proposal = get_proposal(user_id, proposal_id)
    if not proposal:
        return _not_found_error(proposal_id)
    if proposal["status"] != "pending":
        return {"ok": False, "error": f"提议 #{proposal_id} 已被处理(状态: {proposal['status']})"}

    field = proposal["target_field"]
    if not is_field_allowed(field):
        return {"ok": False, "error": f"字段 '{field}' 不在白名单(可能配置变更)"}

    profile = get_profile(user_id)
    final_value = _merge_value(profile.get(field), proposal["proposed_value"], mode)
    save_profile(user_id, {field: final_value})

    with get_connection() as conn:
        conn.execute(
            "UPDATE pending_proposals SET status='accepted', resolved_at=CURRENT_TIMESTAMP "
            "WHERE id = ? AND user_id = ?",
            (proposal_id, user_id),
        )

    logger.info(
        "proposal %d accepted (user=%d): field=%s mode=%s final_value=%s",
        proposal_id, user_id, field, mode, final_value,
    )
    return {
        "ok": True,
        "proposal_id": proposal_id,
        "field": field,
        "final_value": final_value,
        "mode": mode,
    }


def reject_proposal(user_id: int, proposal_id: int) -> dict[str, Any]:
    proposal = get_proposal(user_id, proposal_id)
    if not proposal:
        return _not_found_error(proposal_id)
    if proposal["status"] != "pending":
        return {"ok": False, "error": f"提议 #{proposal_id} 已被处理"}

    with get_connection() as conn:
        conn.execute(
            "UPDATE pending_proposals SET status='rejected', resolved_at=CURRENT_TIMESTAMP "
            "WHERE id = ? AND user_id = ?",
            (proposal_id, user_id),
        )
    logger.info("proposal %d rejected (user=%d)", proposal_id, user_id)
    return {"ok": True, "proposal_id": proposal_id}


def restore_proposal(user_id: int, proposal_id: int) -> dict[str, Any]:
    """把已处理的提议(accepted/rejected)还原为 pending,重新出现在确认卡片中。

    使用场景
    --------
    用户改主意了:
    - 之前忽略的某条信息,现在想保存
    - 之前接受的某条,想再确认或换合并方式

    注意:对 accepted 提议,这里只是把 proposal 状态改回 pending,
    **不会自动撤销当时已写入档案的值**。如果要撤销,用户应去档案页手动修改。
    """
    proposal = get_proposal(user_id, proposal_id)
    if not proposal:
        return _not_found_error(proposal_id)
    if proposal["status"] == "pending":
        return {"ok": False, "error": "提议已是 pending,无需还原"}

    with get_connection() as conn:
        conn.execute(
            "UPDATE pending_proposals SET status='pending', resolved_at=NULL "
            "WHERE id = ? AND user_id = ?",
            (proposal_id, user_id),
        )
    logger.info(
        "proposal %d restored from %s to pending (user=%d)",
        proposal_id, proposal["status"], user_id,
    )
    return {"ok": True, "proposal_id": proposal_id, "from_status": proposal["status"]}
