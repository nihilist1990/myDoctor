"""康复计划服务层。

设计重点
--------
1. 康复风险高,服务层比饮食多承担一道职责:**康复依据检测**。
   档案 + 医疗记录都没有伤病/术后/疼痛线索时,允许用户用临时场景描述兜底,
   仍然没有就直接拒绝生成,而不是凭空编造。
2. 阶段(phase)由 LLM 预判,但用户可以手动覆盖,这种情况下走"重新生成"
   流程,给出新阶段对应的整套动作。
3. 持久化模式和 diet 一致:plan_text(渲染好的 Markdown) + plan_json(结构化)。

Java 开发者注意
---------------
- detect_rehab_evidence() 是典型的"业务校验"逻辑,LLM 工具/UI 都先调它,
  类似 Spring Service 里的 `validateXxx()` 方法。
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from config.settings import is_embedding_available, is_llm_available
from services.profile_service import get_profile
from services.record_service import list_records
from storage.db import get_connection, row_to_dict

logger = logging.getLogger(__name__)


# 喂给 LLM 的医疗记录上限,避免 token 爆炸
_MAX_RECORDS_FOR_CONTEXT = 6

# 用于"康复依据检测"的关键词。命中说明档案/记录里有康复线索。
_INJURY_KEYWORDS = (
    "伤", "扭", "拉伤", "撕裂", "骨折", "脱位", "术", "手术", "拉断", "断裂",
    "韧带", "半月板", "肌腱", "腱鞘", "肩袖",
    "疼", "痛", "酸痛", "酸胀", "肿胀", "麻木", "刺痛",
    "炎", "肌炎", "腱炎", "筋膜",
    "腰", "颈", "膝", "肩", "踝", "跟腱", "腕", "肘",
    "椎间盘", "突出",
    "康复", "理疗", "牵引",
)


# ============================================================
# 持久化
# ============================================================

def list_plans(user_id: int) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM rehab_plans WHERE user_id = ? "
            "ORDER BY created_at DESC, id DESC",
            (user_id,),
        ).fetchall()
    return [row_to_dict(row) for row in rows if row]


def get_plan(user_id: int, plan_id: int) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM rehab_plans WHERE id = ? AND user_id = ?",
            (plan_id, user_id),
        ).fetchone()
    return row_to_dict(row)


def save_plan(
    user_id: int,
    target_condition: str,
    phase: str,
    plan_text: str,
    safety_notes: str,
    plan_json: dict[str, Any] | None = None,
) -> int:
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO rehab_plans
                (user_id, target_condition, phase, plan_text, safety_notes, plan_json)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                target_condition,
                phase,
                plan_text,
                safety_notes,
                json.dumps(plan_json, ensure_ascii=False) if plan_json else None,
            ),
        )
        return int(cursor.lastrowid)


def delete_plan(user_id: int, plan_id: int) -> None:
    with get_connection() as conn:
        conn.execute(
            "DELETE FROM rehab_plans WHERE id = ? AND user_id = ?",
            (plan_id, user_id),
        )


def set_plan_status(user_id: int, plan_id: int, status: str, reason: str = "") -> None:
    """更新康复计划运行时状态。status ∈ active / stopped。"""
    with get_connection() as conn:
        conn.execute(
            "UPDATE rehab_plans SET status = ?, status_reason = ?, "
            "status_updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND user_id = ?",
            (status, reason or "", plan_id, user_id),
        )


# ============================================================
# 依据检测
# ============================================================

def detect_rehab_evidence(user_id: int, scenario_description: str = "") -> dict[str, Any]:
    """检查档案 + 医疗记录 + 临时场景描述里是否有康复依据。

    返回:
    {
        "has_evidence": bool,
        "from_profile": list[str],      # 档案里命中的字段
        "from_records": list[dict],     # 命中的医疗记录摘要
        "from_scenario": str,           # 用户临时场景描述(若非空)
    }

    使用粗粒度关键词匹配。学习项目阶段够用,生产环境可以升级到更智能的检测。
    """
    profile = get_profile(user_id)
    records = list_records(user_id)
    scenario_description = (scenario_description or "").strip()

    profile_hits: list[str] = []
    for field in ("injuries", "surgery_history", "contraindications"):
        value = profile.get(field) or ""
        if value and any(k in value for k in _INJURY_KEYWORDS):
            profile_hits.append(f"{field}: {value}")

    record_hits: list[dict[str, Any]] = []
    for r in records:
        haystack = " ".join(
            str(r.get(f) or "")
            for f in ("title", "ai_summary", "risk_notes", "original_text")
        )
        if any(k in haystack for k in _INJURY_KEYWORDS):
            record_hits.append(
                {
                    "id": r["id"],
                    "title": r["title"],
                    "record_type": r["record_type"],
                    "record_date": r.get("record_date"),
                    "ai_summary": r.get("ai_summary"),
                    "risk_level": r.get("risk_level"),
                }
            )

    has_evidence = bool(profile_hits or record_hits or scenario_description)
    return {
        "has_evidence": has_evidence,
        "from_profile": profile_hits,
        "from_records": record_hits,
        "from_scenario": scenario_description,
    }


# ============================================================
# 上下文组装
# ============================================================

def _summarize_records_for_rehab(records: list[dict[str, Any]]) -> str:
    """把医疗记录列表缩减成 LLM 友好的纯文本摘要。

    复用 diet_service 里的思路,但保留 risk_notes 和原始日期。
    """
    if not records:
        return "(尚无医疗记录)"

    bullets: list[str] = []
    for r in records[:_MAX_RECORDS_FOR_CONTEXT]:
        line_parts = []
        if r.get("risk_level"):
            badge = {
                "high": "[高风险]",
                "medium": "[中风险]",
                "low": "[低风险]",
            }.get(r["risk_level"], "")
            if badge:
                line_parts.append(badge)
        line_parts.append(f"#{r['id']}")
        if r.get("record_type"):
            line_parts.append(r["record_type"])
        if r.get("record_date"):
            line_parts.append(r["record_date"])
        line_parts.append(r.get("title", ""))
        head = " ".join(line_parts).strip()

        body_bits = []
        if r.get("ai_summary"):
            body_bits.append(r["ai_summary"])
        if r.get("risk_notes"):
            body_bits.append(f"风险提示: {r['risk_notes']}")
        body = "\n  ".join(body_bits) if body_bits else "(无摘要)"

        bullets.append(f"- {head}\n  {body}")

    if len(records) > _MAX_RECORDS_FOR_CONTEXT:
        bullets.append(
            f"(还有 {len(records) - _MAX_RECORDS_FOR_CONTEXT} 条记录未列出)"
        )

    return "\n".join(bullets)



def _build_rehab_knowledge_query(
    profile: dict[str, Any],
    scenario_description: str,
    user_intent: str,
) -> str:
    """根据档案/场景拼接康复知识库检索 query。"""
    parts: list[str] = []
    if scenario_description.strip():
        parts.append(scenario_description.strip())
    if user_intent.strip():
        parts.append(user_intent.strip())
    for field in ("injuries", "surgery_history", "contraindications", "lifestyle_notes"):
        value = profile.get(field)
        if value not in (None, "", 0):
            parts.append(str(value))
    parts.append("康复 运动损伤 疼痛 术后 阶段 红色信号 禁忌动作")
    return " ".join(p for p in parts if p).strip()


def _build_rehab_knowledge_context(
    profile: dict[str, Any],
    scenario_description: str,
    user_intent: str,
) -> tuple[str, list[dict[str, Any]]]:
    """检索权威康复知识库,返回 (文本上下文, 原始条目)。"""
    if not is_embedding_available():
        return "(未启用权威康复知识库检索)", []

    try:
        from agents.retrieval.knowledge_indexer import search_knowledge

        query = _build_rehab_knowledge_query(profile, scenario_description, user_intent)
        items = search_knowledge(query, k=6, domain="rehab")
        if not items:
            return "(康复知识库未检索到相关条目)", []

        lines = ["[来自权威康复知识库]"]
        for item in items:
            source = item.get("source") or "unknown"
            authority = item.get("source_authority") or "unknown"
            content = str(item.get("content") or "")[:900]
            lines.append(f"- 来源:{source}; 权威类型:{authority}; 内容:{content}")
        return "\n".join(lines), items
    except Exception as exc:  # noqa: BLE001
        logger.exception("rehab knowledge search failed: %s", exc)
        return f"(权威康复知识库检索失败:{exc})", []


def _build_case_extraction_context(
    profile: dict[str, Any],
    scenario_description: str,
    user_intent: str,
) -> dict[str, str]:
    """组装给 RehabCaseExtraction chain 的输入。"""
    def _val(field: str, default: str = "") -> str:
        v = profile.get(field)
        return str(v) if v not in (None, "", 0) else default

    return {
        "scenario_description": scenario_description.strip() or "(无)",
        "user_intent": user_intent.strip() or "(无)",
        "injuries": _val("injuries", "无"),
        "surgery_history": _val("surgery_history", "无"),
        "contraindications": _val("contraindications", "无"),
        "lifestyle_notes": _val("lifestyle_notes", "无"),
    }


def extract_rehab_case(
    profile: dict[str, Any],
    scenario_description: str,
    user_intent: str,
) -> dict[str, Any]:
    """优先用 LLM 抽取康复场景;失败时返回空 dict,由规则引擎正则 fallback。"""
    if not is_llm_available():
        return {}
    try:
        from agents.chains.rehab_case_extraction_chain import run_rehab_case_extraction

        result = run_rehab_case_extraction(
            _build_case_extraction_context(profile, scenario_description, user_intent)
        )
        return result.model_dump()
    except Exception as exc:  # noqa: BLE001
        # 覆盖了 StructuredOutputEmptyError、超时、鉴权失败等,统一 fallback 到正则
        logger.exception("rehab case extraction failed, fallback to regex: %s", exc)
        return {}



def build_rehab_context(
    user_id: int,
    scenario_description: str = "",
    user_intent: str = "",
    forced_phase: str | None = None,
    case_extraction: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """组装康复 chain 需要的 context。

    forced_phase: 如果用户在 UI 上手动选了阶段,会拼到 user_intent 里
                   作为给 LLM 的强约束(并不替换 schema 里的 phase 字段)。
    """
    profile = get_profile(user_id)

    def _val(field: str, default: str = "未填写") -> str:
        v = profile.get(field)
        return str(v) if v not in (None, "", 0) else default

    medical_summaries = _summarize_records_for_rehab(list_records(user_id))
    scenario_description = (scenario_description or "").strip() or "(无,以档案/记录为准)"
    case_extraction = case_extraction or extract_rehab_case(profile, scenario_description, user_intent)
    rehab_knowledge_context, rehab_knowledge_items = _build_rehab_knowledge_context(
        profile, scenario_description, user_intent
    )

    from services.rehab_rule_engine import (
        build_rule_engine_context,
        format_rule_engine_context_for_llm,
    )

    rule_engine = build_rule_engine_context(
        scenario_description,
        forced_phase,
        extraction=case_extraction,
    )
    rule_engine_context = format_rule_engine_context_for_llm(rule_engine)

    intent_parts: list[str] = []
    if user_intent.strip():
        intent_parts.append(user_intent.strip())
    if forced_phase:
        intent_parts.append(
            f"⚠️ 用户已选定阶段为 '{forced_phase}',phase 字段必须使用此值,"
            f"并据此重新组织 exercises / principles / progression_criteria。"
        )

    return {
        "name": _val("name"),
        "age": _val("age"),
        "gender": _val("gender"),
        "height_cm": _val("height_cm"),
        "weight_kg": _val("weight_kg"),
        "chronic_conditions": _val("chronic_conditions", "无"),
        "current_medications": _val("current_medications", "无"),
        "surgery_history": _val("surgery_history", "无"),
        "injuries": _val("injuries", "无"),
        "contraindications": _val("contraindications", "无"),
        "lifestyle_notes": _val("lifestyle_notes", "无"),
        "medical_summaries": medical_summaries,
        "rehab_knowledge_context": rehab_knowledge_context,
        "rehab_knowledge_items": rehab_knowledge_items,
        "rule_engine_context": rule_engine_context,
        "rule_engine": rule_engine,
        "case_extraction": case_extraction,
        "scenario_description": scenario_description,
        "user_intent": "\n".join(intent_parts) if intent_parts else "(无补充)",
    }



# ============================================================
# 渲染
# ============================================================

PHASE_LABELS = {
    "acute": "急性期(伤后 0-72h)",
    "subacute": "亚急性期(1-2 周)",
    "recovery": "恢复期",
    "strengthening": "强化期",
}


def _enrich_exercises_from_candidates(structured: dict[str, Any]) -> None:
    """把 exercise_library.json 里的 video_url / pose_check_rules / progression
    根据 exercise_id 反查回填到 LLM 输出的每个动作上。

    设计取舍
    --------
    - 这些字段 LLM 不需要"生成",只需要从候选动作库带出。让 LLM 输出它们
      纯属浪费 token,还容易触发 JSON 截断。
    - 现在 schema 已经把它们从 RehabExercise 里移除,由这里根据 exercise_id
      反查候选动作库统一注入,保证 UI/工具后续引用不会丢字段。
    - 原地修改 structured,不返回值。
    """
    candidates = (structured.get("rule_engine") or {}).get("candidate_exercises") or []
    if not candidates:
        return

    by_id: dict[str, dict[str, Any]] = {
        c.get("exercise_id"): c for c in candidates if c.get("exercise_id")
    }
    if not by_id:
        return

    for day in structured.get("weekly_schedule") or []:
        for ex in day.get("planned_exercises") or []:
            src = by_id.get(ex.get("exercise_id") or "")
            if not src:
                continue
            # 只补空字段,不覆盖 LLM 已经写出的内容
            if not ex.get("video_url"):
                ex["video_url"] = src.get("video_url", "")
            if not ex.get("pose_check_rules"):
                ex["pose_check_rules"] = src.get("pose_check_rules") or []
            if not ex.get("progression_note"):
                ex["progression_note"] = src.get("progression", "")


def render_plan_to_markdown(plan: dict[str, Any]) -> str:
    """把结构化 RehabPlan dict 渲染成可读 Markdown。"""
    lines: list[str] = []

    target = plan.get("target_condition") or "(未明确目标场景)"
    phase = plan.get("phase", "")
    phase_label = PHASE_LABELS.get(phase, phase)
    duration = plan.get("duration_estimate") or ""
    head_bits = [f"**针对场景**:{target}"]
    head_bits.append(f"**康复阶段**:{phase_label}")
    if duration:
        head_bits.append(f"**预计时长**:{duration}")
    lines.append(" · ".join(head_bits))

    principles = plan.get("principles") or []
    if principles:
        lines.append("\n## 本阶段原则")
        for p in principles:
            lines.append(f"- {p}")

    weekly = plan.get("weekly_schedule") or []
    if weekly:
        lines.append("\n## 每日计划")
        for day in weekly:
            lines.append(f"\n### {day.get('day','')} · {day.get('focus','')}")
            planned = day.get("planned_exercises") or []
            if planned:
                for ex in planned:
                    exercise_id = ex.get("exercise_id") or ""
                    title = ex.get("name", "")
                    if exercise_id:
                        title = f"{title} (`{exercise_id}`)"
                    lines.append(f"- **{title}**: {ex.get('sets_or_duration','')}；{ex.get('description','')}")
                    if ex.get("pain_threshold"):
                        lines.append(f"  - 疼痛标尺:{ex['pain_threshold']}")
            if day.get("monitoring"):
                lines.append(f"**监测**:{day['monitoring']}")
            stops = day.get("stop_conditions") or []
            if stops:
                lines.append("**停止条件**:" + "；".join(stops))
    elif phase == "acute":
        lines.append(
            "\n## 训练动作\n_急性期不进行训练_,以休息、冰敷、加压、抬高(RICE)为主。"
        )

    if plan.get("progression_criteria"):
        lines.append(f"\n## 进阶判定\n{plan['progression_criteria']}")

    avoid = plan.get("avoid_actions") or []
    if avoid:
        lines.append("\n## 必须避免的动作")
        for a in avoid:
            lines.append(f"- {a}")

    specialists = plan.get("recommended_specialist") or []
    if specialists:
        lines.append("\n## 建议同时寻求的专业人士")
        for s in specialists:
            lines.append(f"- {s}")

    evidence = plan.get("evidence_basis") or []
    if evidence:
        lines.append("\n## 本计划依据")
        for e in evidence:
            lines.append(f"- {e}")

    return "\n".join(lines).strip()


# ============================================================
# 生成
# ============================================================

def generate_plan(
    user_id: int,
    scenario_description: str = "",
    user_intent: str = "",
    forced_phase: str | None = None,
) -> dict[str, Any]:
    """生成一份康复计划(同步版,内部走 generate_plan_stream)。

    返回 dict:
    {
        "ok": bool,
        "reason": str | None,        # ok=False 时填,告诉用户/Agent 为什么不能生成
        "evidence": dict,            # detect_rehab_evidence 的结果,UI 用来展示
        "target_condition": str,
        "phase": str,
        "plan_text": str,            # ok=True 时是 Markdown
        "safety_notes": str,
        "plan_json": dict,
    }

    UI 需要进度条时,请直接迭代 generate_plan_stream() 消费 ("step_start"/"step_done"/"done") 事件。
    """
    final: dict[str, Any] | None = None
    for event in generate_plan_stream(
        user_id,
        scenario_description=scenario_description,
        user_intent=user_intent,
        forced_phase=forced_phase,
    ):
        if event[0] == "done":
            final = event[1]
    return final or {"ok": False, "reason": "生成流程未返回结果"}


# ============================================================
# 分步进度节点定义
# ============================================================
# 顺序 + 完成后的进度值 + 展示文案。progress 值代表"该步完成后"的百分比。
# LLM 生成步(step_generate)最耗时,故给到 95 而不是 100,让用户明确
# "还没完成就不要 100%"。
_STEPS: list[tuple[str, int, str]] = [
    ("detect", 8, "检测康复依据"),
    ("extract", 30, "AI 抽取康复场景"),
    ("knowledge", 55, "权威知识库检索"),
    ("rules", 70, "规则引擎筛选候选动作"),
    ("generate", 95, "AI 生成结构化康复计划(可能需要 60-180 秒)"),
]


def _step(key: str) -> tuple[str, int, str]:
    for k, pct, msg in _STEPS:
        if k == key:
            return k, pct, msg
    return key, 0, key


def generate_plan_stream(
    user_id: int,
    scenario_description: str = "",
    user_intent: str = "",
    forced_phase: str | None = None,
):
    """流式生成康复计划,yield 进度事件。

    事件类型:
    - ("step_start", key, pct, message)                当前步骤开始
    - ("step_done",  key, pct, message, duration_sec)  当前步骤完成
    - ("step_error", key, pct, message, reason)        当前步骤失败(整体也会结束)
    - ("done", result_dict)                            全部完成,最终结果

    UI 消费方式(示意):
        for ev in generate_plan_stream(...):
            if ev[0] == "step_start":  ...
            elif ev[0] == "step_done": ...
            elif ev[0] == "step_error": ...
            elif ev[0] == "done": final = ev[1]
    """
    import time

    from services.log_service import LogContext

    log_ctx = LogContext(
        log_type="plan_rehab_generate",
        source="康复页面",
        summary=f"康复计划生成: {scenario_description[:80] if scenario_description else '(空场景)'}",
        input_json={
            "scenario_description": scenario_description,
            "user_intent": user_intent,
            "forced_phase": forced_phase,
        },
        user_id=user_id,
    )
    log_ctx.__enter__()
    _log_ctx_exited = False

    def _finalize_log(result_dict: dict) -> None:
        nonlocal _log_ctx_exited
        if not _log_ctx_exited:
            log_ctx.set_output({
                "ok": result_dict.get("ok"),
                "target_condition": result_dict.get("target_condition"),
                "phase": result_dict.get("phase"),
                "reason": result_dict.get("reason"),
            })
            if not result_dict.get("ok"):
                log_ctx.set_error(result_dict.get("reason", "生成失败"))
            log_ctx.__exit__(None, None, None)
            _log_ctx_exited = True

    # ------------------------------------------------------------
    # Step 1: 检测康复依据(纯 DB,通常 <100ms)
    # ------------------------------------------------------------
    key, pct, msg = _step("detect")
    yield ("step_start", key, pct, msg)
    t0 = time.perf_counter()
    evidence = detect_rehab_evidence(user_id, scenario_description)
    if not evidence["has_evidence"]:
        result = {
            "ok": False,
            "reason": (
                "未在你的档案、医疗记录或本次输入中检测到伤病/术后/疼痛相关线索,"
                "无法生成康复计划。请前往 '我的档案' 填写运动伤病/手术史/禁忌字段,"
                "或在本页面 '当前场景描述' 中填写具体伤情后再试。"
            ),
            "evidence": evidence,
        }
        yield ("step_error", key, pct, msg, result["reason"])
        _finalize_log(result)
        yield ("done", result)
        return
    if not is_llm_available():
        result = {
            "ok": False,
            "reason": (
                "当前未启用 LLM,无法生成康复计划。"
                "请配置 ARK_API_KEY / ARK_MODEL 后重启应用。"
            ),
            "evidence": evidence,
        }
        yield ("step_error", key, pct, msg, result["reason"])
        _finalize_log(result)
        yield ("done", result)
        return
    yield ("step_done", key, pct, msg, time.perf_counter() - t0)

    profile = get_profile(user_id)

    # ------------------------------------------------------------
    # Step 2: LLM 结构化抽取康复场景
    # ------------------------------------------------------------
    key, pct, msg = _step("extract")
    yield ("step_start", key, pct, msg)
    t0 = time.perf_counter()
    try:
        case_extraction = extract_rehab_case(profile, scenario_description, user_intent)
    except Exception as exc:  # noqa: BLE001
        logger.exception("extract_rehab_case failed: %s", exc)
        result = {
            "ok": False,
            "reason": f"AI 抽取康复场景时出错: {exc}",
            "evidence": evidence,
        }
        yield ("step_error", key, pct, msg, str(exc))
        _finalize_log(result)
        yield ("done", result)
        return

    red_flags = case_extraction.get("red_flag_symptoms") or []
    if red_flags:
        result = {
            "ok": False,
            "reason": (
                "检测到可能需要优先就医/专业评估的红色信号,暂不生成康复动作计划。"
                "请先咨询医生或康复科/物理治疗师。"
            ),
            "evidence": evidence,
            "case_extraction": case_extraction,
            "red_flag_symptoms": red_flags,
        }
        yield ("step_error", key, pct, msg, "检测到红色信号,已阻止生成")
        _finalize_log(result)
        yield ("done", result)
        return
    yield ("step_done", key, pct, msg, time.perf_counter() - t0)

    # ------------------------------------------------------------
    # Step 3: 权威康复知识库检索(embedding + Chroma)
    # ------------------------------------------------------------
    key, pct, msg = _step("knowledge")
    yield ("step_start", key, pct, msg)
    t0 = time.perf_counter()
    scenario_for_context = (scenario_description or "").strip() or "(无,以档案/记录为准)"
    try:
        rehab_knowledge_context, rehab_knowledge_items = _build_rehab_knowledge_context(
            profile, scenario_for_context, user_intent
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("_build_rehab_knowledge_context failed: %s", exc)
        rehab_knowledge_context = f"(权威康复知识库检索失败:{exc})"
        rehab_knowledge_items = []
    yield ("step_done", key, pct, msg, time.perf_counter() - t0)

    # ------------------------------------------------------------
    # Step 4: 规则引擎(纯代码,通常 <50ms)
    # ------------------------------------------------------------
    key, pct, msg = _step("rules")
    yield ("step_start", key, pct, msg)
    t0 = time.perf_counter()
    from services.rehab_rule_engine import (
        build_rule_engine_context,
        format_rule_engine_context_for_llm,
    )

    rule_engine = build_rule_engine_context(
        scenario_description,
        forced_phase,
        extraction=case_extraction,
    )
    rule_engine_context = format_rule_engine_context_for_llm(rule_engine)
    yield ("step_done", key, pct, msg, time.perf_counter() - t0)

    # ------------------------------------------------------------
    # 组装 LLM chain 输入(不 yield,是纯字符串拼接)
    # ------------------------------------------------------------
    def _val(field: str, default: str = "未填写") -> str:
        v = profile.get(field)
        return str(v) if v not in (None, "", 0) else default

    medical_summaries = _summarize_records_for_rehab(list_records(user_id))
    intent_parts: list[str] = []
    if user_intent.strip():
        intent_parts.append(user_intent.strip())
    if forced_phase:
        intent_parts.append(
            f"⚠️ 用户已选定阶段为 '{forced_phase}',phase 字段必须使用此值,"
            f"并据此重新组织 exercises / principles / progression_criteria。"
        )

    context = {
        "name": _val("name"),
        "age": _val("age"),
        "gender": _val("gender"),
        "height_cm": _val("height_cm"),
        "weight_kg": _val("weight_kg"),
        "chronic_conditions": _val("chronic_conditions", "无"),
        "current_medications": _val("current_medications", "无"),
        "surgery_history": _val("surgery_history", "无"),
        "injuries": _val("injuries", "无"),
        "contraindications": _val("contraindications", "无"),
        "lifestyle_notes": _val("lifestyle_notes", "无"),
        "medical_summaries": medical_summaries,
        "rehab_knowledge_context": rehab_knowledge_context,
        "rehab_knowledge_items": rehab_knowledge_items,
        "rule_engine_context": rule_engine_context,
        "rule_engine": rule_engine,
        "case_extraction": case_extraction,
        "scenario_description": scenario_for_context,
        "user_intent": "\n".join(intent_parts) if intent_parts else "(无补充)",
    }

    # ------------------------------------------------------------
    # Step 5: LLM 生成结构化计划(最慢一步)
    # ------------------------------------------------------------
    key, pct, msg = _step("generate")
    yield ("step_start", key, pct, msg)
    t0 = time.perf_counter()
    try:
        from agents.chains.rehab_plan_chain import run_rehab_plan

        result_model = run_rehab_plan(context)
    except Exception as exc:  # noqa: BLE001
        # 覆盖 StructuredOutputEmptyError、超时、网络等所有错误
        logger.exception("rehab_plan_chain failed: %s", exc)
        result = {
            "ok": False,
            "reason": f"AI 生成康复计划时出错: {exc}",
            "evidence": evidence,
            "case_extraction": case_extraction,
        }
        yield ("step_error", key, pct, msg, str(exc))
        _finalize_log(result)
        yield ("done", result)
        return

    structured = result_model.model_dump()
    structured["rehab_knowledge_items"] = context.get("rehab_knowledge_items", [])
    structured["rule_engine"] = context.get("rule_engine", {})
    structured["case_extraction"] = context.get("case_extraction", {})
    _enrich_exercises_from_candidates(structured)
    plan_text = render_plan_to_markdown(structured)
    yield ("step_done", key, pct, msg, time.perf_counter() - t0)

    yield (
        "done",
        {
            "ok": True,
            "reason": None,
            "evidence": evidence,
            "target_condition": structured.get("target_condition", ""),
            "phase": structured.get("phase", ""),
            "plan_text": plan_text,
            "safety_notes": structured.get("safety_notes", ""),
            "plan_json": structured,
        },
    )
