"""个人档案服务。

多用户约定
----------
- 每个 user_id 对应 ``user_profiles`` 一行(schema 层 ``UNIQUE(user_id)``)。
- 所有函数第一个参数都是 ``user_id: int``,漏传 → TypeError(防漏约定 2)。
"""

from __future__ import annotations

from typing import Any

from storage.db import get_connection, row_to_dict

PROFILE_FIELDS = [
    "name",
    "age",
    "gender",
    "height_cm",
    "weight_kg",
    "occupation",
    "lifestyle_notes",
    "chronic_conditions",
    "allergies",
    "current_medications",
    "surgery_history",
    "family_history",
    "contraindications",
    "fitness_goal",
    "training_level",
    "weekly_available_days",
    "session_duration_minutes",
    "available_equipment",
    "preferred_exercises",
    "disliked_exercises",
    "injuries",
    "diet_preferences",
    "response_preference",
]


def get_profile(user_id: int) -> dict[str, Any]:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM user_profiles WHERE user_id = ?", (user_id,)
        ).fetchone()
    return row_to_dict(row) or {}


def save_profile(user_id: int, profile: dict[str, Any]) -> None:
    """保存(UPSERT)当前用户的 profile。

    - 若行不存在(用户刚注册后被删了空行、或迁移路径异常),先 INSERT 再 UPDATE。
    - 只更新 ``PROFILE_FIELDS`` 白名单里传入的字段,不改动 ``user_id`` 本身。
    """
    fields = [field for field in PROFILE_FIELDS if field in profile]
    if not fields:
        _ensure_profile_row(user_id)
        return

    assignments = ", ".join(f"{field} = ?" for field in fields)
    values = [profile[field] for field in fields]

    with get_connection() as conn:
        _ensure_profile_row_in_conn(conn, user_id)
        conn.execute(
            f"UPDATE user_profiles SET {assignments}, updated_at = CURRENT_TIMESTAMP "
            f"WHERE user_id = ?",
            (*values, user_id),
        )


def _ensure_profile_row(user_id: int) -> None:
    """确保指定 user_id 在 user_profiles 里有一行(独立连接版)。"""
    with get_connection() as conn:
        _ensure_profile_row_in_conn(conn, user_id)


def _ensure_profile_row_in_conn(conn, user_id: int) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO user_profiles (user_id) VALUES (?)", (user_id,)
    )
