"""Plan 类工具集中放这里:饮食计划、康复计划等。

设计重点
--------
1. 区分"轻量短建议(propose_*)"和"完整结构化方案(generate_*)":
   - propose 适合对话中即时给方向,几句话即可
   - generate 适合用户明确说"给我一份完整方案",生成结构化 plan_json,
     可用于 UI 保存和历史查看
2. 所有 plan 工具不直接写入档案,只是"产出建议",由用户主动保存。
3. 工具返回 string(JSON),便于 LLM 处理和 UI 展示。

多用户约定
----------
- 每个工具签名带 ``config: RunnableConfig``(参见 readonly_tools 的说明),
  内部从 ``config.configurable.user_id`` 取当前用户 id 并传给 service。
"""

from __future__ import annotations

import json

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from agents.tools.readonly_tools import _uid_from_config
from services.diet_service import generate_plan as generate_diet_plan_service
from services.rehab_service import (
    detect_rehab_evidence,
    generate_plan as generate_rehab_plan_service,
)


def _to_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


@tool
def propose_diet_focus_tool(
    focus_area: str = "", *, config: RunnableConfig
) -> str:
    """对话中给出**短**饮食方向建议(2-3 句 + 简要要点),不生成完整计划。

    使用场景:
    - 用户问"我血脂高应该怎么吃""备孕期我饮食要注意什么"等具体场景
    - 用户暂不需要完整一周方案,只想要方向性指导

    与 generate_diet_plan_tool 的区别:
    - 这个返回的是基于档案 + 医疗记录的"短建议",适合对话快回复
    - generate_diet_plan_tool 返回完整结构化 DietPlan,适合用户明确要"完整方案"

    参数:
    - focus_area: 用户具体关注的方向,例如 "降血脂"、"备孕"、"减脂"。
      为空字符串则做综合建议。

    返回:JSON 字符串,包含 header_summary、推荐/避免食物要点、依据。
    """
    uid = _uid_from_config(config)
    result = generate_diet_plan_service(uid, user_intent=(focus_area or "").strip())
    plan_json = result.get("plan_json") or {}

    # 短建议视图:只取 header + 几条推荐/避免 + 依据,避免对话上下文太长
    rec = (plan_json.get("recommended_foods") or [])[:3]
    avoid = (plan_json.get("avoid_foods") or [])[:3]
    short = {
        "header_summary": plan_json.get("header_summary", ""),
        "recommended_foods": rec,
        "avoid_foods": avoid,
        "evidence_basis": plan_json.get("evidence_basis", []),
        # 把内部检索到的权威知识条目也返回给 Agent/UI,否则用户只看到
        # propose_diet_focus_tool,看不到它内部其实参考了知识库。
        "knowledge_items": (plan_json.get("knowledge_items") or [])[:5],
        "safety_notes": plan_json.get("safety_notes", ""),
        "hint": (
            "这是简短的方向建议。如果用户想要完整一周饮食结构,"
            "请改用 generate_diet_plan_tool。"
        ),
    }
    return _to_json(short)


@tool
def generate_diet_plan_tool(
    user_intent: str = "", *, config: RunnableConfig
) -> str:
    """生成一份**完整结构化**的饮食计划。

    使用场景:
    - 用户明确说"给我一份饮食计划""做一份完整饮食方案"
    - 用户希望保存到饮食计划页面以备后续参考

    重要约束:
    - 本工具会**自动读取**用户档案 + 最近医疗记录,不需要 LLM 显式传这些信息进来。
    - 返回的是 DietPlan 结构化数据(JSON),含 daily_pattern、推荐/避免食物、
      依据、安全提示等完整字段。
    - 这只是"生成"了计划,**不会自动保存**到饮食计划历史。如需保存,
      需要用户在饮食计划页面点击保存按钮。
    - 你在调用本工具后,应该把核心建议口头总结给用户,并提示用户:
      "完整结构化计划可以前往'饮食计划'页面保存或重新生成。"

    参数:
    - user_intent: 用户的额外补充诉求,例如 "我想低脂"、"我在备孕"、
      "最近想减重"。无补充传空字符串即可。

    返回:JSON 字符串,完整 DietPlan 结构。
    """
    uid = _uid_from_config(config)
    result = generate_diet_plan_service(uid, user_intent=(user_intent or "").strip())
    plan_json = result.get("plan_json") or {}
    return _to_json({
        "header_summary": plan_json.get("header_summary", ""),
        "daily_pattern": plan_json.get("daily_pattern", {}),
        "recommended_foods": plan_json.get("recommended_foods", []),
        "avoid_foods": plan_json.get("avoid_foods", []),
        "key_nutrients": plan_json.get("key_nutrients", []),
        "portion_guidance": plan_json.get("portion_guidance", ""),
        "safety_notes": plan_json.get("safety_notes", ""),
        "evidence_basis": plan_json.get("evidence_basis", []),
        "hint": (
            "完整计划已生成但未保存。请提示用户去'饮食计划'页面保存或调整。"
        ),
    })



# ============================================================
# 康复工具(高风险!需要更严格的依据检测)
# ============================================================

