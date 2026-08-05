"""体态调整相关的 Agent 工具。

设计要点
--------
- 与 rehab 相似的"提议短建议 / 生成完整方案"两级工具。
- 体态是**非医学诊断**方向,工具描述里明确让 Agent 谨慎使用,并对
  可能的红色信号推给康复/就医方向。
- generate_posture_plan_tool **不自动保存**,只把结构化方案返回,
  由用户在页面上手动保存。

多用户约定
----------
- 每个工具签名带 ``config: RunnableConfig``,内部从
  ``config.configurable.user_id`` 取 uid 并传给 service。
"""

from __future__ import annotations

import json

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from agents.tools.readonly_tools import _uid_from_config
from services.posture_protocol_service import list_conditions
from services.posture_service import (
    LEVEL_LABELS,
    generate_plan as generate_posture_plan_service,
)


_ALLOWED_LEVELS = set(LEVEL_LABELS.keys())


def _to_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def _resolve_condition(text: str) -> str | None:
    """把用户描述里的关键词映射到体态 protocol 的 condition。

    使用简单启发式:
    - 头前引 / 颈椎前倾 / 乌龟颈 → forward_head_posture
    - 圆肩 / 含胸 / 驼背 → rounded_shoulder_kyphosis
    - 骨盆前倾 / 塌腰 / 翘臀 → anterior_pelvic_tilt
    - 扁平足 / 平足 / 足弓塌陷 / 内翻 → flat_foot_and_pronation
    """
    t = (text or "").strip()
    if not t:
        return None
    if any(k in t for k in ("头前引", "颈椎前倾", "乌龟颈", "颈前倾", "forward head")):
        return "forward_head_posture"
    if any(k in t for k in ("圆肩", "含胸", "驼背", "kyphosis", "rounded shoulder")):
        return "rounded_shoulder_kyphosis"
    if any(k in t for k in (
        "骨盆前倾", "骨盆向前", "塌腰", "翘臀", "anterior pelvic tilt", "APT",
    )):
        return "anterior_pelvic_tilt"
    if any(k in t for k in (
        "扁平足", "平足", "足弓塌陷", "足弓下陷", "足内翻", "足踝旋前",
        "flat foot", "pronation",
    )):
        return "flat_foot_and_pronation"
    return None


@tool
def list_posture_conditions_tool() -> str:
    """列出可用的体态调整方向。

    使用场景:
    - 用户第一次问体态问题,想知道能调整哪些
    - Agent 想确认某个说法(如"驼背")对应的正式 condition

    返回:JSON 字符串,包含每个 condition 的 condition/condition_name_zh/body_part。
    """
    # 这个工具是"列表 protocol",不接触用户数据,不需要 user_id
    return _to_json(list_conditions())


@tool
def propose_posture_focus_tool(
    topic: str, user_intent: str = "", *, config: RunnableConfig
) -> str:
    """对话中给出**短**体态调整方向(默认 gentle 强度),不生成完整方案。

    使用场景:
    - 用户问"驼背该怎么练""颈前倾有什么好办法"等对话中的方向性问题
    - 暂时不需要完整训练方案,只想要方向性指导

    重要约束:
    - 内部会调用体态方案生成服务(gentle 强度),再截取头几个动作 + 原则 + 红色信号
    - 若无法识别 topic 对应的体态 condition,会返回 ok=False,你应当提示用户
      使用更明确的关键词(例如"含胸驼背/头前引")
    - 不适合作为医学诊断,发现红色信号应引导用户就医

    参数:
    - topic: 用户提到的体态关键词,例如"驼背"、"颈椎前倾"、"含胸"
    - user_intent: 用户补充诉求,可为空

    返回:JSON 字符串。
    """
    uid = _uid_from_config(config)
    condition = _resolve_condition(topic)
    if not condition:
        return _to_json({
            "ok": False,
            "reason": (
                "未能识别为已支持的体态 condition。请使用更明确的关键词,例如"
                "'头前引 / 颈椎前倾'、'含胸驼背 / 圆肩'、'骨盆前倾'、'扁平足 / 足弓塌陷',"
                "或者引导用户在'体态调整'页面直接选择。"
            ),
            "supported_conditions": list_conditions(),
        })

    result = generate_posture_plan_service(
        uid,
        condition=condition,
        training_level="gentle",
        user_intent=(user_intent or "").strip(),
    )
    if not result.get("ok"):
        return _to_json({"ok": False, "reason": result.get("reason", "生成失败")})

    plan_json = result.get("plan_json") or {}
    exercises = (plan_json.get("exercises") or [])[:3]
    short = {
        "ok": True,
        "condition": condition,
        "target_condition": plan_json.get("target_condition", ""),
        "training_level": plan_json.get("training_level", "gentle"),
        "principles": (plan_json.get("principles") or [])[:3],
        "exercises_preview": [
            {
                "exercise_id": ex.get("exercise_id"),
                "name": ex.get("name"),
                "sets_or_duration": ex.get("sets_or_duration"),
                "pain_threshold": ex.get("pain_threshold"),
            }
            for ex in exercises
        ],
        "daily_advice": plan_json.get("daily_advice", ""),
        "red_flags": (plan_json.get("red_flags") or [])[:4],
        "recommended_specialist": plan_json.get("recommended_specialist", []),
        "safety_notes": plan_json.get("safety_notes", ""),
        "hint": (
            "这是简短的方向建议。用户想要完整方案,请引导使用"
            " generate_posture_plan_tool 或前往'体态调整'页面。"
        ),
    }
    return _to_json(short)


