"""计划协调器：跨领域 Plan 编排。

设计重点
--------
1. 不依赖 LLM 做路由，纯代码决定执行顺序。
2. 每个 Specialist 的输出 (findings) 透传给后续 Specialist。
3. 跨领域协作通过 findings 传递，不通过 Agent 间直接对话。
4. 支持单计划（只生成一个，但 enrichment 仍收集所有领域线索）。
5. 支持多计划（按依赖顺序执行，自动合并结果）。
"""

from __future__ import annotations

import logging
import time
from typing import Any

from services.context_enrichment import enrich_context, format_extra_context_for_prompt

logger = logging.getLogger(__name__)

# 领域依赖顺序：后面的领域可以读取前面领域的 findings
_DOMAIN_ORDER = {
    "rehab": 0,    # 康复最先跑，饮食/健身/体态可能依赖它的 findings
    "diet": 1,     # 饮食可以读康复 findings
    "fitness": 2,  # 健身可以读康复+饮食 findings
    "posture": 3,  # 体态最后
}

# 领域依赖关系：key 依赖 value 的 findings
_DOMAIN_DEPENDENCIES = {
    "rehab": [],
    "diet": ["rehab"],
    "fitness": ["rehab", "diet"],
    "posture": [],
}


def _determine_execution_order(selected_domains: list[str]) -> list[str]:
    """按依赖关系排序。"""
    ordered = sorted(selected_domains, key=lambda d: _DOMAIN_ORDER.get(d, 99))
    return ordered


def _build_findings_summary(all_findings: dict[str, dict]) -> dict[str, str]:
    """为每个后续 Agent 构建它应该看到的 findings 摘要。

    返回 dict，key=domain，value=该 domain 应该看到的 findings 文本。
    """
    summary: dict[str, str] = {}
    for domain in all_findings:
        deps = _DOMAIN_DEPENDENCIES.get(domain, [])
        parts: list[str] = []
        for dep in deps:
            dep_findings = all_findings.get(dep, {})
            dep_details = dep_findings.get("details", [])
            if dep_details:
                parts.append(f"[{dep.upper()} 发现]")
                parts.extend(f"- {d}" for d in dep_details)
                parts.append("")
        if parts:
            summary[domain] = "\n".join(parts)
        else:
            summary[domain] = ""
    return summary


def _plan_stream(
    user_id: int,
    scenario_description: str,
    user_intent: str,
    selected_domains: list[str],
):
    """流式执行多计划编排,yield 进度事件。

    事件类型:
    - ("step_start", key, pct, message)
    - ("step_done", key, pct, message, duration_sec)
    - ("step_error", key, pct, message, reason)
    - ("domain_start", domain, pct, message)
    - ("domain_done", domain, pct, message, result)
    - ("done", final_result)
    """
    yield ("step_start", "enrich", 5, "收集跨领域线索...")
    t0 = time.perf_counter()
    extra_context = enrich_context(user_id, target_domains=selected_domains)
    yield ("step_done", "enrich", 10, "跨领域线索收集完成", time.perf_counter() - t0)

    context_text = format_extra_context_for_prompt(extra_context)
    all_findings: dict[str, dict] = {d: {"details": []} for d in selected_domains}
    all_results: dict[str, Any] = {}
    cross_links: list[dict[str, str]] = []
    total = len(selected_domains)
    base_pct = 15
    step_pct = 70 // max(total, 1)

    execution_order = _determine_execution_order(selected_domains)
    yield ("step_start", "orchestrate", 12, f"计划执行顺序: {', '.join(execution_order)}")

    for idx, domain in enumerate(execution_order):
        pct = base_pct + idx * step_pct
        domain_label = {"rehab": "康复", "diet": "饮食", "fitness": "健身", "posture": "体态"}.get(domain, domain)
        msg = f"{domain_label} Agent 生成计划..."
        yield ("domain_start", domain, pct, msg)

        dep_text = _build_findings_summary(all_findings).get(domain, "")
        domain_extra = f"{context_text}\n{dep_text}".strip() if dep_text else context_text

        try:
            result = _run_domain_agent(
                user_id=user_id,
                domain=domain,
                scenario_description=scenario_description,
                user_intent=user_intent,
                extra_context=domain_extra,
            )
            all_results[domain] = result
            all_findings[domain] = {"details": _extract_findings_from_result(domain, result)}
            yield ("domain_done", domain, pct + 5, f"{domain_label}计划生成完成", result)
        except Exception as exc:  # noqa: BLE001
            logger.exception("domain %s failed: %s", domain, exc)
            all_results[domain] = {"ok": False, "reason": str(exc)}
            yield ("domain_done", domain, pct + 5, f"{domain_label}计划生成失败", all_results[domain])

    # 生成跨领域关联
    yield ("step_start", "synthesize", 92, "生成跨领域关联...")
    t0 = time.perf_counter()
    cross_links = _build_cross_links(all_findings, all_results)
    yield ("step_done", "synthesize", 95, "跨领域关联生成完成", time.perf_counter() - t0)

    yield ("done", {
        "ok": True,
        "results": all_results,
        "cross_links": cross_links,
        "extra_context": extra_context,
        "selected_domains": selected_domains,
        "execution_order": execution_order,
    })


