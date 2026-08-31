"""Agent 的只读工具集。

设计重点
--------
1. 每个 tool 是一个被 `@tool` 装饰器包装的函数。
   - 函数签名 + docstring + 参数类型 → 自动生成 JSON Schema 发给 LLM。
   - LLM 读这些"自描述",决定要不要调用、传什么参数。
2. Tool 的命名、docstring、参数描述都是"prompt 工程"的一部分,
   写得越清楚,Agent 选工具越准。
3. 本轮只放只读工具,不暴露写操作,医疗场景写操作必须有"用户确认"环节。
4. 工具返回 string(可以是 JSON 字符串),LangChain 会自动序列化。

多用户约定
----------
- 每个工具签名带 ``config: RunnableConfig``,LangChain 在调用时会自动
  注入这个参数(不会暴露给 LLM,也不会出现在生成的 JSON Schema 里)。
- 从 ``config['configurable']['user_id']`` 拿当前登录用户;缺失直接
  RuntimeError,fail loud(防漏约定 2、3)。
- 所有 service 调用都要显式传 user_id。

Java 开发者注意
---------------
- `@tool` 装饰器有点像 Spring 的 `@Bean` + AOP:把普通函数注册为可被 Agent 调用的工具。
- docstring(三引号字符串)在 Python 里是"运行时可读"的,
  可以通过 `func.__doc__` 拿到,LangChain 就是用它生成 schema description。
- 返回 string 是有意为之:LLM 看不懂 Python 对象,但能解析 JSON 文本。
- ``config: RunnableConfig`` 类似 Spring 的 ``@RequestScope`` 注入,
  框架层自动把当前调用上下文塞进来,业务代码只负责取。
"""

from __future__ import annotations

import json
from typing import Any

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from services.profile_service import get_profile
from services.record_service import get_record, list_records


def _to_json(value: Any) -> str:
    """统一把工具返回值转成 JSON 字符串。

    `ensure_ascii=False` 是关键,否则中文会被转成 \\uXXXX,
    虽然不影响 LLM 理解,但调试时人看不懂。
    """
    return json.dumps(value, ensure_ascii=False, indent=2)


def _uid_from_config(config: RunnableConfig | None) -> int:
    """从 RunnableConfig 里拿当前用户 id;缺失直接抛错。

    在 health_agent_react / health_agent_conductor 里,
    每次调用 agent 都会把 ``configurable.user_id`` 塞进去。
    这里 fail loud,而不是回退到"匿名/admin",防止漏传导致跨用户读数据。
    """
    configurable = (config or {}).get("configurable") or {}
    uid = configurable.get("user_id")
    if uid is None:
        raise RuntimeError(
            "Agent 工具需要 config.configurable.user_id,但没拿到。"
            "请确保调用方在 RunnableConfig 中透传 user_id(E7)。"
        )
    return int(uid)


@tool
def get_user_profile_tool(config: RunnableConfig) -> str:
    """获取当前用户的健康档案,包括基础信息、医疗信息、健身偏好、饮食偏好等。

    使用场景:
    - 用户询问"我的过敏史"、"我的健身目标"、"我有什么慢性病"等
    - 给出健身/饮食建议前,需要先了解用户档案
    - 任何需要个性化回答的场景

    返回:JSON 字符串,包含档案所有字段。
    """
    uid = _uid_from_config(config)
    profile = get_profile(uid)
    # 过滤掉空字段,减少 LLM 看到的噪音
    cleaned = {k: v for k, v in profile.items() if v not in (None, "", 0)}
    if not cleaned:
        return _to_json({"warning": "用户尚未填写健康档案,请提示用户去'我的健康'页面填写。"})
    return _to_json(cleaned)


