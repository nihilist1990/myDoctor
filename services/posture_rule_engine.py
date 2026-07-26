"""体态规则引擎。

设计与 rehab_rule_engine 类似,但按 training_level 而非 phase 过滤。
"""

from __future__ import annotations

from typing import Any

from services.posture_exercise_service import load_exercises
from services.posture_protocol_service import get_protocol, get_training_level


def _overlap(a: list[str] | None, b: list[str] | None) -> bool:
    return bool(set(a or []) & set(b or []))


def filter_exercises_for_level(
    level_rule: dict[str, Any] | None,
    level: str,
    condition: str,
    max_items: int = 5,
) -> list[dict[str, Any]]:
    if not level_rule:
        return []

    allowed_tags = level_rule.get("allowed_exercise_tags") or []
    forbidden_tags = level_rule.get("forbidden_exercise_tags") or []

    candidates: list[dict[str, Any]] = []
    for ex in load_exercises():
        if level not in (ex.get("allowed_levels") or []):
            continue
        if allowed_tags and not _overlap(ex.get("exercise_tags"), allowed_tags):
            continue
        if _overlap(ex.get("risk_tags"), forbidden_tags):
            continue

        suitable = ex.get("suitable_conditions") or []
        score = 0
        if condition in suitable:
            score += 3
        if _overlap(ex.get("exercise_tags"), allowed_tags):
            score += 2
        if not ex.get("risk_tags"):
            score += 1
        ex2 = dict(ex)
        ex2["_selection_score"] = score
        candidates.append(ex2)

    candidates.sort(key=lambda x: x.get("_selection_score", 0), reverse=True)
    return candidates[:max_items]


def build_rule_engine_context(
    condition: str,
    level: str,
) -> dict[str, Any]:
    protocol = get_protocol(condition)
    level_rule = get_training_level(protocol, level) if protocol else None
    candidates = filter_exercises_for_level(level_rule, level=level, condition=condition)
    return {
        "condition": condition,
        "level": level,
        "protocol_id": (protocol or {}).get("protocol_id", ""),
        "protocol_source": (protocol or {}).get("source", {}),
        "level_rule": level_rule or {},
        "candidate_exercises": candidates,
        "has_protocol_match": bool(protocol and level_rule),
        "red_flag_signals": (protocol or {}).get("red_flag_signals", []),
        "principles": (protocol or {}).get("principles", []),
    }


def format_rule_engine_context_for_llm(ctx: dict[str, Any]) -> str:
    if not ctx.get("has_protocol_match"):
        return "(未匹配到结构化体态 protocol,请保守回答,不要凭空生成动作。)"

    level_rule = ctx.get("level_rule") or {}
    lines = [
        "[结构化体态规则引擎结果]",
        f"condition={ctx.get('condition')}; level={ctx.get('level')}; "
        f"protocol={ctx.get('protocol_id')}",
        f"级别目标:{'；'.join(level_rule.get('goals') or [])}",
        f"允许动作标签:{', '.join(level_rule.get('allowed_exercise_tags') or [])}",
        f"禁止动作标签:{', '.join(level_rule.get('forbidden_exercise_tags') or [])}",
        f"进阶标准:{'；'.join(level_rule.get('progression_criteria') or [])}",
        f"退阶标准:{'；'.join(level_rule.get('regression_criteria') or [])}",
        f"总体原则:{'；'.join(ctx.get('principles') or [])}",
        f"红色信号:{'；'.join(ctx.get('red_flag_signals') or [])}",
        "候选动作(LLM只能从这些动作中选择,不要编造新动作):",
    ]
    for ex in ctx.get("candidate_exercises") or []:
        # 简洁行:LLM 有 exercise_id 就能反查动作库,不塞完整 instructions,避免输出被截断。
        lines.append(
            f"- {ex.get('exercise_id')} / {ex.get('name_zh')}: "
            f"tags={ex.get('exercise_tags')}; risk_tags={ex.get('risk_tags')}; "
            f"剂量参考={ex.get('dosage_default','')}; 疼痛阈值={ex.get('pain_threshold','')}"
        )
    return "\n".join(lines)
