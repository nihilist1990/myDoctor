"""领域计划生成器注册表。

收口原本散在两处的 ``if domain == ...`` 分支:
- ``services/plan_orchestrator.py`` 的 ``_run_domain_agent``
- ``services/plan_task_service.py`` 的 ``_build_generator``

每个领域一个 **adapter**,把统一的 :class:`PlanRequest` 翻译成该领域 service
已有的 ``generate_plan_stream`` 调用,并把 done payload 归一化成
``{ok, plan_text, safety_notes, plan_json, ...}``。

深度不放在这里(它只是薄适配);深度在 :class:`HealthContext` 和
``fitness_rule_engine``。新增领域时在 ``RUNNERS`` 注册一项即可。

注意:进度事件元组协议保持不变
``(step_start/step_done/step_error/domain_start/domain_done/done, ...)``,
所以 ``plan_task_service._run_worker`` 的事件解析无需改动。
"""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

from services.plan_request import PlanRequest

# 领域中文标签。与 plan_task_service.DOMAIN_LABELS 保持一致;
# 在此本地定义以避免 plan_registry ↔ plan_task_service 的导入环。
DOMAIN_LABELS = {
    "fitness": "健身计划",
    "diet": "饮食计划",
    "rehab": "康复计划",
    "posture": "体态调整",
}

__all__ = ["DOMAIN_LABELS", "run_stream", "normalize_done"]


def normalize_done(domain: str, done: dict[str, Any]) -> dict[str, Any]:
    """把各 service 不同的 done payload 归一化,保证含 ok 字段。"""
    if done.get("ok") is False:
        return {
            "ok": False,
            "reason": done.get("reason") or "生成失败",
            "plan_text": done.get("plan_text", ""),
            "safety_notes": done.get("safety_notes", ""),
            "plan_json": done.get("plan_json") or {},
        }

    normalized: dict[str, Any] = {
        "ok": True,
        "plan_text": done.get("plan_text", ""),
        "safety_notes": done.get("safety_notes", ""),
        "plan_json": done.get("plan_json") or {},
    }
    # 透传领域专有字段,供 findings 提取与落库使用
    for key in ("goal", "header_summary", "target_condition", "phase", "training_level",
                "evidence", "red_flag_symptoms"):
        if key in done:
            normalized[key] = done[key]
    return normalized


def _run_rehab(req: PlanRequest) -> Generator[tuple, None, None]:
    from services.rehab_service import generate_plan_stream

    yield from generate_plan_stream(
        req.user_id,
        scenario_description=req.scenario,
        user_intent=req.user_intent,
        forced_phase=req.domain_options.get("forced_phase"),
    )


def _run_diet(req: PlanRequest) -> Generator[tuple, None, None]:
    from services.diet_service import generate_plan_stream

    yield from generate_plan_stream(req.user_id, user_intent=req.user_intent)


def _run_fitness(req: PlanRequest) -> Generator[tuple, None, None]:
    from services.fitness_service import generate_plan_stream

    profile = req.health.profile
    # 把场景/跨领域上下文塞进 options,安全门(_collect_constraints)会读取
    options = dict(req.domain_options)
    # goal 用领域显式值或档案目标;user_intent(含跨领域线索)不是 goal,
    # 单独透传,避免把一大段上下文当成训练目标。
    options.setdefault("goal", profile.get("fitness_goal", ""))
    options.setdefault("injuries", profile.get("injuries", ""))
    options.setdefault("weekly_available_days", profile.get("weekly_available_days"))
    options.setdefault("session_duration_minutes", profile.get("session_duration_minutes"))
    options.setdefault("available_equipment", profile.get("available_equipment"))
    options["scenario_description"] = req.scenario
    options["user_intent"] = req.user_intent
    # 复用编排器/任务服务已构建的手术/伤病硬禁忌,避免 service 再查一遍库;
    # Agent 工具直调 service 时 options 里没有这项,service 会自行派生(兜底)。
    options["constraints"] = req.health.surgical_constraints
    yield from generate_plan_stream(req.user_id, profile, options)


def _run_posture(req: PlanRequest) -> Generator[tuple, None, None]:
    from services.posture_service import generate_plan_stream, list_available_conditions
    from services.posture_assessment_service import get_latest_confirmed_context

    condition = req.domain_options.get("condition")
    training_level = req.domain_options.get("training_level")

    # 没有显式指定时,优先用最近一次已确认体态评估的第一个 condition 预填。
    # 多个确认项时取第一个,其余通过 user_intent 里的跨领域上下文传达。
    if not condition:
        ctx = get_latest_confirmed_context(req.user_id) or {}
        confirmed = ctx.get("confirmed_conditions") or []
        if confirmed:
            condition = confirmed[0]
        else:
            conditions = list_available_conditions()
            condition = (
                conditions[0]["condition"] if conditions else "forward_head_posture"
            )

    # 红灯评估:强制 gentle,不映射到 challenge。
    if not training_level:
        ctx = get_latest_confirmed_context(req.user_id) or {}
        if ctx.get("needs_medical_attention"):
            training_level = "gentle"
        else:
            training_level = "gentle"

    yield from generate_plan_stream(
        req.user_id,
        condition=condition,
        training_level=training_level,
        user_intent=req.user_intent,
    )


RUNNERS = {
    "rehab": _run_rehab,
    "diet": _run_diet,
    "fitness": _run_fitness,
    "posture": _run_posture,
}


def run_stream(req: PlanRequest) -> Generator[tuple, None, None]:
    """按 req.domain 调对应 runner,并归一化 done 事件。"""
    runner = RUNNERS.get(req.domain)
    if runner is None:
        yield ("done", {"ok": False, "reason": f"未知领域: {req.domain}"})
        return

    for event in runner(req):
        if event[0] == "done":
            yield ("done", normalize_done(req.domain, event[1] or {}))
        else:
            yield event
