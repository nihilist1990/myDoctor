"""体态 protocol 结构化库服务。

与 rehab_protocol_service 类似,但体态类不使用 acute/subacute/recovery/strengthening
四阶段,改为 gentle/standard/challenge 三档强度。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

PROTOCOL_PATH = Path("data/knowledge_sources/posture/protocol_library.json")


@lru_cache(maxsize=1)
def load_protocols() -> list[dict[str, Any]]:
    if not PROTOCOL_PATH.exists():
        return []
    return json.loads(PROTOCOL_PATH.read_text(encoding="utf-8"))


def list_conditions() -> list[dict[str, str]]:
    return [
        {
            "protocol_id": p.get("protocol_id", ""),
            "condition": p.get("condition", ""),
            "condition_name_zh": p.get("condition_name_zh", ""),
            "body_part": p.get("body_part", ""),
        }
        for p in load_protocols()
    ]


def get_protocol(condition: str) -> dict[str, Any] | None:
    condition = (condition or "").strip()
    for p in load_protocols():
        if condition in (p.get("condition"), p.get("protocol_id"), p.get("condition_name_zh")):
            return p
    return None


def get_training_level(protocol: dict[str, Any], level: str) -> dict[str, Any] | None:
    for lv in protocol.get("training_levels", []):
        if lv.get("level") == level:
            return lv
    return None
