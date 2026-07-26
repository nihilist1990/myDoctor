"""体态动作库服务。"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

EXERCISE_PATH = Path("data/knowledge_sources/posture/exercise_library.json")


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