@tool
def list_recent_medical_records_tool(limit: int = 5, *, config: RunnableConfig) -> str:
    """列出最近的 N 条医疗记录(按日期倒序)。

    使用场景:
    - 用户问"最近的体检结果"、"我最近有什么记录"
    - 需要快速浏览记录概况

    参数:
    - limit: 返回的记录条数,默认 5,最大 20。

    返回:JSON 字符串,包含记录的 id、标题、类型、日期、AI 摘要、风险等级。
    """
    uid = _uid_from_config(config)
    limit = max(1, min(int(limit), 20))
    records = list_records(uid)[:limit]
    if not records:
        return _to_json({"warning": "用户尚未保存任何医疗记录。"})

    simplified = [
        {
            "id": r["id"],
            "title": r["title"],
            "record_type": r["record_type"],
            "record_date": r.get("record_date"),
            "ai_summary": r.get("ai_summary"),
            "risk_level": r.get("risk_level"),
            "urgent_warning": bool(r.get("urgent_warning")),
        }
        for r in records
    ]
    return _to_json(simplified)


@tool
def search_medical_records_tool(keyword: str, *, config: RunnableConfig) -> str:
    """根据关键词在医疗记录中模糊搜索(精确匹配 keyword in text)。

    使用场景:
    - 用户问"我之前体检血脂高吗"、"上次膝盖问题怎么诊断的"
    - 任何需要按精确关键词查找具体记录的情况

    与 `semantic_search_medical_records_tool` 的区别:
    - 本工具是字面关键词匹配,适合用户已经给出精确字眼时使用
    - 当用户问的是"语义相关"问题(例如"心血管风险"、"我最近哪些指标偏高")
      时,优先使用 semantic_search_medical_records_tool。

    参数:
    - keyword: 搜索关键词,例如"血脂"、"膝盖"、"血压"。

    返回:JSON 字符串,匹配的记录列表(标题、类型、日期、摘要中包含关键词的视为匹配)。
    """
    uid = _uid_from_config(config)
    keyword = (keyword or "").strip()
    if not keyword:
        return _to_json({"warning": "关键词不能为空。"})

    records = list_records(uid)
    matched = []
    for r in records:
        haystack = " ".join(
            str(r.get(field) or "")
            for field in ("title", "record_type", "ai_summary", "original_text", "risk_notes")
        )
        if keyword in haystack:
            matched.append(
                {
                    "id": r["id"],
                    "title": r["title"],
                    "record_type": r["record_type"],
                    "record_date": r.get("record_date"),
                    "ai_summary": r.get("ai_summary"),
                    "risk_level": r.get("risk_level"),
                }
            )
    if not matched:
        return _to_json({"info": f"未找到与 '{keyword}' 相关的医疗记录。"})
    return _to_json(matched)


@tool
def semantic_search_medical_records_tool(
    query: str, k: int = 4, *, config: RunnableConfig
) -> str:
    """对医疗记录做"语义相似度"搜索(基于向量库 RAG)。

    使用场景(优先于 search_medical_records_tool):
    - 用户的问题是"语义相关"而非精确关键词,例如:
      * "我最近的心血管风险如何"(原文可能写血脂、血压、胆固醇)
      * "有哪些关于膝关节的就诊记录"(原文可能写"右膝半月板"、"膝盖疼痛")
      * "上次医生说我饮食要注意什么"
    - 需要找"相关"而不是"匹配"的内容

    参数:
    - query: 用户的自然语言问题,直接复述用户的问法即可,不需要提取关键词。
    - k: 返回最相关的 K 个片段,默认 4,最大 8。

    返回:JSON 字符串,每个结果包含:
      record_id, title, record_type, record_date, chunk_text, chunk_index,
      relevance_score(越小越相似,Chroma 返回的距离)。

    若 RAG 未启用(未配置 embedding),返回 fallback 提示,
    此时应改用 search_medical_records_tool。
    """
    uid = _uid_from_config(config)
    query = (query or "").strip()
    if not query:
        return _to_json({"warning": "query 不能为空。"})

    from config.settings import is_embedding_available

    if not is_embedding_available():
        return _to_json(
            {
                "info": (
                    "语义检索未启用(未配置 ARK_EMBEDDING_MODEL)。"
                    "请改用 search_medical_records_tool。"
                )
            }
        )

    k = max(1, min(int(k), 8))

    try:
        from agents.retrieval.vector_store import similarity_search_with_score

        results = similarity_search_with_score(uid, query=query, k=k)
    except Exception as exc:  # noqa: BLE001
        return _to_json(
            {
                "error": f"语义检索失败: {exc}",
                "hint": "可尝试 search_medical_records_tool 退回关键词搜索。",
            }
        )

    if not results:
        return _to_json({"info": f"未在向量库中检索到与 '{query}' 相关的内容。"})

    simplified = []
    for doc, score in results:
        meta = doc.metadata or {}
        simplified.append(
            {
                "record_id": meta.get("record_id"),
                "title": meta.get("title"),
                "record_type": meta.get("record_type"),
                "record_date": meta.get("record_date"),
                "risk_level": meta.get("risk_level"),
                "chunk_index": meta.get("chunk_index"),
                "chunk_total": meta.get("chunk_total"),
                "chunk_text": doc.page_content,
                "relevance_score": float(score),
            }
        )
    return _to_json(simplified)


