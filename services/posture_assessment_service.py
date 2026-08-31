"""体态照片评估的多轮人机回环状态机服务。

架构(详见 memory: posture-photo-vlm-feature)
---------------------------------------------
    三张预处理图
       → vlm_observe(VLM 只客观描述)
       → llm_decide(结合病史研判;三选一:ask_user / vlm_focus / draft)
       → (ask_user 暂停等用户;vlm_focus 自动复查再研判)
       → draft 交用户确认 → 落库

本模块是**纯逻辑编排**,不 import streamlit:
- VLM/LLM 调用走 ``agents.chains.posture_assessment_chain``;
- 图片字节只存在会话对象的内存里,不进 DB;
- 持久化只存结构化文本结论 + transcript。

硬护栏(写死,不靠 LLM 自觉):
- ask_user + vlm_focus 合计最多 ``MAX_TOTAL_ROUNDS=6``;
- vlm_focus 最多 ``MAX_VLM_FOCUS=2``;
- 到顶强制 draft,并标注"信息有限";
- 红灯(VLM 客观体征 OR LLM 研判 needs_medical_attention)立即终止,不推荐训练;
- 衣着保守:VLM 标 loose/covered 的部位,draft 里的不对称强制 indeterminate。

Java 开发者注意
---------------
- 用一个普通类保存会话状态,UI(Streamlit)把它放进 ``st.session_state``,
  每次 rerun 调用同一个对象的方法,类似一个有状态的 service bean。
- ``yield`` 这里只用于给 UI 报进度事件,不是生成器式的计划流。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from agents.chains.posture_assessment_chain import (
    run_llm_decide,
    run_vlm_observe,
)
from agents.schemas import (
    DraftAssessment,
    LLMDecision,
)
from config.settings import is_llm_available, is_vision_available
from services.log_service import LogContext
from services.posture_protocol_service import load_protocols
from services.profile_service import get_profile
from services.record_service import list_records as list_medical_records
from storage.db import get_connection, row_to_dict

logger = logging.getLogger(__name__)

# 交互成本硬上限
MAX_TOTAL_ROUNDS = 6
MAX_VLM_FOCUS = 2

# 会话所处阶段
STATE_AWAITING_USER = "awaiting_user"
STATE_READY_DRAFT = "ready_draft"
STATE_RED_FLAG = "red_flag"
STATE_LIMIT_REACHED = "limit_reached"
STATE_ERROR = "error"


@dataclass
class PendingQuestion:
    question: str
    reason: str
    options: list[str] = field(default_factory=list)


@dataclass
class AssessmentSession:
    """一次体态评估的内存会话(图片字节只活在这里)。"""

    user_id: int
    images: dict[str, bytes]  # front/side/back → 预处理后 JPEG
    observations: list[dict] = field(default_factory=list)  # 各次 VLM 观察(dict)
    transcript: list[dict] = field(default_factory=list)  # 全过程记录
    qa_pairs: list[dict] = field(default_factory=list)
    focus_count: int = 0
    round_count: int = 0
    state: str = ""
    pending_question: PendingQuestion | None = None
    draft: DraftAssessment | None = None
    red_flag: bool = False
    concerns: list[str] = field(default_factory=list)
    limit_note: str = ""
    error: str = ""

    # ----- 序列化:持久化时需要的部分(不含图片) -----
    def to_record(self) -> dict[str, Any]:
        return {
            "observation": self.observations,
            "draft": self.draft.model_dump() if self.draft else None,
            "transcript": self.transcript,
            "confirmed_conditions": None,  # 由确认环节填
            "confirmed_asymmetry": None,
            "needs_medical_attention": self.red_flag
            or bool(self.draft and self.draft.needs_medical_attention),
            "concerns": self.concerns,
        }


# ============================================================
# 上下文构建(纯数据,不调 LLM)
# ============================================================

def build_medical_context(user_id: int) -> str:
    """从档案 + 最近 5 条医疗记录拼装病史摘要给 LLM。"""
    profile = get_profile(user_id) or {}
    lines: list[str] = []

    def _add(label: str, key: str) -> None:
        v = profile.get(key)
        if v not in (None, "", 0):
            lines.append(f"- {label}:{v}")

    _add("年龄", "age")
    _add("性别", "gender")
    _add("健身目标", "fitness_goal")
    _add("训练水平", "training_level")
    _add("运动限制/伤病", "injuries")
    _add("手术史", "surgery_history")
    _add("慢性病", "chronic_conditions")
    _add("禁忌", "contraindications")
    _add("过敏史", "allergies")
    _add("当前用药", "current_medications")
    _add("生活方式备注", "lifestyle_notes")

    records = list_medical_records(user_id)[:5]
    for r in records:
        title = r.get("title", "")
        summary = (r.get("ai_summary") or "")[:120]
        risk = r.get("risk_notes") or ""
        lines.append(f"- 医疗记录 #{r.get('id')}: {title}｜{summary}｜{risk}")

    return "\n".join(lines) if lines else "(用户档案与医疗记录均为空)"


def build_knowledge_context() -> str:
    """静态科普:每个 condition 的常见特征/自查/常见原因(不调 LLM)。"""
    lines: list[str] = []
    for p in load_protocols():
        lines.append(f"■ {p.get('condition_name_zh')}({p.get('condition')})")
        for label, key in (
            ("常见特征", "common_features"),
            ("自查", "self_check"),
            ("常见原因", "common_causes"),
        ):
            items = p.get(key) or []
            if items:
                lines.append(f"  {label}:" + "；".join(items))
    return "\n".join(lines)


def _format_observations(observations: list[dict]) -> str:
    if not observations:
        return "(无)"
    parts: list[str] = []
    for idx, obs in enumerate(observations, 1):
        prefix = f"[第{idx}次观察"
        if obs.get("focus_instruction"):
            prefix += f"·复查:{obs['focus_instruction']}"
        prefix += "]"
        parts.append(prefix)
        for o in obs.get("items", []):
            parts.append(
                f"- ({o.get('view')}/{o.get('body_part')}, 衣着={o.get('clothing')}): "
                f"{o.get('neutral_description')}"
                + (f"｜关注体征:{'；'.join(o.get('visible_concern_signs', []))}"
                   if o.get("visible_concern_signs") else "")
            )
        if obs.get("global_concerns"):
            parts.append(f"  整体关注:{'；'.join(obs['global_concerns'])}")
        if obs.get("photo_quality_note"):
            parts.append(f"  画质说明:{obs['photo_quality_note']}")
    return "\n".join(parts)


def _format_qa(qa_pairs: list[dict]) -> str:
    if not qa_pairs:
        return ""
    return "\n".join(f"Q: {qa['question']}\nA: {qa['answer']}" for qa in qa_pairs)


def _collect_vlm_concerns(observations: list[dict]) -> list[str]:
    """汇总所有 VLM 观察中客观可见的关注体征。"""
    concerns: list[str] = []
    for obs in observations:
        for o in obs.get("items", []):
            for sign in o.get("visible_concern_signs", []) or []:
                concerns.append(sign)
        for sign in obs.get("global_concerns", []) or []:
            concerns.append(sign)
    return concerns


def _enforce_clothing_guardrails(draft: DraftAssessment, observations: list[dict]) -> DraftAssessment:
    """后端二次校验:衣着遮挡部位的不对称强制 indeterminate(不靠 LLM 自觉)。

    从所有 VLM 观察里找某 body_part 最可靠(最不遮挡)的衣着状态;
    若最可靠仍是 loose/covered/unknown,把该不对称降级。
    """
    # 收集每个部位出现过的最"暴露"衣着等级(数值越小越可见)
    rank = {"skin": 0, "fitted": 1, "unknown": 2, "loose": 3, "covered": 4}
    best_clothing: dict[str, str] = {}
    for obs in observations:
        for o in obs.get("items", []):
            bp = (o.get("body_part") or "").lower()
            if not bp:
                continue
            cloth = o.get("clothing") or "unknown"
            current = best_clothing.get(bp, "unknown")
            if rank.get(cloth, 2) < rank.get(current, 2):
                best_clothing[bp] = cloth

    for asym in draft.asymmetry_findings:
        bp = (asym.body_part or "").lower()
        cloth = best_clothing.get(bp, "unknown")
        if cloth in ("loose", "covered", "unknown"):
            asym.clothing = cloth  # type: ignore[assignment]
            asym.magnitude = "unknown"
            asym.larger_side = "unknown"
            asym.underdeveloped_side = "unknown"
            if asym.likely_cause != "medical_concern":
                asym.likely_cause = "indeterminate"
            asym.confidence = min(asym.confidence, 0.3)
            if not asym.reason:
                asym.reason = "该部位衣着遮挡或观察不足,无法可靠判断不对称,标记为 indeterminate。"
    return draft


# ============================================================
# 会话驱动
# ============================================================

def _append_observation(
    session: AssessmentSession, obs: VLMObservation, focus_instruction: str
) -> None:
    session.observations.append(
        {
            "focus_instruction": focus_instruction,
            "items": [o.model_dump() for o in obs.observations],
            "global_concerns": list(obs.global_concerns),
            "photo_quality_note": obs.photo_quality_note,
        }
    )
    session.transcript.append(
        {
            "type": "vlm_focus" if focus_instruction else "vlm_observe",
            "instruction": focus_instruction,
            "global_concerns": list(obs.global_concerns),
            "photo_quality_note": obs.photo_quality_note,
        }
    )


def _decide_once(session: AssessmentSession) -> LLMDecision:
    round_info = (
        f"当前已用交互轮次:{session.round_count}/{MAX_TOTAL_ROUNDS};"
        f"视觉复查:{session.focus_count}/{MAX_VLM_FOCUS}。"
    )
    with LogContext(
        log_type="posture_assess_llm",
        source="体态评估",
        summary="LLM 体态研判决策",
        input_json={
            "round": session.round_count,
            "focus_count": session.focus_count,
            "qa_count": len(session.qa_pairs),
        },
        user_id=session.user_id,
    ) as log_ctx:
        decision = run_llm_decide(
            observations_text=_format_observations(session.observations),
            qa_transcript_text=_format_qa(session.qa_pairs),
            focus_observations_text="",  # 已合并进 observations
            medical_context=build_medical_context(session.user_id),
            knowledge_context=build_knowledge_context(),
            round_info=round_info,
        )
        log_ctx.set_output(
            {"action": decision.action, "question": decision.question}
        )
    session.transcript.append(
        {
            "type": "decision",
            "action": decision.action,
            "question": decision.question,
            "focus_body_part": decision.focus_body_part,
            "focus_instruction": decision.focus_instruction,
        }
    )
    return decision


def _finalize_draft(session: AssessmentSession, decision: LLMDecision) -> None:
    draft = decision.draft
    if draft is None:
        # LLM 说 draft 却没给内容,构造一个空草案兜底
        draft = DraftAssessment(summary="研判未能形成有效结论,建议补充照片或咨询专业人士。")

    draft = _enforce_clothing_guardrails(draft, session.observations)

    # 红灯取或:VLM 客观体征 或 LLM 研判
    vlm_concerns = _collect_vlm_concerns(session.observations)
    red_flag = bool(vlm_concerns) or draft.needs_medical_attention
    if vlm_concerns and not draft.concerns:
        draft.concerns = vlm_concerns
    if red_flag:
        draft.needs_medical_attention = True
        draft.suggested_training_level = "none"

    session.draft = draft
    session.red_flag = red_flag
    session.concerns = list(draft.concerns) + [
        c for c in vlm_concerns if c not in draft.concerns
    ]
    session.transcript.append(
        {
            "type": "draft",
            "needs_medical_attention": red_flag,
            "concerns": session.concerns,
            "summary": draft.summary,
        }
    )
    session.state = STATE_RED_FLAG if red_flag else STATE_READY_DRAFT


def _force_limit_draft(session: AssessmentSession, reason: str) -> None:
    """到轮次上限时强制出一个保守草案。"""
    session.limit_note = reason
    draft = DraftAssessment(
        summary=(
            "已达到交互轮次上限,基于现有信息给出保守研判;信息有限,"
            "建议在光线充足、衣着合适(紧身或赤膊)的条件下重拍,或咨询专业人士。"
        ),
        needs_medical_attention=bool(_collect_vlm_concerns(session.observations)),
        suggested_training_level="gentle",
    )
    decision = LLMDecision(action="draft", draft=draft)
    session.transcript.append({"type": "limit", "reason": reason})
    _finalize_draft(session, decision)
    session.state = STATE_LIMIT_REACHED if not session.red_flag else STATE_RED_FLAG


def _run_loop(session: AssessmentSession) -> None:
    """内部循环:反复研判直到需要问用户、出草案、红灯或触顶。"""
    while True:
        if session.round_count >= MAX_TOTAL_ROUNDS:
            _force_limit_draft(session, f"达到总交互轮次上限 {MAX_TOTAL_ROUNDS}")
            return

        decision = _decide_once(session)

        if decision.action == "draft":
            _finalize_draft(session, decision)
            return

        if decision.action == "ask_user":
            session.round_count += 1
            session.pending_question = PendingQuestion(
                question=decision.question.strip() or "请补充更多信息",
                reason=decision.question_reason,
                options=list(decision.options or []),
            )
            session.state = STATE_AWAITING_USER
            return

        if decision.action == "vlm_focus":
            if session.focus_count >= MAX_VLM_FOCUS:
                # 复查次数用尽:记一笔并继续让 LLM 决策(它应改 ask_user/draft)。
                # 这里也消耗一轮,防止 LLM 固执地反复要求复查导致死循环,
                # 最终由 MAX_TOTAL_ROUNDS 兜底强制草案。
                session.round_count += 1
                session.transcript.append(
                    {"type": "focus_skipped", "reason": "vlm_focus 已达上限"}
                )
                continue
            session.round_count += 1
            session.focus_count += 1
            focus_instruction = (
                f"{decision.focus_body_part}({decision.focus_view}): "
                f"{decision.focus_instruction}"
            ).strip()
            with LogContext(
                log_type="posture_assess_vlm",
                source="体态评估",
                summary="VLM 体态复查",
                input_json={"focus_instruction": focus_instruction},
                user_id=session.user_id,
            ):
                obs = run_vlm_observe(
                    session.images, focus_instruction=focus_instruction
                )
            _append_observation(session, obs, focus_instruction)
            continue

        # 未知 action,防御性兜底
        session.state = STATE_ERROR
        session.error = f"LLM 返回了未知决策: {decision.action}"
        return


def start_session(user_id: int, images: dict[str, bytes]) -> AssessmentSession:
    """创建并启动一次评估会话:首轮 VLM 观察后进入研判循环。"""
    session = AssessmentSession(user_id=user_id, images=dict(images))

    if not is_vision_available():
        session.state = STATE_ERROR
        session.error = "未配置视觉模型(ARK_VISION_MODEL),无法进行体态拍照评估。"
        return session
    if not is_llm_available():
        session.state = STATE_ERROR
        session.error = "未配置文本 LLM,无法进行体态研判。"
        return session

    try:
        with LogContext(
            log_type="posture_assess_vlm",
            source="体态评估",
            summary="VLM 首轮体态观察",
            user_id=user_id,
        ):
            obs = run_vlm_observe(images)
        _append_observation(session, obs, focus_instruction="")

        # VLM 一上来就报严重客观体征,仍交给 LLM 研判一次(它会出红灯 draft),
        # 但不浪费多轮——_finalize_draft 会取或。
        _run_loop(session)
    except Exception as exc:  # noqa: BLE001
        logger.exception("posture assessment failed: %s", exc)
        session.state = STATE_ERROR
        session.error = f"评估过程出错:{exc}"
    return session


def submit_user_answer(session: AssessmentSession, answer: str) -> None:
    """用户回答了 pending_question 后,记录答案并继续研判循环。"""
    if session.state != STATE_AWAITING_USER or not session.pending_question:
        return
    answer = (answer or "").strip()
    if not answer:
        return
    qa = {
        "question": session.pending_question.question,
        "reason": session.pending_question.reason,
        "answer": answer,
    }
    session.qa_pairs.append(qa)
    session.transcript.append({"type": "ask_user", **qa})
    session.pending_question = None
    try:
        _run_loop(session)
    except Exception as exc:  # noqa: BLE001
        logger.exception("posture assessment loop failed: %s", exc)
        session.state = STATE_ERROR
        session.error = f"评估过程出错:{exc}"


# ============================================================
# 持久化
# ============================================================

def save_assessment(
    user_id: int,
    session: AssessmentSession,
    confirmed_conditions: list[str],
    confirmed_asymmetry: list[dict],
    notes: str = "",
) -> int:
    """用户确认后落库。confirmed_* 是用户勾选的子集。"""
    record = session.to_record()
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO posture_assessments
                (user_id, needs_medical_attention, concerns_json,
                 observation_json, draft_json,
                 confirmed_conditions_json, confirmed_asymmetry_json,
                 transcript_json, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                1 if record["needs_medical_attention"] else 0,
                json.dumps(record["concerns"], ensure_ascii=False),
                json.dumps(record["observation"], ensure_ascii=False),
                json.dumps(record["draft"], ensure_ascii=False),
                json.dumps(confirmed_conditions, ensure_ascii=False),
                json.dumps(confirmed_asymmetry, ensure_ascii=False),
                json.dumps(record["transcript"], ensure_ascii=False),
                notes,
            ),
        )
        return int(cursor.lastrowid)


def list_assessments(user_id: int, limit: int = 50) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM posture_assessments WHERE user_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
    result = []
    for row in rows:
        d = row_to_dict(row)
        for key in (
            "concerns_json",
            "observation_json",
            "draft_json",
            "confirmed_conditions_json",
            "confirmed_asymmetry_json",
            "transcript_json",
        ):
            d[key] = _loads(d.get(key))
        result.append(d)
    return result


def get_latest_assessment(user_id: int) -> dict[str, Any] | None:
    """最近一条评估(按时间倒序第一条,无论有无确认项)。"""
    rows = list_assessments(user_id, limit=1)
    return rows[0] if rows else None


def get_latest_confirmed_context(user_id: int) -> dict[str, Any] | None:
    """供 enrich_context 注入:读最近一条评估,提炼已确认的体态/不对称线索。

    返回 None 表示没有可用的已确认评估(最近一条一个都没确认也算无)。
    """
    latest = get_latest_assessment(user_id)
    if not latest:
        return None
    conditions = latest.get("confirmed_conditions_json") or []
    asymmetries = latest.get("confirmed_asymmetry_json") or []
    red_flag = bool(latest.get("needs_medical_attention"))
    # 无确认项 = 不作为训练依据;但红灯是安全信号(医疗关注),优先级高于
    # "无确认不注入"约定——即使一项没确认,也要把就医顾虑透传给下游。
    if not conditions and not asymmetries and not red_flag:
        return None
    return {
        "assessment_id": latest["id"],
        "created_at": latest.get("created_at"),
        "needs_medical_attention": bool(latest.get("needs_medical_attention")),
        "concerns": latest.get("concerns_json") or [],
        "confirmed_conditions": conditions,
        "confirmed_asymmetry": asymmetries,
        "draft_summary": (latest.get("draft_json") or {}).get("summary", ""),
        "transcript": latest.get("transcript_json") or [],
    }


def delete_assessment(user_id: int, assessment_id: int) -> None:
    with get_connection() as conn:
        conn.execute(
            "DELETE FROM posture_assessments WHERE id = ? AND user_id = ?",
            (assessment_id, user_id),
        )


def _loads(value: Any) -> Any:
    if not value:
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value
