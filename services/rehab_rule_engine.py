"""康复规则引擎。

设计重点
--------
康复安全不靠 LLM 保证,而靠:
1. protocol phase 规则
2. exercise tags/risk_tags
3. 用户限制/阶段

LLM 只拿到规则引擎筛出的 candidate_exercises,负责解释和排版。
"""

from __future__ import annotations

from typing import Any

from services.rehab_exercise_service import load_exercises
from services.rehab_protocol_service import (
    get_phase,
    get_protocol,
    infer_condition_from_text,
    infer_phase_from_text,
    phase_from_weeks,
)


def _overlap(a: list[str] | None, b: list[str] | None) -> bool:
    return bool(set(a or []) & set(b or []))


def resolve_condition_and_phase(
    scenario_description: str,
    forced_phase: str | None = None,
    extraction: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """从 LLM extraction(优先) 或正则 fallback 推断 condition + phase。"""
    extraction = extraction or {}

    if extraction.get("condition") and extraction.get("condition") != "unknown":
        condition = extraction["condition"]
        weeks = extraction.get("weeks_since_event")
        if forced_phase:
            phase = forced_phase
            phase_info = {
                "phase": phase,
                "weeks": weeks,
                "reason": f"用户在 UI 中手动选择阶段: {forced_phase}; LLM 抽取周数={weeks}",
                "source": "user_forced_with_llm_extraction",
                "extraction": extraction,
            }
        else:
            phase = phase_from_weeks(condition, weeks)
            phase_info = {
                "phase": phase,
                "weeks": weeks,
                "reason": (
                    f"LLM 抽取 condition={condition}, weeks={weeks}, "
                    f"phase_hint={extraction.get('phase_hint')} → 规则映射为 {phase}. "
                    f"抽取理由:{extraction.get('reasoning','')}"
                ),
                "source": "llm_extraction_rule_mapping",
                "extraction": extraction,
            }
    else:
        condition = infer_condition_from_text(scenario_description) or "unknown"
        phase_info = infer_phase_from_text(condition, scenario_description, forced_phase)

    protocol = get_protocol(condition) if condition != "unknown" else None
    phase = phase_info["phase"]
    phase_rule = get_phase(protocol, phase) if protocol else None
    return {
        "condition": condition,
        "phase": phase,
        "phase_info": phase_info,
        "protocol": protocol,
        "phase_rule": phase_rule,
    }


def filter_exercises_for_phase(
    phase_rule: dict[str, Any] | None,
    phase: str,
    condition: str,
    max_items: int = 5,
) -> list[dict[str, Any]]:
    """按 protocol phase 筛选动作。

    规则:
    1. 动作 allowed_phases 必须包含当前 phase
    2. 动作 exercise_tags 至少命中 phase.allowed_exercise_tags
    3. 动作 risk_tags 不能命中 phase.forbidden_exercise_tags
    4. 若动作声明 suitable_conditions,优先保留匹配 condition 或通用 low_back 等相关的
    """
    if not phase_rule:
        return []

    allowed_tags = phase_rule.get("allowed_exercise_tags") or []
    forbidden_tags = phase_rule.get("forbidden_exercise_tags") or []

    candidates: list[dict[str, Any]] = []
    for ex in load_exercises():
        if phase not in (ex.get("allowed_phases") or []):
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
    scenario_description: str,
    forced_phase: str | None = None,
    extraction: dict[str, Any] | None = None,
) -> dict[str, Any]:
    resolved = resolve_condition_and_phase(scenario_description, forced_phase, extraction)
    candidates = filter_exercises_for_phase(
        resolved.get("phase_rule"),
        phase=resolved["phase"],
        condition=resolved["condition"],
    )
    protocol = resolved.get("protocol") or {}
    phase_rule = resolved.get("phase_rule") or {}
    return {
        "condition": resolved["condition"],
        "phase": resolved["phase"],
        "protocol_id": protocol.get("protocol_id", ""),
        "protocol_source": protocol.get("source", {}),
        "phase_info": resolved.get("phase_info", {}),
        "phase_rule": phase_rule,
        "candidate_exercises": candidates,
        "has_protocol_match": bool(protocol and phase_rule),
    }


def format_rule_engine_context_for_llm(ctx: dict[str, Any]) -> str:
    """把规则引擎结果格式化给 LLM。

    LLM 必须只从 candidate_exercises 中选择动作,不能凭空生成。
    """
    if not ctx.get("has_protocol_match"):
        return "(未匹配到结构化 protocol,请保守回答,不要凭空生成动作。)"

    phase_rule = ctx.get("phase_rule") or {}
    phase_info = ctx.get("phase_info") or {}
    lines = [
        f"[结构化康复规则引擎结果]",
        f"condition={ctx.get('condition')}; phase={ctx.get('phase')}; protocol={ctx.get('protocol_id')}",
        f"阶段推断依据:{phase_info.get('reason','未提供')}",
        f"阶段目标:{'；'.join(phase_rule.get('goals') or [])}",
        f"阶段禁忌:{'；'.join(phase_rule.get('precautions') or [])}",
        f"允许动作标签:{', '.join(phase_rule.get('allowed_exercise_tags') or [])}",
        f"禁止动作标签:{', '.join(phase_rule.get('forbidden_exercise_tags') or [])}",
        f"进阶标准:{'；'.join(phase_rule.get('progression_criteria') or [])}",
        f"退阶标准:{'；'.join(phase_rule.get('regression_criteria') or [])}",
        f"红色信号:{'；'.join(phase_rule.get('red_flags') or [])}",
        "候选动作(LLM只能从这些动作中选择,不要编造新动作):",
    ]
    for ex in ctx.get("candidate_exercises") or []:
        # 简洁行:LLM 有 exercise_id 就能从动作库反查详细做法,不必在 prompt 里塞完整 instructions。
        # 这样能显著缩短 prompt,避免结构化输出被 max_tokens 截断。
        lines.append(
            f"- {ex.get('exercise_id')} / {ex.get('name_zh')}: "
            f"tags={ex.get('exercise_tags')}; risk_tags={ex.get('risk_tags')}; "
            f"剂量参考={ex.get('dosage_default','')}; 疼痛阈值={ex.get('pain_threshold','')}"
        )
    return "\n".join(lines)
