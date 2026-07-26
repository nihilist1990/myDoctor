"""康复动作库服务。

动作库是结构化动作事实来源,不是 LLM 自己想出来的。
每个动作包含 tags/risk_tags/allowed_phases/contraindications/video_url/pose rules。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

EXERCISE_PATH = Path("data/knowledge_sources/rehab/exercise_library.json")


@lru_cache(maxsize=1)
def load_exercises() -> list[dict[str, Any]]:
    if not EXERCISE_PATH.exists():
        return []
    return json.loads(EXERCISE_PATH.read_text(encoding="utf-8"))


def get_exercise(exercise_id: str) -> dict[str, Any] | None:
    for ex in load_exercises():
        if ex.get("exercise_id") == exercise_id:
            return ex
    return None


def list_exercises_by_body_part(body_part: str) -> list[dict[str, Any]]:
    body_part = (body_part or "").strip()
    return [ex for ex in load_exercises() if body_part in (ex.get("body_part") or [])]
