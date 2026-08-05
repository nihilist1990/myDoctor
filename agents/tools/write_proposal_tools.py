"""Agent 的写入提议工具(经过用户确认才生效)。

设计重点
--------
1. 这是项目里唯一一个"准写工具",但它不直接写数据库,
   而是创建一条 pending proposal,等用户在 UI 上确认。
2. 工具签名 + docstring 同时是给 LLM 的"使用说明书",
   写得越具体,LLM 触发越准。
3. 这里特意把"提议"和"已保存"在文案上明确区分,
   避免 LLM 拿到返回后误以为"已经保存了"。

多用户约定
----------
- 从 ``config.configurable.user_id`` 拿 uid,传给
  ``proposal_service.create_profile_proposal``。
- proposal 写入时带上 user_id,Q12 约定:
  接受/拒绝 proposal 时会做 IDOR 过滤。
"""

from __future__ import annotations

import json

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from agents.tools.readonly_tools import _uid_from_config
from services.proposal_service import (
    ALLOWED_PROFILE_FIELDS,
    create_profile_proposal,
)


def _to_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


@tool
def propose_profile_update_tool(
    field: str,
    proposed_value: str,
    reason: str = "",
    *,
    config: RunnableConfig,
) -> str:
    """提议把用户健康档案的某个字段更新为新值。

    重要:这只是创建一条"提议",**不会立即生效**,需要用户在 UI 上点击保存才会写入档案。
    你在调用本工具后,应该明确告诉用户:"我已经创建了一条提议,请在页面顶部的卡片中
    点击保存或忽略。"

    使用场景:
    - 用户在对话中提到了对个性化有意义的长期信息时,例如:
      * "我对青霉素过敏" → field=allergies
      * "我膝盖不太好" → field=injuries
      * "我最近想减脂" → field=fitness_goal
      * "我不吃辣" → field=diet_preferences
    - 不要为一次性问题触发提议(例如"今天好累"不是长期信息)
    - 同一会话中,同一个字段不要反复提议

    参数:
    - field: 必须是允许的档案字段名(英文 key),允许列表:
        chronic_conditions, allergies, current_medications, surgery_history,
        family_history, contraindications, fitness_goal, training_level,
        available_equipment, preferred_exercises, disliked_exercises,
        injuries, diet_preferences, lifestyle_notes, response_preference
    - proposed_value: 提议保存的新值(简短、规范化,例如"青霉素"而不是"用户说他对青霉素过敏")
    - reason: 提议原因(1-2 句话,说明你为何认为应该保存这条信息)

    返回:JSON 字符串,包含 proposal_id、状态、和给用户的提示语。
    """
    uid = _uid_from_config(config)
    field = (field or "").strip()
    proposed_value = (proposed_value or "").strip()

    if not field:
        return _to_json({"ok": False, "error": "field 不能为空"})
    if not proposed_value:
        return _to_json({"ok": False, "error": "proposed_value 不能为空"})
    if field not in ALLOWED_PROFILE_FIELDS:
        return _to_json(
            {
                "ok": False,
                "error": (
                    f"字段 '{field}' 不在白名单。允许的字段: "
                    f"{sorted(ALLOWED_PROFILE_FIELDS)}"
                ),
            }
        )

    result = create_profile_proposal(
        uid, field=field, proposed_value=proposed_value, reason=reason
    )
    return _to_json(result)


# 暴露给 Agent 的写工具列表(目前只有"提议"型,没有直接写)
WRITE_PROPOSAL_TOOLS = [propose_profile_update_tool]
