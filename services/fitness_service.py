"""健身计划服务层。

设计重点
--------
1. chain 返回 FitnessPlan Pydantic 对象,service 层负责:
   - 把结构化对象渲染成 Markdown 文本 (用于 plan_text 展示)
   - 同时把完整结构化数据存为 plan_json
2. UI 仍然按 plan_text 渲染,但未来可以基于 plan_json 做日历视图、动作库链接等扩展。
3. 失败时回退到本地占位计划。
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from config.settings import is_llm_available
from services.fitness_rule_engine import (
    build_forbidden_text,
    derive_asymmetry_guidance,
    derive_constraints,
    overall_blocked,
    validate_plan,
)
from storage.db import get_connection, row_to_dict

logger = logging.getLogger(__name__)


def _collect_constraints(user_id: int, profile: dict, options: dict):
    """派生动手术/伤病禁忌。

    优先用上游(编排器/任务服务)已构建好的 HealthContext 约束——整个流程只
    派生一次;若调用方没经 PlanRequest(如 Agent 工具直调本 service),再就地
    查医疗记录 + 场景文本派生。这样安全门对三条入口(综合编排、异步任务、
    Agent 工具)都生效,且不重复查库。
    """
    precomputed = options.get("constraints")
    if precomputed is not None:
        return precomputed

    records = []
    try:
        from services.record_service import list_records

        records = list_records(user_id)
    except Exception:  # noqa: BLE001
        # 记录读取失败不应阻断生成,但手术史仍从 profile 派生
        logger.warning("fitness: 读取医疗记录失败,仅用 profile 派生禁忌", exc_info=True)

    scenario = options.get("scenario_description") or ""
    return derive_constraints(profile, records=records, scenario=scenario)


def _collect_asymmetry_guidance(user_id: int, options: dict) -> str | None:
    """从最近一次已确认体态评估派生单侧训练指令。

    与 _collect_constraints 同样的兜底策略:上游(编排器/任务服务)可通过
    options["asymmetry_findings"] 直接传入已收集好的不对称列表;若没有
    (如 Agent 工具直调),则就地查最近评估。三条入口都能拿到。
    """
    precomputed = options.get("asymmetry_findings")
    if precomputed is None:
        try:
            from services.posture_assessment_service import (
                get_latest_confirmed_context,
            )

            ctx = get_latest_confirmed_context(user_id) or {}
            precomputed = ctx.get("confirmed_asymmetry") or []
            # 近期体态评估若亮红灯,在安全提示里提醒(不 reject 健身计划)
            if ctx.get("needs_medical_attention"):
                options["_posture_red_flag_note"] = (
                    "近期体态评估提示需要医学关注("
                    + "；".join((ctx.get("concerns") or [])[:2])
                    + "),训练应在专业指导下进行,出现不适立即停止。"
                )
        except Exception:  # noqa: BLE001
            logger.warning("fitness: 读取体态评估失败,跳过单侧指导", exc_info=True)
            precomputed = []
    return derive_asymmetry_guidance(precomputed)


def _reject_result(constraints, reason_suffix: str = "") -> dict[str, Any]:
    """整体硬阻断时返回的结果(ok=False,不调 LLM)。"""
    reasons = [c.reason for c in constraints if c.severity == "hard_block"]
    if overall_blocked(constraints):
        base = (
            "检测到术后/急性期等情况,为安全起见不生成负重健身计划。"
            "请先完成对应康复计划,并经医生或物理治疗师评估后再恢复训练。"
        )
    else:
        base = (
            "在遵守手术/伤病禁忌后,没有足够的安全动作可安排。"
            "建议先完成对应康复计划,经医生或物理治疗师评估后再恢复健身训练。"
        )
    detail = " ".join(reasons)
    safety = (base + ("\n\n依据: " + detail if detail else "")) + (
        ("\n" + reason_suffix) if reason_suffix else ""
    )
    return {
        "ok": False,
        "goal": "",
        "plan_text": "",
        "safety_notes": safety,
        "plan_json": None,
        "reason": safety,
    }


def list_plans(user_id: int) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM fitness_plans WHERE user_id = ? "
            "ORDER BY created_at DESC, id DESC",
            (user_id,),
        ).fetchall()
    return [row_to_dict(row) for row in rows if row]


def save_plan(
    user_id: int,
    goal: str,
    plan_text: str,
    safety_notes: str,
    plan_json: dict[str, Any] | None = None,
) -> int:
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO fitness_plans (user_id, goal, plan_text, safety_notes, plan_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                user_id,
                goal,
                plan_text,
                safety_notes,
                json.dumps(plan_json, ensure_ascii=False) if plan_json else None,
            ),
        )
        return int(cursor.lastrowid)


def delete_plan(user_id: int, plan_id: int) -> None:
    with get_connection() as conn:
        conn.execute(
            "DELETE FROM fitness_plans WHERE id = ? AND user_id = ?",
            (plan_id, user_id),
        )


def get_plan(user_id: int, plan_id: int) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM fitness_plans WHERE id = ? AND user_id = ?",
            (plan_id, user_id),
        ).fetchone()
    return row_to_dict(row)


def _render_plan_to_markdown(plan: dict[str, Any]) -> str:
    """把结构化 FitnessPlan dict 渲染成可读 Markdown。"""
    lines = []
    lines.append(f"## 目标\n{plan.get('goal','')}")
    if plan.get("weekly_summary"):
        lines.append(f"\n## 周计划概览\n{plan['weekly_summary']}")
    lines.append("\n## 每日安排")
    for day in plan.get("days", []):
        exercises = "\n".join(f"- {e}" for e in day.get("exercises", []))
        lines.append(
            f"\n### {day.get('day','')} · {day.get('focus','')} "
            f"({day.get('duration_minutes', 0)} 分钟)\n{exercises}"
        )
    if plan.get("avoided_exercises"):
        lines.append("\n## 主动规避动作")
        lines.append("\n".join(f"- {e}" for e in plan["avoided_exercises"]))
    return "\n".join(lines).strip()


def _local_placeholder_plan(
    profile: dict[str, Any], options: dict[str, Any]
) -> dict[str, Any]:
    goal = options.get("goal") or profile.get("fitness_goal") or "综合健康管理"
    days = options.get("weekly_available_days") or profile.get("weekly_available_days") or 3
    duration = (
        options.get("session_duration_minutes")
        or profile.get("session_duration_minutes")
        or 40
    )
    injuries = options.get("injuries") or profile.get("injuries") or "暂无"
    equipment = options.get("available_equipment") or profile.get("available_equipment") or "徒手"
    forbidden_text = options.get("hard_forbidden_exercises") or ""

    plan_text = f"""