def _run_domain_agent(
    user_id: int,
    domain: str,
    scenario_description: str,
    user_intent: str,
    extra_context: str,
) -> dict[str, Any]:
    """调用对应领域的 Service 生成计划。

    如果生成失败,返回 {"ok": False, "reason": ...},不影响其他领域。
    """
    from services.rehab_service import generate_plan as generate_rehab
    from services.diet_service import generate_plan as generate_diet
    from services.fitness_service import generate_plan as generate_fitness
    from services.posture_service import generate_plan as generate_posture

    full_intent = user_intent.strip()
    if extra_context:
        full_intent = f"{user_intent}\n\n[跨领域上下文]\n{extra_context}".strip()

    if domain == "rehab":
        return generate_rehab(
            user_id,
            scenario_description=scenario_description,
            user_intent=full_intent,
        )
    if domain == "diet":
        result = generate_diet(user_id, user_intent=full_intent)
        # 兼容 diet 返回格式
        return {
            "ok": True,
            "plan_text": result.get("plan_text", ""),
            "plan_json": result.get("plan_json", {}),
            "safety_notes": result.get("safety_notes", ""),
        }
    if domain == "fitness":
        from services.profile_service import get_profile
        profile = get_profile(user_id)
        options = {
            "goal": user_intent or profile.get("fitness_goal", ""),
            "injuries": profile.get("injuries", ""),
        }
        result = generate_fitness(user_id, profile, options)
        return {
            "ok": True,
            "plan_text": result.get("plan_text", ""),
            "plan_json": result.get("plan_json", {}),
            "safety_notes": result.get("safety_notes", ""),
        }
    if domain == "posture":
        from services.posture_service import list_available_conditions
        conditions = list_available_conditions()
        if conditions:
            cond = conditions[0]["condition"]
        else:
            cond = "forward_head_posture"
        result = generate_posture(user_id, condition=cond, user_intent=full_intent)
        return {
            "ok": result.get("ok", False),
            "plan_text": result.get("plan_text", ""),
            "plan_json": result.get("plan_json", {}),
            "safety_notes": result.get("safety_notes", ""),
        }

    return {"ok": False, "reason": f"未知领域: {domain}"}


def _extract_findings_from_result(domain: str, result: dict) -> list[str]:
    """从生成结果中提取关键发现，用于后续领域的 context。"""
    details: list[str] = []
    plan_json = result.get("plan_json") or {}

    if domain == "rehab":
        target = plan_json.get("target_condition") or result.get("target_condition", "")
        phase = plan_json.get("phase") or result.get("phase", "")
        if target:
            details.append(f"康复场景: {target}")
        if phase:
            details.append(f"康复阶段: {phase}")
        red_flags = plan_json.get("red_flags") or []
        if red_flags:
            details.append(f"红色信号: {'; '.join(red_flags[:2])}")

    elif domain == "diet":
        summary = plan_json.get("header_summary") or result.get("header_summary", "")
        if summary:
            details.append(f"饮食方向: {summary}")
        avoid = plan_json.get("avoid_foods") or []
        if avoid:
            foods = "; ".join(a.get("food", "") for a in avoid[:3])
            if foods:
                details.append(f"需避免: {foods}")

    elif domain == "fitness":
        goal = plan_json.get("goal") or result.get("goal", "")
        if goal:
            details.append(f"健身目标: {goal}")
        avoided = plan_json.get("avoided_exercises") or []
        if avoided:
            details.append(f"规避动作: {'; '.join(avoided[:3])}")

    return details


def _build_cross_links(
    all_findings: dict[str, dict],
    all_results: dict[str, Any],
) -> list[dict[str, str]]:
    """根据所有 findings 生成跨领域关联提示。"""
    links: list[dict[str, str]] = []

    rehab_findings = all_findings.get("rehab", {}).get("details", [])
    diet_findings = all_findings.get("diet", {}).get("details", [])
    fitness_findings = all_findings.get("fitness", {}).get("details", [])

    rehab_text = " ".join(rehab_findings).lower()
    diet_text = " ".join(diet_findings).lower()
    fitness_text = " ".join(fitness_findings).lower()

    # 康复→饮食
    if rehab_findings and diet_findings:
        injury_keywords = ("膝", "炎", "肿", "痛", "手术", "术后", "伤")
        if any(k in rehab_text for k in injury_keywords):
            links.append({
                "domains": "rehab→diet",
                "message": "康复阶段存在炎症/术后恢复需求，饮食计划已考虑抗炎和营养支持。",
            })

    # 康复→健身
    if rehab_findings and fitness_findings:
        load_keywords = ("负重", "深蹲", "跑", "跳")
        if any(k in rehab_text for k in load_keywords):
            links.append({
                "domains": "rehab→fitness",
                "message": "康复阶段存在运动限制，健身计划已规避高风险动作。",
            })

    # 饮食→健身
    if diet_findings and fitness_findings:
        weight_keywords = ("减脂", "控糖", "低脂", "热量")
        if any(k in diet_text for k in weight_keywords):
            links.append({
                "domains": "diet→fitness",
                "message": "减脂/控糖饮食与健身计划配合，可提升整体效果。",
            })

    return links


def generate_plan_stream(
    user_id: int,
    scenario_description: str = "",
    user_intent: str = "",
    selected_domains: list[str] | None = None,
):
    """对外暴露的流式编排入口。

    事件类型和 generate_plan_stream 一致,便于 UI 统一消费。
    """
    selected_domains = selected_domains or ["diet"]
    yield from _plan_stream(
        user_id=user_id,
        scenario_description=scenario_description,
        user_intent=user_intent,
        selected_domains=selected_domains,
    )


def generate_plan(
    user_id: int,
    scenario_description: str = "",
    user_intent: str = "",
    selected_domains: list[str] | None = None,
) -> dict[str, Any]:
    """同步版。"""
    final: dict[str, Any] | None = None
    for event in generate_plan_stream(
        user_id,
        scenario_description=scenario_description,
        user_intent=user_intent,
        selected_domains=selected_domains,
    ):
        if event[0] == "done":
            final = event[1]
    return final or {"ok": False, "reason": "编排流程未返回结果"}