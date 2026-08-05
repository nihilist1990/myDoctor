"""体态调整计划服务层。

设计
----
1. 与 rehab_service 相似,但更简单:
   - 没有 phase 时间推断
   - 没有红色信号硬拦截(仍在 red_flags 中提醒)
   - 没有反馈闭环(第一版保持轻量)
2. 用户显式选 condition + training_level,不做自动条件推断。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from config.settings import is_llm_available
from services.posture_protocol_service import (
    get_protocol,
    get_training_level,
    list_conditions,
)
from services.posture_rule_engine import (
    build_rule_engine_context,
    format_rule_engine_context_for_llm,
)
from services.profile_service import get_profile
from storage.db import get_connection, row_to_dict

logger = logging.getLogger(__name__)


LEVEL_LABELS = {
    "gentle": "温和入门",
    "standard": "常规训练",
    "challenge": "进阶训练",
}


# ============================================================
# 持久化
# ============================================================

def list_plans(user_id: int) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM posture_plans WHERE user_id = ? "
            "ORDER BY created_at DESC, id DESC",
            (user_id,),
        ).fetchall()
    return [row_to_dict(row) for row in rows if row]


def get_plan(user_id: int, plan_id: int) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM posture_plans WHERE id = ? AND user_id = ?",
            (plan_id, user_id),
        ).fetchone()
    return row_to_dict(row)


def save_plan(
    user_id: int,
    target_condition: str,
    training_level: str,
    plan_text: str,
    safety_notes: str,
    plan_json: dict[str, Any] | None = None,
) -> int:
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO posture_plans
                (user_id, target_condition, training_level, plan_text, safety_notes, plan_json)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                target_condition,
                training_level,
                plan_text,
                safety_notes,
                json.dumps(plan_json, ensure_ascii=False) if plan_json else None,
            ),
        )
        return int(cursor.lastrowid)


def delete_plan(user_id: int, plan_id: int) -> None:
    with get_connection() as conn:
        conn.execute(
            "DELETE FROM posture_plans WHERE id = ? AND user_id = ?",
            (plan_id, user_id),
        )


# ============================================================
# 上下文与渲染
# ============================================================

def _build_context(user_id: int, condition: str, training_level: str, user_intent: str) -> dict[str, Any]:
    profile = get_profile(user_id)
    protocol = get_protocol(condition) or {}

    rule_engine = build_rule_engine_context(condition, training_level)
    rule_engine_context = format_rule_engine_context_for_llm(rule_engine)

    def _val(field: str, default: str = "未填写") -> str:
        v = profile.get(field)
        return str(v) if v not in (None, "", 0) else default

    return {
        "name": _val("name"),
        "age": _val("age"),
        "lifestyle_notes": _val("lifestyle_notes", "无"),
        "condition": condition,
        "condition_name_zh": protocol.get("condition_name_zh", condition),
        "training_level": training_level,
        "user_intent": (user_intent or "").strip() or "(无补充)",
        "rule_engine_context": rule_engine_context,
        "rule_engine": rule_engine,
    }


def render_plan_to_markdown(plan: dict[str, Any]) -> str:
    lines: list[str] = []

    target = plan.get("target_condition") or "(未明确目标)"
    level = plan.get("training_level", "")
    level_label = LEVEL_LABELS.get(level, level)
    lines.append(f"**目标体态**:{target}  ·  **训练强度**:{level_label}")

    principles = plan.get("principles") or []
    if principles:
        lines.append("\n## 训练原则")
        for p in principles:
            lines.append(f"- {p}")

    exercises = plan.get("exercises") or []
    if exercises:
        lines.append("\n## 训练动作")
        for i, ex in enumerate(exercises, 1):
            exercise_id = ex.get("exercise_id") or ""
            title = ex.get("name", "")
            if exercise_id:
                title = f"{title} (`{exercise_id}`)"
            lines.append(f"\n### {i}. {title}")
            if ex.get("purpose"):
                lines.append(f"**目的**:{ex['purpose']}")
            if ex.get("description"):
                lines.append(f"**做法**:{ex['description']}")
            if ex.get("sets_or_duration"):
                lines.append(f"**组数/时长**:{ex['sets_or_duration']}")
            if ex.get("frequency"):
                lines.append(f"**频率**:{ex['frequency']}")
            if ex.get("pain_threshold"):
                lines.append(f"**疼痛标尺**:{ex['pain_threshold']}")

    if plan.get("daily_advice"):
        lines.append(f"\n## 日常习惯建议\n{plan['daily_advice']}")

    evidence = plan.get("evidence_basis") or []
    if evidence:
        lines.append("\n## 本计划依据")
        for e in evidence:
            lines.append(f"- {e}")

    return "\n".join(lines).strip()


# ============================================================
# 生成(分步进度节点)
# ============================================================

# 体态生成流程比 rehab 简单:没有 LLM 抽取环节,用户直接选好 condition + level。
# 顺序 + 完成后的进度值 + 展示文案。
_STEPS: list[tuple[str, int, str]] = [
    ("match", 15, "匹配体态 protocol"),
    ("rules", 35, "规则引擎筛选候选动作"),
    ("generate", 95, "AI 生成结构化体态调整方案(可能需要 30-90 秒)"),
]


def _step(key: str) -> tuple[str, int, str]:
    for k, pct, msg in _STEPS:
        if k == key:
            return k, pct, msg
    return key, 0, key


def generate_plan(
    user_id: int,
    condition: str,
    training_level: str = "gentle",
    user_intent: str = "",
) -> dict[str, Any]:
    """生成一份体态调整方案(同步版,内部走 generate_plan_stream)。

    UI 需要进度条时,请直接迭代 generate_plan_stream() 消费事件。
    """
    final: dict[str, Any] | None = None
    for event in generate_plan_stream(
        user_id,
        condition=condition,
        training_level=training_level,
        user_intent=user_intent,
    ):
        if event[0] == "done":
            final = event[1]
    return final or {"ok": False, "reason": "生成流程未返回结果"}


def generate_plan_stream(
    user_id: int,
    condition: str,
    training_level: str = "gentle",
    user_intent: str = "",
):
    """流式生成体态调整方案,yield 进度事件。

    事件类型与 rehab_service.generate_plan_stream 一致:
    - ("step_start", key, pct, message)
    - ("step_done",  key, pct, message, duration_sec)
    - ("step_error", key, pct, message, reason)
    - ("done",       result_dict)
    """
    import time

    from services.log_service import LogContext

    log_ctx = LogContext(
        log_type="plan_posture_generate",
        source="体态页面",
        summary=f"体态方案生成: {condition}",
        input_json={"condition": condition, "training_level": training_level, "user_intent": user_intent},
        user_id=user_id,
    )
    log_ctx.__enter__()
    _log_ctx_exited = False

    def _finalize(result_dict: dict) -> None:
        nonlocal _log_ctx_exited
        if not _log_ctx_exited:
            log_ctx.set_output({"ok": result_dict.get("ok"), "target_condition": result_dict.get("target_condition")})
            if not result_dict.get("ok"):
                log_ctx.set_error(result_dict.get("reason", "生成失败"))
            log_ctx.__exit__(None, None, None)
            _log_ctx_exited = True

    # Step 1: 匹配 protocol + level
    key, pct, msg = _step("match")
    yield ("step_start", key, pct, msg)
    t0 = time.perf_counter()

    protocol = get_protocol(condition)
    if not protocol:
        result = {"ok": False, "reason": f"未匹配到体态 protocol: {condition}"}
        yield ("step_error", key, pct, msg, result["reason"])
        _finalize(result)
        yield ("done", result)
        return

    level_rule = get_training_level(protocol, training_level)
    if not level_rule:
        result = {
            "ok": False,
            "reason": f"体态 protocol '{condition}' 无 level='{training_level}'",
        }
        yield ("step_error", key, pct, msg, result["reason"])
        _finalize(result)
        yield ("done", result)
        return

    if not is_llm_available():
        result = {
            "ok": False,
            "reason": (
                "当前未启用 LLM,无法生成体态调整方案。"
                "请配置 ARK_API_KEY / ARK_MODEL 后重启应用。"
            ),
        }
        yield ("step_error", key, pct, msg, result["reason"])
        _finalize(result)
        yield ("done", result)
        return
    yield ("step_done", key, pct, msg, time.perf_counter() - t0)

    # Step 2: 规则引擎筛动作
    key, pct, msg = _step("rules")
    yield ("step_start", key, pct, msg)
    t0 = time.perf_counter()
    context = _build_context(user_id, condition, training_level, user_intent)
    yield ("step_done", key, pct, msg, time.perf_counter() - t0)

    # Step 3: LLM 生成
    key, pct, msg = _step("generate")
    yield ("step_start", key, pct, msg)
    t0 = time.perf_counter()
    try:
        from agents.chains.posture_plan_chain import run_posture_plan

        result_obj = run_posture_plan(context)
        structured = result_obj.model_dump()
        structured["rule_engine"] = context.get("rule_engine", {})
        plan_text = render_plan_to_markdown(structured)
    except Exception as exc:  # noqa: BLE001
        # 覆盖 StructuredOutputEmptyError、超时、网络等所有错误
        logger.exception("posture_plan_chain failed: %s", exc)
        result = {"ok": False, "reason": f"AI 生成体态方案时出错: {exc}"}
        yield ("step_error", key, pct, msg, str(exc))
        _finalize(result)
        yield ("done", result)
        return
    yield ("step_done", key, pct, msg, time.perf_counter() - t0)

    yield ("done", {
        "ok": True,
        "reason": None,
        "target_condition": structured.get("target_condition", ""),
        "training_level": structured.get("training_level", training_level),
        "plan_text": plan_text,
        "safety_notes": structured.get("safety_notes", ""),
        "plan_json": structured,
    })




# 便捷:让 UI 一次拿到所有可选 condition
def list_available_conditions() -> list[dict[str, str]]:
    return list_conditions()
