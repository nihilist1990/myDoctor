"""健身计划生成 chain(结构化输出版本)。"""

from __future__ import annotations

from typing import Any

from langchain_core.prompts import ChatPromptTemplate

from agents.llm import get_chat_model, invoke_structured
from agents.prompts import FITNESS_PLAN_USER_TEMPLATE
from agents.schemas import FitnessPlan

_SYSTEM = """
你是一名经验丰富的私人健身教练,熟悉康复训练原则。
你会根据用户的健康档案、目标和运动限制,生成一周训练计划。

按 schema 填写每个字段:
- goal: 直接复述训练目标
- weekly_summary: 1-2 句话整体说明
- days: 按 days 字段填入每天的训练内容,数量等于用户每周可训练天数
- safety_notes: 提示停止训练或就医的信号
- avoided_exercises: 基于运动限制主动规避的动作类别,例如"跳跃类"

要求:
- 安全优先,有运动限制时严格规避高风险动作。
- 如果用户有慢性病、近期手术或明显伤病,在 safety_notes 中明确提醒先咨询医生或康复师。
- 输出严格符合 schema,不要附加任何 schema 之外的字段或文字。
""".strip()


def build_fitness_plan_chain():
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", _SYSTEM),
            ("user", FITNESS_PLAN_USER_TEMPLATE),
        ]
    )
    llm = get_chat_model().with_structured_output(FitnessPlan)
    return prompt | llm


def run_fitness_plan(profile: dict[str, Any], options: dict[str, Any]) -> FitnessPlan:
    """结构化输出为空时抛 StructuredOutputEmptyError。"""
    chain = build_fitness_plan_chain()
    return invoke_structured(
        chain,
        {
            "goal": options.get("goal") or profile.get("fitness_goal") or "综合健康管理",
            "training_level": profile.get("training_level") or "初级",
            "weekly_available_days": options.get("weekly_available_days")
            or profile.get("weekly_available_days")
            or 3,
            "session_duration_minutes": options.get("session_duration_minutes")
            or profile.get("session_duration_minutes")
            or 40,
            "available_equipment": options.get("available_equipment")
            or profile.get("available_equipment")
            or "徒手、哑铃",
            "injuries": options.get("injuries") or profile.get("injuries") or "暂无",
            "chronic_conditions": profile.get("chronic_conditions") or "暂无",
            "preferred_exercises": profile.get("preferred_exercises") or "无特别偏好",
            "disliked_exercises": profile.get("disliked_exercises") or "无",
        },
        output_name="健身计划",
    )
