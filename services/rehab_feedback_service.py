"""康复计划执行反馈服务。

设计重点
--------
1. 反馈按 (rehab_plan_id, day, exercise_id) 组合记录。同一个 (plan, day, exercise) 允许多次记录,
   保留时间线,便于观察趋势。
2. 当前只做规则化提示,不自动改计划。提示等级 info / warn / danger,由 UI 决定如何展示。
3. 后续可以在这一层加"根据反馈自动降级/进阶"策略。
"""

from __future__ import annotations

import logging
from typing import Any

from storage.db import get_connection, row_to_dict

logger = logging.getLogger(__name__)


def add_feedback(
    user_id: int,
    rehab_plan_id: int,
    day: str,
    exercise_id: str,
    exercise_name: str,
    completed: bool,
    pain_score: int | None,
    swelling: bool,
    difficulty: str,
    notes: str,
) -> int:
    # 归属校验:rehab_plan_id 必须属于当前用户,防止 IDOR 写入(给别人的
    # 计划挂反馈行)。不区分"计划不存在"与"无权访问",避免探测。
    with get_connection() as conn:
        owned = conn.execute(
            "SELECT 1 FROM rehab_plans WHERE id = ? AND user_id = ?",
            (rehab_plan_id, user_id),
        ).fetchone()
        if owned is None:
            raise ValueError(
                f"康复计划 #{rehab_plan_id} 不存在或无权访问"
            )

        cursor = conn.execute(
            """
            INSERT INTO rehab_plan_feedback (
                user_id, rehab_plan_id, day, exercise_id, exercise_name,
                completed, pain_score, swelling, difficulty, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                rehab_plan_id,
                day,
                exercise_id or "",
                exercise_name or "",
                1 if completed else 0,
                pain_score,
                1 if swelling else 0,
                difficulty or "",
                notes or "",
            ),
        )
        return int(cursor.lastrowid)


def list_feedback(user_id: int, rehab_plan_id: int) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM rehab_plan_feedback "
            "WHERE user_id = ? AND rehab_plan_id = ? "
            "ORDER BY day, created_at",
            (user_id, rehab_plan_id),
        ).fetchall()
    return [row_to_dict(row) for row in rows if row]


def delete_feedback(user_id: int, feedback_id: int) -> None:
    with get_connection() as conn:
        conn.execute(
            "DELETE FROM rehab_plan_feedback WHERE id = ? AND user_id = ?",
            (feedback_id, user_id),
        )


def evaluate_feedback(feedback: dict[str, Any]) -> dict[str, str]:
    """对单条反馈做即时规则判断,给一个简短提示。

    返回 dict:
    {
        "level": "info" | "warn" | "danger",
        "message": "..."
    }
    """
    pain = feedback.get("pain_score")
    swelling = bool(feedback.get("swelling"))
    difficulty = (feedback.get("difficulty") or "").strip().lower()
    completed = bool(feedback.get("completed"))

    if swelling or (isinstance(pain, int) and pain >= 5):
        return {
            "level": "danger",
            "message": (
                "疼痛≥5/10 或出现肿胀加重。建议立即停止当前动作,"
                "24 小时内不加大训练量,若持续或加重请咨询医生/物理治疗师。"
            ),
        }
    if isinstance(pain, int) and pain >= 3:
        return {
            "level": "warn",
            "message": (
                "疼痛处于 3-4/10 区间。建议下一次减少组数/次数或换更保守的动作,"
                "并留意 24 小时内是否有持续加重。"
            ),
        }
    if difficulty == "hard":
        return {
            "level": "warn",
            "message": "本次难度偏高,建议下次退阶或减量,再逐步进阶。",
        }
    if completed and (pain is None or pain <= 2) and difficulty in ("easy", "ok"):
        return {
            "level": "info",
            "message": "本次执行良好,可维持当前动作;满足进阶标准后可评估进阶。",
        }
    if not completed:
        return {
            "level": "warn",
            "message": "本次未完成动作。检查是否难度过高、时间不足或身体不适,并考虑调整计划。",
        }
    return {"level": "info", "message": "已记录本次反馈。"}


def summarize_plan_feedback(user_id: int, rehab_plan_id: int) -> dict[str, Any]:
    """按计划汇总:总条数、danger/warn 数、最近一次记录。"""
    items = list_feedback(user_id, rehab_plan_id)
    counts = {"info": 0, "warn": 0, "danger": 0}
    for it in items:
        evaluation = evaluate_feedback(it)
        counts[evaluation["level"]] = counts.get(evaluation["level"], 0) + 1
    return {
        "total": len(items),
        "counts": counts,
        "last": items[-1] if items else None,
    }


# ============================================================
# 计划级趋势分析:用于自动闭环建议
# ============================================================

_LEVEL_ORDER = {"info": 0, "warn": 1, "danger": 2}


def _aggregate_day_level(items: list[dict[str, Any]]) -> str:
    """把某一天所有反馈聚合成一个 day-level。取最坏级别。"""
    worst = "info"
    for it in items:
        level = evaluate_feedback(it)["level"]
        if _LEVEL_ORDER.get(level, 0) > _LEVEL_ORDER.get(worst, 0):
            worst = level
    return worst


def analyze_plan_feedback(user_id: int, rehab_plan_id: int) -> dict[str, Any]:
    """按天聚合反馈,给出计划级别的建议。

    规则(保守优先):
    - 最近一天出现 danger        → recommend_action="stop",严重度 danger
    - 连续 2 天 danger            → recommend_action="stop",并建议立即就医
    - 连续 2-3 天 warn(且无 info) → recommend_action="regress",生成退阶版
    - 最近 3 天全部 info          → recommend_action="progress"
    - 其他                        → recommend_action="continue"
    """
    items = list_feedback(user_id, rehab_plan_id)
    if not items:
        return {
            "day_levels": [],
            "recent": [],
            "recommend_action": "no_data",
            "severity": "info",
            "message": "尚无执行反馈,先按计划执行几天再评估。",
        }

    # 按 day 分桶,保序
    by_day: dict[str, list[dict[str, Any]]] = {}
    day_order: list[str] = []
    for it in items:
        day = it.get("day") or "(未知)"
        if day not in by_day:
            by_day[day] = []
            day_order.append(day)
        by_day[day].append(it)

    day_levels = [
        {"day": day, "level": _aggregate_day_level(by_day[day])}
        for day in day_order
    ]
    recent = day_levels[-3:]
    latest = day_levels[-1]["level"] if day_levels else "info"

    # danger 优先
    if latest == "danger":
        consecutive_danger = 0
        for entry in reversed(day_levels):
            if entry["level"] == "danger":
                consecutive_danger += 1
            else:
                break
        message = (
            "最近一天出现红色/危险反馈(疼痛≥5 或肿胀加重)。"
            "建议立刻暂停当前康复计划并咨询医生/物理治疗师。"
        )
        if consecutive_danger >= 2:
            message = (
                "连续 " + str(consecutive_danger) + " 天出现危险反馈。"
                "计划将标记为已暂停,强烈建议就医评估。"
            )
        return {
            "day_levels": day_levels,
            "recent": recent,
            "recommend_action": "stop",
            "severity": "danger",
            "consecutive_danger": consecutive_danger,
            "message": message,
        }

    # warn 趋势(最近 2-3 天全 warn,或至少 2 天 warn 且没有 info)
    recent_levels = [d["level"] for d in recent]
    warn_count = sum(1 for lvl in recent_levels if lvl == "warn")
    info_count = sum(1 for lvl in recent_levels if lvl == "info")
    if warn_count >= 2 and info_count == 0:
        return {
            "day_levels": day_levels,
            "recent": recent,
            "recommend_action": "regress",
            "severity": "warn",
            "warn_streak": warn_count,
            "message": (
                "最近多次训练出现疼痛/难度偏高等提示。建议生成一份"
                "**退阶版**计划:降低次数或换更保守的动作,保留原计划以便对比。"
            ),
        }

    # info 稳定(最近 3 天都 info,才敢建议进阶)
    if len(recent_levels) >= 3 and all(lvl == "info" for lvl in recent_levels):
        return {
            "day_levels": day_levels,
            "recent": recent,
            "recommend_action": "progress",
            "severity": "info",
            "info_streak": len(recent_levels),
            "message": (
                "最近 3 天执行状态良好,可以考虑评估是否达到进阶标准。"
                "如需进阶,建议在场景描述中补充当前功能水平,再生成新版计划。"
            ),
        }

    return {
        "day_levels": day_levels,
        "recent": recent,
        "recommend_action": "continue",
        "severity": "info",
        "message": "反馈整体平稳,建议继续当前计划,并保持监测。",
    }

