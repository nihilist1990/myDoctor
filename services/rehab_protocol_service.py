"""康复 protocol 结构化库服务。

Protocol 是从权威康复协议/指南中抽取出的机器可消费规则:
- condition / body_part
- phase
- allowed_exercise_tags / forbidden_exercise_tags
- progression / regression / red_flags

注意:这是权威知识库的结构化版本,不是模型自由发挥。
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

PROTOCOL_PATH = Path("data/knowledge_sources/rehab/protocol_library.json")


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


def infer_condition_from_text(text: str) -> str | None:
    """用简单关键词从场景文本里推断 condition。

    学习项目阶段用启发式;生产可换成 LLM 结构化分类 + 人工确认。
    """
    t = text or ""

    # 更具体的关键词优先匹配
    if any(k in t for k in ("前交叉", "ACL", "acl", "十字韧带")):
        return "acl_reconstruction"
    if any(k in t for k in ("半月板部分切除", "半月板切除", "部分切除", "meniscectomy")):
        return "meniscus_partial_meniscectomy"
    if any(k in t for k in ("半月板缝合", "半月板修复", "半月板", "膝关节镜", "meniscus")):
        return "meniscus_repair"
    if any(k in t for k in ("肩袖", "肩关节镜", "肩袖修复", "rotator cuff")):
        return "rotator_cuff_repair"
    if any(k in t for k in ("踝关节扭伤", "踝扭", "崴脚", "翻脚", "ankle sprain")):
        return "ankle_sprain"
    if any(k in t for k in ("腰椎间盘突出", "椎间盘突出", "腰突", "disc herniation")):
        return "lumbar_disc_herniation"
    if any(k in t for k in ("腰痛", "下腰", "腰椎", "坐骨神经", "low back")):
        return "low_back_pain"
    return None


def get_phase(protocol: dict[str, Any], phase: str) -> dict[str, Any] | None:
    for ph in protocol.get("phases", []):
        if ph.get("phase") == phase:
            return ph
    return None


def _chinese_num_to_int(text: str) -> int | None:
    mapping = {
        "一": 1,
        "二": 2,
        "两": 2,
        "三": 3,
        "四": 4,
        "五": 5,
        "六": 6,
        "七": 7,
        "八": 8,
        "九": 9,
        "十": 10,
    }
    if text in mapping:
        return mapping[text]
    if text.startswith("十") and len(text) == 2:
        return 10 + mapping.get(text[1], 0)
    if text.endswith("十") and len(text) == 2:
        return mapping.get(text[0], 0) * 10
    if "十" in text and len(text) == 3:
        return mapping.get(text[0], 0) * 10 + mapping.get(text[2], 0)
    return None


def infer_time_since_event_weeks(text: str) -> tuple[int | None, str]:
    """从自然语言里粗略提取伤后/术后周数(正则 fallback)。"""
    t = text or ""

    m = re.search(r"(?:第)?(\d+)\s*周", t)
    if m:
        weeks = int(m.group(1))
        return weeks, f"从文本中识别到 {m.group(0)},按 {weeks} 周处理"

    m = re.search(r"(?:第)?([一二两三四五六七八九十]{1,3})\s*周", t)
    if m:
        n = _chinese_num_to_int(m.group(1))
        if n:
            return n, f"从文本中识别到 {m.group(0)},按 {n} 周处理"

    m = re.search(r"(\d+)\s*个?月", t)
    if m:
        months = int(m.group(1))
        weeks = months * 4
        return weeks, f"从文本中识别到 {m.group(0)},按约 {weeks} 周处理"

    m = re.search(r"([一二两三四五六七八九十]{1,3})\s*个?月", t)
    if m:
        n = _chinese_num_to_int(m.group(1))
        if n:
            weeks = n * 4
            return weeks, f"从文本中识别到 {m.group(0)},按约 {weeks} 周处理"

    m = re.search(r"(\d+)\s*天", t)
    if m:
        days = int(m.group(1))
        weeks = max(1, (days + 6) // 7)
        return weeks, f"从文本中识别到 {m.group(0)},按约 {weeks} 周处理"

    return None, "未从文本中识别到明确时间,使用保守默认阶段"


def default_phase_for_condition(condition: str) -> str:
    """没有用户指定时的保守默认阶段。

    多数康复场景默认 acute,是最保守的选择。
    """
    return "acute"


def phase_from_weeks(condition: str, weeks: int | None) -> str:
    """根据 condition + 时间推断 phase。"""
    if condition == "meniscus_repair":
        if weeks is None:
            return "acute"
        if weeks <= 2:
            return "acute"
        if weeks <= 6:
            return "subacute"
        if weeks <= 12:
            return "recovery"
        return "strengthening"

    if condition == "meniscus_partial_meniscectomy":
        if weeks is None:
            return "acute"
        if weeks <= 1:
            return "acute"
        if weeks <= 6:
            return "recovery"
        return "strengthening"

    if condition == "acl_reconstruction":
        if weeks is None:
            return "acute"
        if weeks <= 2:
            return "acute"
        if weeks <= 6:
            return "subacute"
        if weeks <= 16:
            return "recovery"
        return "strengthening"

    if condition == "rotator_cuff_repair":
        if weeks is None:
            return "acute"
        if weeks <= 6:
            return "acute"
        if weeks <= 12:
            return "subacute"
        if weeks <= 20:
            return "recovery"
        return "strengthening"

    if condition == "ankle_sprain":
        if weeks is None:
            return "acute"
        if weeks <= 1:
            return "acute"
        if weeks <= 3:
            return "subacute"
        return "recovery"

    if condition == "low_back_pain":
        if weeks is None:
            return "acute"
        if weeks <= 2:
            return "acute"
        if weeks <= 8:
            return "recovery"
        return "strengthening"

    if condition == "lumbar_disc_herniation":
        if weeks is None:
            return "acute"
        if weeks <= 2:
            return "acute"
        return "recovery"

    return default_phase_for_condition(condition)


def infer_phase_from_text(
    condition: str,
    text: str,
    forced_phase: str | None = None,
) -> dict[str, Any]:
    """兼容旧接口:正则提取周数再走 phase_from_weeks。"""
    if forced_phase:
        return {
            "phase": forced_phase,
            "weeks": None,
            "reason": f"用户在 UI 中手动选择阶段: {forced_phase}",
            "source": "user_forced",
        }
    weeks, time_reason = infer_time_since_event_weeks(text)
    phase = phase_from_weeks(condition, weeks)
    return {
        "phase": phase,
        "weeks": weeks,
        "reason": f"正则时间推断: {time_reason} → {phase}",
        "source": "regex_fallback",
    }