@tool
def propose_rehab_focus_tool(
    scenario_description: str = "",
    user_intent: str = "",
    *,
    config: RunnableConfig,
) -> str:
    """对话中给出**短**康复方向建议(几句话 + 关键原则 + 红色信号),不生成完整计划。

    使用场景:
    - 用户问"我膝盖最近不太舒服该怎么练""术后第几周可以慢跑"等具体场景
    - 用户暂不需要完整动作清单,只想要方向性指导

    重要约束:
    - 工具内部会先调用 detect_rehab_evidence 检测档案/记录/scenario_description
      是否含伤病/术后/疼痛线索。无依据时直接返回 ok=False,
      此时你应当**明确告诉用户**: "未检测到康复依据,请先在'我的档案'填写
      运动伤病/手术史,或在康复计划页面填写当前场景描述。" **不要**凭空给方向。

    参数:
    - scenario_description: 用户当下的临时场景描述(若用户在对话中提到具体伤情,
      把要点抽取后填这里;比如"右膝半月板术后第 4 周")。
    - user_intent: 用户额外诉求(可选)。

    返回:JSON 字符串。
    """
    uid = _uid_from_config(config)
    scenario_description = (scenario_description or "").strip()
    user_intent = (user_intent or "").strip()

    evidence = detect_rehab_evidence(uid, scenario_description)
    if not evidence["has_evidence"]:
        return _to_json({
            "ok": False,
            "reason": (
                "未检测到伤病/术后/疼痛线索。请提示用户先在档案中填写"
                "运动伤病/手术史,或提供具体的场景描述(如部位 + 类型 + 时间)。"
            ),
        })

    result = generate_rehab_plan_service(
        uid,
        scenario_description=scenario_description,
        user_intent=user_intent,
    )
    if not result.get("ok"):
        return _to_json({"ok": False, "reason": result.get("reason", "生成失败")})

    plan_json = result.get("plan_json") or {}
    # 从 weekly_schedule 汇总当阶段总动作数(schema 已去掉 exercises 兼容字段)
    exercises_count = sum(
        len(day.get("planned_exercises") or [])
        for day in (plan_json.get("weekly_schedule") or [])
    )
    short = {
        "ok": True,
        "target_condition": plan_json.get("target_condition", ""),
        "phase": plan_json.get("phase", ""),
        "principles": (plan_json.get("principles") or [])[:3],
        "exercises_count": exercises_count,
        "red_flags": (plan_json.get("red_flags") or [])[:4],
        "recommended_specialist": plan_json.get("recommended_specialist", []),
        "evidence_basis": plan_json.get("evidence_basis", []),
        "safety_notes": plan_json.get("safety_notes", ""),
        "hint": (
            "这是简短的方向建议。如果用户想要完整动作清单,"
            "请改用 generate_rehab_plan_tool。"
        ),
    }
    return _to_json(short)


@tool
def generate_rehab_plan_tool(
    scenario_description: str = "",
    user_intent: str = "",
    *,
    config: RunnableConfig,
) -> str:
    """生成一份**完整结构化**的康复计划。

    使用场景:
    - 用户明确说"给我一份康复计划""做一份完整的康复方案"
    - 用户希望保存到康复计划页面以备后续参考

    重要约束:
    - 同样会先做依据检测,无依据时直接拒绝。
    - 自动读取用户档案 + 最近医疗记录,不需要你额外查询。
    - 返回 RehabPlan 结构化 JSON,包含 phase、exercises、red_flags、
      recommended_specialist 等关键字段。
    - **不会自动保存**到历史。需要用户在康复计划页面手动保存。
    - 你在调用本工具后,必须:
      1) 把核心要点(phase / 关键动作 / 主要 red_flags / 建议找哪类医生)
         口头总结给用户;
      2) 提示用户:"完整结构化计划可以前往'康复计划'页面查看、调整阶段、
         保存或重新生成。"

    参数:
    - scenario_description: 用户当下的临时场景描述,如"右膝半月板术后第 4 周"。
    - user_intent: 额外诉求(可选)。

    返回:JSON 字符串。
    """
    uid = _uid_from_config(config)
    scenario_description = (scenario_description or "").strip()
    user_intent = (user_intent or "").strip()

    result = generate_rehab_plan_service(
        uid,
        scenario_description=scenario_description,
        user_intent=user_intent,
    )
    if not result.get("ok"):
        return _to_json({"ok": False, "reason": result.get("reason", "生成失败")})

    plan_json = result.get("plan_json") or {}
    return _to_json({
        "ok": True,
        "target_condition": plan_json.get("target_condition", ""),
        "phase": plan_json.get("phase", ""),
        "duration_estimate": plan_json.get("duration_estimate", ""),
        "principles": plan_json.get("principles", []),
        "weekly_schedule": plan_json.get("weekly_schedule", []),
        "progression_criteria": plan_json.get("progression_criteria", ""),
        "red_flags": plan_json.get("red_flags", []),
        "avoid_actions": plan_json.get("avoid_actions", []),
        "recommended_specialist": plan_json.get("recommended_specialist", []),
        "evidence_basis": plan_json.get("evidence_basis", []),
        "safety_notes": plan_json.get("safety_notes", ""),
        "hint": (
            "完整康复计划已生成但未保存。请提示用户去'康复计划'页面"
            "查看、调整阶段或保存。"
        ),
    })

# 暴露给 Agent 的 plan 工具
PLAN_TOOLS = [
    propose_diet_focus_tool,
    generate_diet_plan_tool,
    propose_rehab_focus_tool,
    generate_rehab_plan_tool,
]