@tool
def get_medical_record_detail_tool(
    record_id: int, *, config: RunnableConfig
) -> str:
    """根据记录 id 获取单条医疗记录的完整内容,包括原始文本和结构化数据。

    使用场景:
    - 用户问"#3 那条记录详细内容是什么"
    - 当 list 或 search 返回了多条候选,需要进一步查看某一条的细节
    - 需要查看原始文本(摘要可能丢失细节)

    参数:
    - record_id: 医疗记录的 id(整数)。

    返回:JSON 字符串,包含该记录的所有字段;若不存在,返回 not_found
    (对"不属于当前用户"的 id 同样返回 not_found,防止 IDOR 探测)。
    """
    uid = _uid_from_config(config)
    record = get_record(uid, int(record_id))
    if not record:
        return _to_json({"not_found": True, "record_id": record_id})
    return _to_json(record)


@tool
def get_latest_posture_assessment_tool(*, config: RunnableConfig) -> str:
    """获取用户最近一次体态照片评估的结论(已确认的体态问题与左右不对称)。

    使用场景:
    - 用户问"我上次体态评估结果怎么样""我有高低肩吗""我哪边弱"
    - 生成或讨论健身/体态计划时,引用最近一次体态评估作为依据

    注意:
    - 只返回用户在评估页**手动确认**过的结论;未确认项不作为依据。
    - 若最近一条评估没有任何确认项,视为当前无确认体态问题(不回退更旧的记录)。
    - 评估本身在"我的健康 → 体态评估"页完成(聊天框不能发图)。

    返回:JSON 字符串;无评估时返回 has_assessment=false。
    """
    uid = _uid_from_config(config)
    from services.posture_assessment_service import get_latest_confirmed_context
    from services.posture_protocol_service import get_protocol

    ctx = get_latest_confirmed_context(uid)
    if not ctx:
        return _to_json(
            {
                "has_assessment": False,
                "message": "暂无已确认的体态评估,或最近一次评估没有确认任何问题。",
            }
        )

    conditions = [
        {
            "condition": c,
            "name_zh": (get_protocol(c) or {}).get("condition_name_zh", c),
        }
        for c in ctx.get("confirmed_conditions", [])
    ]
    return _to_json(
        {
            "has_assessment": True,
            "assessment_id": ctx.get("assessment_id"),
            "assessed_at": ctx.get("created_at"),
            "needs_medical_attention": ctx.get("needs_medical_attention", False),
            "concerns": ctx.get("concerns", []),
            "confirmed_conditions": conditions,
            "confirmed_asymmetry": ctx.get("confirmed_asymmetry", []),
            "summary": ctx.get("draft_summary", ""),
        }
    )


# 暴露给 Agent 的工具列表
READONLY_TOOLS = [
    get_user_profile_tool,
    list_recent_medical_records_tool,
    search_medical_records_tool,
    semantic_search_medical_records_tool,
    get_medical_record_detail_tool,
    get_latest_posture_assessment_tool,
]
