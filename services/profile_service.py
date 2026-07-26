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


def get_profile() -> dict[str, Any]:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM user_profiles WHERE id = 1").fetchone()
    return row_to_dict(row) or {}


def save_profile(profile: dict[str, Any]) -> None:
    fields = [field for field in PROFILE_FIELDS if field in profile]
    if not fields:
        return

    assignments = ", ".join(f"{field} = ?" for field in fields)
    values = [profile[field] for field in fields]

    with get_connection() as conn:
        conn.execute(
            f"UPDATE user_profiles SET {assignments}, updated_at = CURRENT_TIMESTAMP WHERE id = 1",
            values,
        )
