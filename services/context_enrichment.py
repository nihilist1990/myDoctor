"""上下文丰富层：在生成计划前，收集所有领域的线索。

不涉及 LLM，纯数据收集+规则。收集到的线索作为 extra_context 传入各 Service。
"""

from __future__ import annotations

from typing import Any

from config.settings import is_embedding_available
from services.profile_service import get_profile
from services.record_service import list_records as list_medical_records
from services.rehab_service import list_plans as list_rehab_plans
from services.diet_service import list_plans as list_diet_plans
from services.fitness_service import list_plans as list_fitness_plans


def _detect_rehab_context(user_id: int, profile: dict, records: list[dict]) -> dict[str, Any]:
    """从档案和医疗记录中检测康复相关线索。"""
    findings: dict[str, Any] = {"has_rehab": False, "details": []}

    injuries = profile.get("injuries") or ""
    surgery = profile.get("surgery_history") or ""
    contraindications = profile.get("contraindications") or ""

    if injuries:
        findings["details"].append(f"运动伤病: {injuries}")
        findings["has_rehab"] = True
    if surgery:
        findings["details"].append(f"手术史: {surgery}")
        findings["has_rehab"] = True
    if contraindications:
        findings["details"].append(f"禁忌: {contraindications}")
        findings["has_rehab"] = True

    rehab_keywords = ("伤", "扭", "术", "痛", "膝", "腰", "肩", "踝", "肿", "炎")
    for r in records:
        haystack = f"{r.get('title','')} {r.get('ai_summary','')} {r.get('risk_notes','')}"
        if any(k in haystack for k in rehab_keywords):
            findings["details"].append(
                f"医疗记录 #{r['id']}: {r.get('ai_summary','')[:120]}"
            )
            findings["has_rehab"] = True

    # 读取已有康复计划
    rehab_plans = list_rehab_plans(user_id)
    if rehab_plans:
        latest = rehab_plans[0]
        findings["details"].append(
            f"已有康复计划({latest.get('created_at','')}): {latest.get('target_condition','')}"
        )
        findings["has_rehab"] = True

    return findings


def _detect_fitness_context(user_id: int, profile: dict) -> dict[str, Any]:
    """检测健身相关线索。"""
    findings: dict[str, Any] = {"has_fitness": False, "details": []}

    goal = profile.get("fitness_goal") or ""
    injuries = profile.get("injuries") or ""
    equipment = profile.get("available_equipment") or ""

    if goal:
        findings["details"].append(f"健身目标: {goal}")
        findings["has_fitness"] = True
    if injuries:
        findings["details"].append(f"运动限制: {injuries}")
    if equipment:
        findings["details"].append(f"可用器械: {equipment}")

    fitness_plans = list_fitness_plans(user_id)
    if fitness_plans:
        latest = fitness_plans[0]
        findings["details"].append(
            f"已有健身计划({latest.get('created_at','')}): {latest.get('goal','')}"
        )

    return findings


def _detect_diet_context(user_id: int, profile: dict) -> dict[str, Any]:
    """检测饮食相关线索。"""
    findings: dict[str, Any] = {"has_diet_relevance": False, "details": []}

    allergies = profile.get("allergies") or ""
    conditions = profile.get("chronic_conditions") or ""
    medications = profile.get("current_medications") or ""
    preferences = profile.get("diet_preferences") or ""

    if allergies:
        findings["details"].append(f"过敏史: {allergies}")
        findings["has_diet_relevance"] = True
    if conditions:
        findings["details"].append(f"慢性病: {conditions}")
        findings["has_diet_relevance"] = True
    if medications:
        findings["details"].append(f"当前用药: {medications}")
        findings["has_diet_relevance"] = True
    if preferences:
        findings["details"].append(f"饮食偏好: {preferences}")
        findings["has_diet_relevance"] = True

    diet_plans = list_diet_plans(user_id)
    if diet_plans:
        latest = diet_plans[0]
        findings["details"].append(
            f"已有饮食计划({latest.get('created_at','')}): {latest.get('header_summary','')[:80]}"
        )

    return findings


def _detect_posture_context(profile: dict) -> dict[str, Any]:
    """检测体态相关线索。"""
    findings: dict[str, Any] = {"has_posture_relevance": False, "details": []}

    # 体态相关信息可能是间接的
    lifestyle = profile.get("lifestyle_notes") or ""
    injuries = profile.get("injuries") or ""

    neck_keywords = ("颈", "肩", "头前", "颈椎", "含胸", "驼背")
    if any(k in (injuries + lifestyle) for k in neck_keywords):
        findings["details"].append(f"体态相关: {injuries or lifestyle}")
        findings["has_posture_relevance"] = True

    return findings


def enrich_context(
    user_id: int, target_domains: list[str] | None = None
) -> dict[str, Any]:
    """收集所有领域的线索，用于生成计划时作为额外上下文。

    参数:
    - user_id: 当前操作用户 ID。
    - target_domains: 目标领域列表，例如 ["rehab", "diet"]
                      为 None 时收集所有领域。

    返回:
    {
        "rehab": {"has_rehab": bool, "details": [str]},
        "fitness": {"has_fitness": bool, "details": [str]},
        "diet": {"has_diet_relevance": bool, "details": [str]},
        "posture": {"has_posture_relevance": bool, "details": [str]},
        "summary": str,  # 一句话总结
    }
    """
    target_domains = target_domains or ["rehab", "diet", "fitness", "posture"]
    profile = get_profile(user_id)
    records = list_medical_records(user_id)

    result: dict[str, Any] = {}

    if "rehab" in target_domains:
        result["rehab"] = _detect_rehab_context(user_id, profile, records)
    if "fitness" in target_domains:
        result["fitness"] = _detect_fitness_context(user_id, profile)
    if "diet" in target_domains:
        result["diet"] = _detect_diet_context(user_id, profile)
    if "posture" in target_domains:
        # posture 只看 profile,不需要 user_id 拉数据
        result["posture"] = _detect_posture_context(profile)

    # 生成一句话总结
    all_details = []
    for domain in target_domains:
        if domain in result:
            all_details.extend(result[domain].get("details", []))

    result["summary"] = "；".join(all_details) if all_details else "暂无额外的跨领域线索。"

    return result


def format_extra_context_for_prompt(extra_context: dict[str, Any]) -> str:
    """把 enrich_context 的结果格式化，适合注入到 LLM prompt 里。"""
    parts: list[str] = []
    for domain in ("rehab", "diet", "fitness", "posture"):
        info = extra_context.get(domain, {})
        details = info.get("details", [])
        if details:
            parts.append(f"[{domain.upper()} 线索]")
            parts.extend(f"- {d}" for d in details)
            parts.append("")

    if parts:
        return "\n".join(parts)
    return ""