@tool
def generate_posture_plan_tool(
    topic: str,
    training_level: str = "gentle",
    user_intent: str = "",
    *,
    config: RunnableConfig,
) -> str:
    """生成一份**完整结构化**体态调整方案。

    使用场景:
    - 用户明确说"给我一份体态方案""帮我做份颈椎前倾的训练计划"
    - 用户希望保存到体态调整页面以备后续参考

    重要约束:
    - 本工具会**自动调用**体态 protocol + 规则引擎 + LLM 生成完整 PosturePlan。
    - 只是"生成"了方案,**不会自动保存**到体态方案历史。需要用户在体态调整
      页面点击"保存该方案"。
    - 你在调用本工具后,应该把核心建议口头总结给用户,并提示:
      "完整结构化方案可以前往'体态调整'页面保存或调整强度。"
    - 若识别不到 condition,或 training_level 不合法,会返回 ok=False。

    参数:
    - topic: 用户提到的体态关键词,例如"驼背"、"颈椎前倾"
    - training_level: gentle / standard / challenge,默认 gentle
    - user_intent: 用户补充诉求,可为空

    返回:JSON 字符串,完整 PosturePlan 结构。
    """
    uid = _uid_from_config(config)
    condition = _resolve_condition(topic)
    if not condition:
        return _to_json({
            "ok": False,
            "reason": (
                "未能识别为已支持的体态 condition。请使用 list_posture_conditions_tool"
                " 查看可选项,或让用户在页面上直接选择。"
            ),
        })

    level = (training_level or "").strip() or "gentle"
    if level not in _ALLOWED_LEVELS:
        return _to_json({
            "ok": False,
            "reason": f"training_level 必须是 {sorted(_ALLOWED_LEVELS)} 之一,收到 '{level}'",
        })

    result = generate_posture_plan_service(
        uid,
        condition=condition,
        training_level=level,
        user_intent=(user_intent or "").strip(),
    )
    if not result.get("ok"):
        return _to_json({"ok": False, "reason": result.get("reason", "生成失败")})

    plan_json = result.get("plan_json") or {}
    return _to_json({
        "ok": True,
        "condition": condition,
        "target_condition": plan_json.get("target_condition", ""),
        "training_level": plan_json.get("training_level", level),
        "principles": plan_json.get("principles", []),
        "exercises": plan_json.get("exercises", []),
        "daily_advice": plan_json.get("daily_advice", ""),
        "red_flags": plan_json.get("red_flags", []),
        "recommended_specialist": plan_json.get("recommended_specialist", []),
        "safety_notes": plan_json.get("safety_notes", ""),
        "evidence_basis": plan_json.get("evidence_basis", []),
        "hint": (
            "完整体态方案已生成但未保存。请提示用户去'体态调整'页面保存或调整强度。"
        ),
    })


POSTURE_TOOLS = [
    list_posture_conditions_tool,
    propose_posture_focus_tool,
    generate_posture_plan_tool,
]
