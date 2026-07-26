"""饮食计划生成 chain(结构化输出版本)。

设计重点
--------
1. 用 with_structured_output(DietPlan) 强制按 schema 输出。
2. 输入是已经"组装好"的字典,组装逻辑放在 service 层(读档案 + 摘要医疗记录),
   chain 只关心 prompt + LLM。
3. 不做兜底逻辑(空档案/异常 fallback),让 service 层决定怎么降级。
"""

from __future__ import annotations

from typing import Any

from langchain_core.prompts import ChatPromptTemplate

from agents.llm import get_chat_model, invoke_structured
from agents.prompts import DIET_PLAN_SYSTEM, DIET_PLAN_USER_TEMPLATE
from agents.schemas import DietPlan


def build_diet_plan_chain():
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", DIET_PLAN_SYSTEM),
            ("user", DIET_PLAN_USER_TEMPLATE),
        ]
    )
    llm = get_chat_model().with_structured_output(DietPlan)
    return prompt | llm


def run_diet_plan(context: dict[str, Any]) -> DietPlan:
    """根据已组装好的上下文 dict 调用 chain,返回 DietPlan。

    context 必须包含 DIET_PLAN_USER_TEMPLATE 中的所有 key。
    结构化输出为空时抛 StructuredOutputEmptyError。
    """
    chain = build_diet_plan_chain()
    return invoke_structured(chain, context, output_name="饮食计划")
