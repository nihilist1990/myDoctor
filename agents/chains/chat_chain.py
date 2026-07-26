"""AI 对话 chain。

设计重点
--------
1. Chain 是 LangChain 中最基础的概念,可以理解为"prompt -> 模型 -> 输出解析"的流水线。
2. `prompt | llm | parser` 中的 `|` 不是位运算,而是 LangChain 的管道操作符,
   等价于 Java 里的 `Function.andThen(...).andThen(...)`。
3. ChatPromptTemplate 中的占位符 `{name}` 会在 invoke 时被 dict 填充。

Java 开发者注意
---------------
- `ChatPromptTemplate.from_messages([...])` 类似手动构造一个 system + user 的消息列表。
- `StrOutputParser()` 表示把模型返回的 AIMessage 取出 .content 字符串,
  类似 `response.getBody().asText()`。
"""

from __future__ import annotations

from typing import Any

from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate

from agents.llm import get_chat_model
from agents.prompts import (
    CHAT_USER_CONTEXT_TEMPLATE,
    HEALTH_AGENT_SYSTEM_PROMPT,
)


def build_chat_chain():
    """构造一个对话 chain。

    Chain 结构: ChatPromptTemplate -> ChatModel -> StrOutputParser
    """
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", HEALTH_AGENT_SYSTEM_PROMPT),
            ("system", CHAT_USER_CONTEXT_TEMPLATE),
            ("user", "{user_message}"),
        ]
    )
    llm = get_chat_model()
    parser = StrOutputParser()
    return prompt | llm | parser


def run_chat(profile: dict[str, Any], record_count: int, user_message: str) -> str:
    """对外暴露的简单调用接口。"""
    chain = build_chat_chain()
    return chain.invoke(
        {
            "name": profile.get("name") or "用户",
            "age": profile.get("age") or "未填写",
            "gender": profile.get("gender") or "未填写",
            "fitness_goal": profile.get("fitness_goal") or "未填写",
            "training_level": profile.get("training_level") or "未填写",
            "injuries": profile.get("injuries") or "未填写",
            "chronic_conditions": profile.get("chronic_conditions") or "未填写",
            "allergies": profile.get("allergies") or "未填写",
            "current_medications": profile.get("current_medications") or "未填写",
            "diet_preferences": profile.get("diet_preferences") or "未填写",
            "record_count": record_count,
            "user_message": user_message,
        }
    )
