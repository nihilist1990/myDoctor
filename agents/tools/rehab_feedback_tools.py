"""康复反馈相关的只读 Agent 工具。

设计要点
--------
- 只读:不改状态、不删除。写操作(暂停/生成退阶等)必须通过 UI 用户点击,
  避免 Agent 自行触发医疗决策。
- 返回 JSON 字符串,便于 LLM 解释。
- 每次都带 plan_id,方便 Agent 关联同一个 plan。

多用户约定
----------
- 每个工具签名带 ``config: RunnableConfig``,内部取 uid 传给 service;
  service 会自动做 ``AND user_id = ?`` 过滤(参见 rehab_feedback_service /
  rehab_service),Agent 拿不到别人的康复计划或反馈。
"""

from __future__ import annotations

import json

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from agents.tools.readonly_tools import _uid_from_config
from services.rehab_feedback_service import (
    analyze_plan_feedback,
    list_feedback,
    summarize_plan_feedback,
)
from services.rehab_service import list_plans


def _to_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


@tool
def list_recent_rehab_plans_tool(limit: int = 3, *, config: RunnableConfig) -> str:
    """列出最近的 N 份康复计划(不含 plan_json/plan_text,只返回概要)。

    使用场景:
    - 用户问"我上一次的康复计划是什么"、"我最近有几份康复计划"
    - Agent 决定要查询哪份计划的反馈时,先用它拿 plan_id

    参数:
    - limit: 返回的康复计划条数,默认 3,最大 10。

    返回:JSON 字符串,包含 id / target_condition / phase / status / created_at。
    """
    uid = _uid_from_config(config)
    limit = max(1, min(int(limit), 10))
    plans = list_plans(uid)[:limit]
    simplified = [
        {
            "id": p["id"],
            "target_condition": p.get("target_condition"),
            "phase": p.get("phase"),
            "status": p.get("status") or "active",
            "status_reason": p.get("status_reason") or "",
            "created_at": p.get("created_at"),
        }
        for p in plans
    ]
    if not simplified:
        return _to_json({"info": "用户当前没有已保存的康复计划。"})
    return _to_json(simplified)


@tool
def get_rehab_plan_feedback_summary_tool(
    plan_id: int, *, config: RunnableConfig
) -> str:
    """获取指定康复计划的反馈汇总和趋势建议。

    使用场景:
    - 用户提到"我最近训练情况"、"我康复怎么样了"、"膝盖还疼吗"
    - Agent 需要判断该 plan 是否需要退阶/进阶/就医

    参数:
    - plan_id: 康复计划 id,可先用 list_recent_rehab_plans_tool 拿到。

    返回:JSON 字符串,包含 total/counts/最近反馈 + 计划级 recommend_action/severity/message。
    """
    uid = _uid_from_config(config)
    summary = summarize_plan_feedback(uid, int(plan_id))
    analysis = analyze_plan_feedback(uid, int(plan_id))
    return _to_json({
        "plan_id": int(plan_id),
        "summary": summary,
        "analysis": analysis,
    })


@tool
def list_rehab_plan_feedback_tool(
    plan_id: int, limit: int = 8, *, config: RunnableConfig
) -> str:
    """列出指定康复计划最近若干条反馈明细。

    使用场景:
    - 用户问"我上周哪天最疼"、"我最近哪个动作难度最大"
    - Agent 需要引用具体记录支撑回答

    参数:
    - plan_id: 康复计划 id
    - limit: 最多返回条数,默认 8,最大 30。倒序取最近的。

    返回:JSON 字符串,包含 day/exercise/completed/pain_score/swelling/difficulty/notes/created_at。
    """
    uid = _uid_from_config(config)
    limit = max(1, min(int(limit), 30))
    items = list_feedback(uid, int(plan_id))
    items = items[-limit:] if items else []
    if not items:
        return _to_json({"info": f"计划 #{plan_id} 目前没有反馈记录。"})
    simplified = [
        {
            "id": it["id"],
            "day": it.get("day"),
            "exercise_id": it.get("exercise_id"),
            "exercise_name": it.get("exercise_name"),
            "completed": bool(it.get("completed")),
            "pain_score": it.get("pain_score"),
            "swelling": bool(it.get("swelling")),
            "difficulty": it.get("difficulty"),
            "notes": it.get("notes"),
            "created_at": it.get("created_at"),
        }
        for it in items
    ]
    return _to_json(simplified)


REHAB_FEEDBACK_TOOLS = [
    list_recent_rehab_plans_tool,
    get_rehab_plan_feedback_summary_tool,
    list_rehab_plan_feedback_tool,
]
