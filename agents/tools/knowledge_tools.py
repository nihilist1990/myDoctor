"""权威知识库工具。

当前包含:
- search_knowledge_base_tool:语义检索权威知识库(RAG)
- query_food_nutrition_tool:精确查询食物营养成分表

设计重点
--------
1. 语义检索用于"相关知识"召回。
2. 精确查询用于"某个食物的营养数值"这种事实型问题。
3. 两类工具并存,Agent 根据问题选择。
"""

from __future__ import annotations

import json

from langchain_core.tools import tool

from config.settings import is_embedding_available
from agents.retrieval.knowledge_indexer import find_food_by_name, search_knowledge


def _to_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


@tool
def search_knowledge_base_tool(query: str, k: int = 4, domain: str = "") -> str:
    """语义检索权威健康知识库。

    当前知识库包含:
    - nutrition:食物成分表示例、膳食指南摘要、WHO健康饮食原则摘要
    - rehab:康复安全原则、半月板术后康复协议摘要、下腰痛康复原则摘要

    使用场景:
    - 用户问"血脂高推荐哪些食物"、"控盐应该注意什么"等营养问题
    - 用户问"半月板术后怎么康复"、"腰痛运动注意什么"等康复问题
    - 需要引用权威来源,而不是凭模型记忆回答

    参数:
    - query: 自然语言查询,例如"高血脂 低饱和脂肪 高膳食纤维 食物"。
    - k: 返回条数,默认 4,最大 8。
    - domain: 可选领域过滤。传 "nutrition" 只查营养;传 "rehab" 只查康复;
      为空则全库检索。

    返回:JSON 字符串,包含 content、source、domain、source_url、营养字段和相似度分数。
    """
    query = (query or "").strip()
    domain = (domain or "").strip()
    if not query:
        return _to_json({"warning": "query 不能为空"})
    if not is_embedding_available():
        return _to_json({"warning": "Embedding 未启用,无法语义检索知识库。"})

    try:
        items = search_knowledge(query, k=max(1, min(int(k), 8)), domain=domain or None)
        return _to_json(items)
    except Exception as exc:  # noqa: BLE001
        return _to_json({"error": f"知识库检索失败: {exc}"})


@tool
def query_food_nutrition_tool(food_name: str) -> str:
    """按食物名精确查询营养成分表。

    使用场景:
    - 用户问"鸡蛋蛋白质多少"、"燕麦适合控脂吗"、"酱油钠高不高"
    - 需要明确食物的能量、蛋白质、脂肪、碳水、钠等数值

    参数:
    - food_name: 食物名称关键词。可以一次传一个或多个食物名。
      多个食物名用逗号、顿号、空格或换行分隔,例如:
      "燕麦片,糙米,红薯"。

    重要:
    - 如果你已经从 search_knowledge_base_tool 得到多个候选食物,
      **不要连续调用本工具多次**;请一次性把多个食物名放进 food_name 参数。

    返回:JSON 字符串,匹配的食物条目。数值均为每 100g 可食部的示例数据。
    """
    raw = (food_name or "").strip()
    if not raw:
        return _to_json({"warning": "food_name 不能为空"})

    # 支持多个分隔符:中文顿号、逗号、分号、空格、换行
    normalized = raw.replace("、", ",").replace(";", ",").replace("；", ",")
    normalized = normalized.replace("\n", ",").replace(" ", ",")
    names = [name.strip() for name in normalized.split(",") if name.strip()]

    results = []
    missing = []
    for name in names:
        rows = find_food_by_name(name)
        if rows:
            results.extend(rows)
        else:
            missing.append(name)

    return _to_json({
        "query": names,
        "matched": results,
        "missing": missing,
        "note": "数值均为每100g可食部的示例数据。",
    })


KNOWLEDGE_TOOLS = [
    search_knowledge_base_tool,
    query_food_nutrition_tool,
]
