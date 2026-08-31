"""主动关怀信号收集服务。

设计要点
--------
1. 只做 read + 聚合,不做写操作,不改用户数据。
2. 返回结构化 CareSignals dict,便于 UI 直接消费。
3. 严格来源:archive 状态、有明确 severity 的数据才会进 signals,不臆测。
"""

from __future__ import annotations

from typing import Any

from services.proposal_service import list_pending_proposals
from services.record_service import list_records
from services.rehab_feedback_service import analyze_plan_feedback
from services.rehab_service import list_plans as list_rehab_plans

_MAX_URGENT_RECORDS = 3
_MAX_ACTIVE_PLANS = 3

_SEVERITY_ORDER = {"info": 0, "warn": 1, "danger": 2}


def _classify_plan_signal(user_id: int, plan: dict[str, Any]) -> dict[str, Any] | None:
    """把一份计划的 analyze 结果转成关怀信号。

    返回 None 表示这份计划没有值得关怀的信号。
    """
    if (plan.get("status") or "active") == "stopped":
        # 已被用户/系统标停,展示为提醒
        return {
            "level": "warn",
            "plan_id": plan["id"],
            "target": plan.get("target_condition"),
            "message": (
                f"计划 #{plan['id']} 已暂停。"
                + (f"原因:{plan.get('status_reason','')}" if plan.get("status_reason") else "")
                + " 如已就医评估可考虑生成新计划。"
            ),
            "action_hint": "去'我的计划'页面查看,或在'生成计划'页生成新计划。",
        }

    analysis = analyze_plan_feedback(user_id, plan["id"])
    action = analysis.get("recommend_action")
    severity = analysis.get("severity", "info")

    if action == "no_data" or action == "continue":
        return None

    return {
        "level": severity,
        "plan_id": plan["id"],
        "target": plan.get("target_condition"),
        "phase": plan.get("phase"),
        "message": analysis.get("message", ""),
        "recommend_action": action,
    }


def _urgent_medical_records(user_id: int) -> list[dict[str, Any]]:
    urgent: list[dict[str, Any]] = []
    for r in list_records(user_id):
        if r.get("urgent_warning") or (r.get("risk_level") == "high"):
            urgent.append(
                {
                    "id": r["id"],
                    "title": r.get("title"),
                    "record_type": r.get("record_type"),
                    "record_date": r.get("record_date"),
                    "risk_level": r.get("risk_level"),
                    "urgent_warning": bool(r.get("urgent_warning")),
                    "ai_summary": r.get("ai_summary"),
                }
            )
        if len(urgent) >= _MAX_URGENT_RECORDS:
            break
    return urgent


def collect_care_signals(user_id: int) -> dict[str, Any]:
    """收集当前用户值得关怀的所有信号。

    返回:
    {
        "top_level": "info" | "warn" | "danger",
        "rehab_signals": [...],
        "urgent_records": [...],
        "pending_proposal_count": int,
        "greeting_hint": str,   # UI 打招呼用的默认建议
    }
    """
    rehab_signals: list[dict[str, Any]] = []
    for plan in list_rehab_plans(user_id)[:_MAX_ACTIVE_PLANS]:
        signal = _classify_plan_signal(user_id, plan)
        if signal:
            rehab_signals.append(signal)

    urgent_records = _urgent_medical_records(user_id)
    pending_count = len(list_pending_proposals(user_id))

    # 汇总最高严重度
    top_level = "info"
    for s in rehab_signals:
        if _SEVERITY_ORDER.get(s["level"], 0) > _SEVERITY_ORDER.get(top_level, 0):
            top_level = s["level"]
    if urgent_records and top_level != "danger":
        top_level = "warn"

    # 生成默认打招呼语句
    if top_level == "danger":
        greeting_hint = (
            "最近的康复反馈里出现了红色信号。建议先咨询医生或物理治疗师,"
            "并考虑暂停当前训练。"
        )
    elif rehab_signals and rehab_signals[0]["level"] == "warn":
        greeting_hint = (
            "最近训练的反馈显示可能需要退阶。要不要一起看看?"
        )
    elif urgent_records:
        greeting_hint = (
            "档案里有近期高风险的医疗记录,要不要一起复盘一下?"
        )
    elif pending_count:
        greeting_hint = (
            f"有 {pending_count} 条 AI 提议还没确认,想去处理吗?"
        )
    else:
        greeting_hint = "今天想聊聊哪方面?饮食、康复、体检解读都可以。"

    return {
        "top_level": top_level,
        "rehab_signals": rehab_signals,
        "urgent_records": urgent_records,
        "pending_proposal_count": pending_count,
        "greeting_hint": greeting_hint,
    }