目标: {goal}
频率: 每周 {days} 天,每次约 {duration} 分钟
可用器械: {equipment}
运动限制: {injuries}

建议安排:
- 第 1 天:上肢力量 + 核心训练。
- 第 2 天:低冲击有氧。优先快走、椭圆机、骑行或游泳。
- 第 3 天:全身稳定性训练。

进阶原则:
- 每 1-2 周只增加一个变量。
- 疼痛超过 3/10 或持续加重,停止相关动作。
""".strip()

    safety_notes = "本计划仅用于一般健身参考。如果存在慢性病、明显疼痛、近期手术或医生限制运动,请先咨询医生或康复师。"
    if forbidden_text and forbidden_text != "(无)":
        safety_notes += "\n\n硬性禁忌(LLM 未启用,请自行严格规避):\n" + forbidden_text
    asym = options.get("asymmetry_guidance")
    if asym and asym != "(无)":
        safety_notes += "\n\n体态不对称修正(LLM 未启用,请自行遵循):\n" + asym
    return {
        "goal": goal,
        "plan_text": plan_text,
        "safety_notes": safety_notes,
        "plan_json": None,
    }


_STEPS: list[tuple[str, int, str]] = [
    # 健身生成只有 LLM 一步(profile 已由页面直接传入,无需读记录/查知识库),
    # 所以进度条从 0% 直接跳到 95%,不做假 assemble 步。
    ("generate", 95, "AI 生成结构化健身计划(可能需要 30-90 秒)"),
]


def _step(key: str) -> tuple[str, int, str]:
    for k, pct, msg in _STEPS:
        if k == key:
            return k, pct, msg
    return key, 0, key


def generate_plan(
    user_id: int, profile: dict[str, Any], options: dict[str, Any]
) -> dict[str, Any]:
    """生成健身计划(同步版,内部走 generate_plan_stream)。

    返回 dict:
    - goal             str
    - plan_text        str  (用于直接展示的 Markdown)
    - safety_notes     str
    - plan_json        dict | None  (结构化原始数据)

    UI 需要进度条时,直接迭代 generate_plan_stream()。
    """
    final: dict[str, Any] | None = None
    for event in generate_plan_stream(user_id, profile, options):
        if event[0] == "done":
            final = event[1]
    return final or _local_placeholder_plan(profile, options)


def generate_plan_stream(
    user_id: int, profile: dict[str, Any], options: dict[str, Any]
):
    """流式生成健身计划,yield 进度事件。

    事件类型与 rehab / diet / posture 一致:
    - ("step_start", key, pct, message)
    - ("step_done",  key, pct, message, duration_sec)
    - ("step_error", key, pct, message, reason)
    - ("done",       result_dict)
    """
    from services.log_service import LogContext

    goal = options.get("goal") or profile.get("fitness_goal") or "综合健康管理"

    # ------------------------------------------------------------
    # 安全门:从手术史/伤病/禁忌/医疗记录/场景派生硬性运动约束
    # ------------------------------------------------------------
    constraints = _collect_constraints(user_id, profile, options)
    if overall_blocked(constraints):
        rejected = _reject_result(constraints)
        log_ctx = LogContext(
            log_type="plan_fitness_generate",
            source="健身页面",
            summary=f"健身计划被安全门拦截: {goal}",
            input_json={"goal": goal, "blocked": True},
            user_id=user_id,
        )
        with log_ctx:
            log_ctx.set_output({"ok": False, "blocked": True})
            log_ctx.set_error(rejected["reason"])
        # 不 yield step_start:直接给结果,UI/worker 只关心 done
        yield ("done", rejected)
        return

    # 把禁忌文本注入 prompt(chain 从 options 读取)
    options = dict(options)
    options["hard_forbidden_exercises"] = build_forbidden_text(constraints)
    # 体态不对称单侧指导(若有最近确认评估);红灯时附安全提示
    options["asymmetry_guidance"] = _collect_asymmetry_guidance(user_id, options) or "(无)"

    log_ctx = LogContext(
        log_type="plan_fitness_generate",
        source="健身页面",
        summary=f"健身计划生成: {goal}",
        input_json={
            "goal": goal,
            "weekly_available_days": options.get("weekly_available_days"),
            "constraint_patterns": [c.pattern for c in constraints],
        },
        user_id=user_id,
    )
    log_ctx.__enter__()
    _log_ctx_exited = False

    def _finalize(result_dict: dict, ok: bool, error: str | None = None) -> None:
        nonlocal _log_ctx_exited
        if _log_ctx_exited:
            return
        log_ctx.set_output({"goal": result_dict.get("goal", ""), "ok": ok})
        if error:
            log_ctx.set_error(error)
        log_ctx.__exit__(None, None, None)
        _log_ctx_exited = True

    # ------------------------------------------------------------
    # LLM 生成结构化计划(唯一的耗时步骤)
    # ------------------------------------------------------------
    if not is_llm_available():
        key, pct, msg = _step("generate")
        yield ("step_start", key, pct, "LLM 未启用,使用占位方案")
        result = _local_placeholder_plan(profile, options)
        yield ("step_done", key, 100, "已生成占位方案", 0.0)
        _finalize(result, ok=False, error="LLM 不可用,使用占位方案")
        yield ("done", result)
        return

    key, pct, msg = _step("generate")
    yield ("step_start", key, pct, msg)
    t0 = time.perf_counter()
    try:
        from agents.chains.fitness_plan_chain import run_fitness_plan

        result_obj = run_fitness_plan(profile, options)
        structured = result_obj.model_dump()

        # 后验拦截:LLM 可能不听话,扫自由文本动作名
        screen = validate_plan(structured, constraints)
        if screen.action == "reject":
            suffix = ""
            if screen.blocked_phrases:
                suffix = "LLM 仍输出了禁忌动作: " + ", ".join(screen.blocked_phrases[:5])
            rejected = _reject_result(constraints, reason_suffix=suffix)
            yield ("step_done", key, pct, "安全门拦截", time.perf_counter() - t0)
            _finalize(rejected, ok=False, error=rejected["reason"])
            yield ("done", rejected)
            return

        plan_text = _render_plan_to_markdown(structured)
        if screen.action == "filter":
            note = "已自动剔除禁忌动作: " + ", ".join(screen.blocked_phrases[:5])
            safety = (structured.get("safety_notes", "") + "\n\n" + note).strip()
            structured["safety_notes"] = safety
        else:
            safety = structured.get("safety_notes", "")
        output = {
            "goal": structured.get("goal", ""),
            "plan_text": plan_text,
            "safety_notes": safety,
            "plan_json": structured,
        }
    except Exception as exc:  # noqa: BLE001
        # 覆盖 StructuredOutputEmptyError、超时、网络等所有错误,fallback 到本地占位
        logger.exception("fitness_plan_chain failed, fallback to local: %s", exc)
        yield ("step_error", key, pct, msg, str(exc))
        output = _local_placeholder_plan(profile, options)
        _finalize(output, ok=False, error=str(exc))
        yield ("done", output)
        return

    yield ("step_done", key, pct, msg, time.perf_counter() - t0)
    _finalize(output, ok=True)
    yield ("done", output)