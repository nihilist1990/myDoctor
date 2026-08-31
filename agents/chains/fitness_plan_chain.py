"""健身计划生成 chain(结构化输出版本)。"""

from __future__ import annotations

from typing import Any

from langchain_core.prompts import ChatPromptTemplate

from agents.llm import get_chat_model, invoke_structured
from agents.prompts import (
    FITNESS_PLAN_STRUCTURED_SYSTEM,
    FITNESS_PLAN_USER_TEMPLATE,
)
from agents.schemas import FitnessPlan


def build_fitness_plan_chain():
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", FITNESS_PLAN_STRUCTURED_SYSTEM),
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
            "surgery_history": profile.get("surgery_history") or "暂无",
            "injuries": options.get("injuries") or profile.get("injuries") or "暂无",
            "chronic_conditions": profile.get("chronic_conditions") or "暂无",
            "preferred_exercises": profile.get("preferred_exercises") or "无特别偏好",
            "disliked_exercises": profile.get("disliked_exercises") or "无",
            "hard_forbidden_exercises": options.get("hard_forbidden_exercises") or "(无)",
            "asymmetry_guidance": options.get("asymmetry_guidance") or "(无)",
        },
        output_name="健身计划",
    )
