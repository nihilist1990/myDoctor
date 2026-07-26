"""体态调整计划生成 chain(结构化输出版本)。

设计
----
1. 用 with_structured_output(PosturePlan) 强制按 schema 输出。
2. 输入是 service 已组装好的字典(含 rule_engine_context 候选动作),
   chain 只关心 prompt + LLM。
3. 与 rehab_plan_chain 分离,便于以后独立演化。
"""

from __future__ import annotations

from typing import Any

from langchain_core.prompts import ChatPromptTemplate

from agents.llm import get_chat_model, invoke_structured
from agents.prompts import POSTURE_PLAN_SYSTEM, POSTURE_PLAN_USER_TEMPLATE
from agents.schemas import PosturePlan


def build_posture_plan_chain():
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", POSTURE_PLAN_SYSTEM),
            ("user", POSTURE_PLAN_USER_TEMPLATE),
        ]
    )
    llm = get_chat_model().with_structured_output(PosturePlan)
    return prompt | llm


def run_posture_plan(context: dict[str, Any]) -> PosturePlan:
    """结构化输出为空时抛 StructuredOutputEmptyError。"""
    chain = build_posture_plan_chain()
    return invoke_structured(chain, context, output_name="体态调整方案")
