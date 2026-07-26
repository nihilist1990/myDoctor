"""康复计划生成 chain(结构化输出版本)。

设计重点
--------
1. 用 with_structured_output(RehabPlan) 强制按 schema 输出,确保关键字段不漏。
2. 输入是 service 已组装好的字典,chain 只关心 prompt + LLM。
3. 不在 chain 层做依据检测,那个职责在 service 层。
"""

from __future__ import annotations

from typing import Any

from langchain_core.prompts import ChatPromptTemplate

from agents.llm import get_chat_model, invoke_structured
from agents.prompts import REHAB_PLAN_SYSTEM, REHAB_PLAN_USER_TEMPLATE
from agents.schemas import RehabPlan


def build_rehab_plan_chain():
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", REHAB_PLAN_SYSTEM),
            ("user", REHAB_PLAN_USER_TEMPLATE),
        ]
    )
    llm = get_chat_model().with_structured_output(RehabPlan)
    return prompt | llm


def run_rehab_plan(context: dict[str, Any]) -> RehabPlan:
    """根据已组装好的上下文 dict 调用 chain,返回 RehabPlan。

    context 必须包含 REHAB_PLAN_USER_TEMPLATE 中的所有 key。
    结构化输出为空时抛 StructuredOutputEmptyError。
    """
    chain = build_rehab_plan_chain()
    return invoke_structured(chain, context, output_name="康复计划")
