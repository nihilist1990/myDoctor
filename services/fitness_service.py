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
from storage.db import get_connection, row_to_dict

logger = logging.getLogger(__name__)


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
    log_ctx = LogContext(
        log_type="plan_fitness_generate",
        source="健身页面",
        summary=f"健身计划生成: {goal}",
        input_json={
            "goal": goal,
            "weekly_available_days": options.get("weekly_available_days"),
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
        plan_text = _render_plan_to_markdown(structured)
        output = {
            "goal": structured.get("goal", ""),
            "plan_text": plan_text,
            "safety_notes": structured.get("safety_notes", ""),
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