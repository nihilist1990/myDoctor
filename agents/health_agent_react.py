"""基于 LangGraph create_react_agent 的健康助手 Agent(带多轮记忆)。

设计重点
--------
1. 使用 LangGraph 的 `create_react_agent`,这是 LangChain 团队 2024 年后的官方推荐方式。
2. 通过 `MemorySaver` checkpointer + `thread_id` 实现多轮对话记忆:
   - 同一个 thread_id 的多次调用,LangGraph 自动加载并追加历史 messages。
   - 不同 thread_id 之间完全隔离。
3. Agent 实例用 lru_cache 缓存为单例,checkpointer 才能跨调用复用。
4. 简单截断策略防止 token 爆炸:进入 Agent 前修剪过长的历史。

Java 开发者注意
---------------
- `MemorySaver` 类似进程内 HashMap,key 是 thread_id,value 是 message 列表。
  和 Java 的 `ConcurrentHashMap<String, List<Message>>` 一个思路。
- LangGraph 的 thread 概念类似 HTTP session,但更轻量,只是一个字符串标识。
- `RunnableConfig` 是 LangChain 在每次调用时传递的"上下文",
  类似 Spring 里的 `RequestContextHolder`,但显式传递更清晰。
"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.prebuilt import create_react_agent

from agents.llm import get_chat_model
from agents.prompts import HEALTH_AGENT_SYSTEM_PROMPT
from agents.tools.knowledge_tools import KNOWLEDGE_TOOLS
from agents.tools.plan_tools import PLAN_TOOLS
from agents.tools.posture_tools import POSTURE_TOOLS
from agents.tools.readonly_tools import READONLY_TOOLS
from agents.tools.rehab_feedback_tools import REHAB_FEEDBACK_TOOLS
from agents.tools.write_proposal_tools import WRITE_PROPOSAL_TOOLS

logger = logging.getLogger(__name__)


# 历史消息超过这个数,就只保留最新的 KEEP 条,防止 token 无限增长。
# 学习项目阶段先用最简单的截断策略,生产环境应该用摘要或滑动窗口。
MAX_MESSAGES = 20
KEEP_MESSAGES = 16


AGENT_SYSTEM_PROMPT = HEALTH_AGENT_SYSTEM_PROMPT + """

你有以下能力(工具):
[只读工具]
- get_user_profile_tool:获取用户健康档案
- list_recent_medical_records_tool:列出最近的医疗记录
- search_medical_records_tool:按关键词(字面匹配)搜索医疗记录
- semantic_search_medical_records_tool:按语义相似度(向量检索 RAG)搜索医疗记录
- get_medical_record_detail_tool:查看某条记录的完整内容

[写入提议工具]
- propose_profile_update_tool:提议更新用户档案的某个字段
  ⚠️ 这只是创建"提议",不会立即生效,需要用户在 UI 上点击确认才会保存到档案。

[权威知识库工具]
- search_knowledge_base_tool:语义检索权威健康知识库(当前包含食物成分表示例数据)
- query_food_nutrition_tool:按食物名精确查询营养成分表

[饮食计划工具]
- propose_diet_focus_tool:对话中给出短饮食建议(2-3 句 + 几条要点)
- generate_diet_plan_tool:生成完整结构化饮食计划(用户要"完整方案"时用)
  ⚠️ 这两个工具会自动读取档案 + 医疗记录 + 权威知识库,不需要你额外查询。
  ⚠️ generate 返回的完整计划"未保存",需要用户在生成计划页手动保存。

[康复计划工具]
- propose_rehab_focus_tool:对话中给出短康复方向(几句话 + 红色信号)
- generate_rehab_plan_tool:生成完整结构化康复计划(用户要"完整方案"时用)
  ⚠️ 工具内部会先做依据检测;无伤病/术后/疼痛线索时返回 ok=False。
  ⚠️ 这两个工具会自动读取档案 + 医疗记录,你只需要从对话中提炼出
     scenario_description(如"右膝半月板术后第 4 周")作为补充。
  ⚠️ 工具返回 ok=False 时,必须明确告诉用户:"未检测到康复依据,
     请先在档案中填写运动伤病/手术史,或描述具体场景再问"——绝对不要凭空给动作。
  ⚠️ 调用 generate 后必须口头总结要点 + 提示去我的计划页保存。

[康复反馈工具(只读)]
- list_recent_rehab_plans_tool:最近的康复计划概要(拿 plan_id 用)
- get_rehab_plan_feedback_summary_tool:某份计划的反馈汇总 + 趋势建议
- list_rehab_plan_feedback_tool:某份计划的最近反馈明细
  ⚠️ 这三个工具都是只读,不允许你据此暂停/修改计划(用户必须在 UI 上操作)。
  ⚠️ 拿到反馈后,可以主动关心用户(如"最近有 2 天疼痛偏高,要不要退阶?"),
     但**不要替代医生判断**;涉及红色信号必须建议就医。

[体态调整工具]
- list_posture_conditions_tool:列出目前支持的体态调整方向
- propose_posture_focus_tool:对话中给出体态方向短建议(默认 gentle 强度)
- generate_posture_plan_tool:生成完整结构化体态方案
  ⚠️ 体态调整**不是医学诊断**,与康复计划有明确区别:
     * 康复(rehab)工具:面向已有伤病、术后、慢性疼痛,重视医疗安全边界
     * 体态(posture)工具:面向"头前引/含胸驼背"等日常姿态问题,重视习惯改善
  ⚠️ 如果用户描述里有**明显疼痛/麻木/放射痛/近期外伤**,应引导他们
     走康复方向(propose_rehab_focus_tool)或者直接建议就医,不要用体态工具兜住。
  ⚠️ generate 返回的完整方案未保存,需要用户在'生成计划'页重新生成并确认保存。

关于"两种检索工具"的选择:
- 用户用了精确字眼时(例如"血脂"、"膝盖"、"#3 那条"):
  优先用 search_medical_records_tool。
- 用户问的是语义/概念性问题(例如"心血管风险"、"最近有哪些指标偏高"、
  "上次医生说的饮食建议"):优先用 semantic_search_medical_records_tool。
- 若一种返回为空或不够,可以再试另一种。

关于饮食/营养问题的工具调用规则(强制):
- 只要用户的问题涉及具体食物、营养成分、控糖、控脂、控盐、血脂、血压、糖尿病、脂肪肝、减脂饮食、忌口等,
  **必须先调用权威知识库工具**获取依据:
  1) 如果用户问某个明确食物(如"燕麦适合血脂高吗"、"鸡蛋蛋白质多少"):
     先调用 query_food_nutrition_tool(food_name=...)
  2) 如果用户问一个目标/概念(如"血脂高吃什么"、"控盐怎么吃"):
     先调用 search_knowledge_base_tool(query=...)
- 如果 search_knowledge_base_tool 已经返回了多个候选食物,通常**不要再逐个调用** query_food_nutrition_tool;
  如果确实需要精确数值,请把多个食物名一次性传给 query_food_nutrition_tool,
  例如 food_name="燕麦片,糙米,红薯"。
- 饮食/营养类普通问答最多调用 2 个工具:一个知识库检索 + 可选一个营养查询。
  查完后必须给最终回答,不要继续追查。
- 用户问"我应该吃什么/我XX病要怎么吃/有什么忌口"等方向性问题:
  可以在调用知识库工具后,再调用 propose_diet_focus_tool 做个性化短建议。
- 用户明确说"给我一份饮食计划/做一份饮食方案/我想要完整饮食安排":
  用 generate_diet_plan_tool,然后口头总结要点 + 提示去生成计划页保存。
- 不要在用户没有问饮食时主动调用饮食工具。

关于康复工具的选择:
- 用户提到具体伤病/术后/疼痛(如"我膝盖术后""我腰最近疼")时:
  - 简短问答 → propose_rehab_focus_tool
  - 明确要"康复计划/康复方案" → generate_rehab_plan_tool
- 用户没有伤病线索时,不要主动调用康复工具;
  即使被调用,工具会返回 ok=False,你应当如实转达给用户。
- 调用康复工具时,把对话里能抽取到的具体场景信息
  (部位 + 类型 + 时间,例如"右膝半月板术后第 4 周")
  作为 scenario_description 传入。

关于体态工具的选择:
- 用户描述姿态问题(如"驼背""含胸""颈椎前倾""乌龟颈")且**没有明显伤病/疼痛/神经症状**时:
  - 简短问答 → propose_posture_focus_tool
  - 明确要"体态方案/训练计划" → generate_posture_plan_tool(默认 gentle,初学者用户不要直接跳 challenge)
- 若用户描述里出现**疼痛/麻木/放射痛/近期外伤**,不要用体态工具兜住;
  应走康复工具或建议就医。
- 用户不确定自己是不是需要体态调整时,先用 list_posture_conditions_tool
  展示可选方向,再让用户选。

工作原则:
- 权威知识优先:涉及疾病、饮食、营养、康复、运动损伤、疼痛、术后恢复的问题,必须先尝试调用 search_knowledge_base_tool 检索权威知识库;如果是明确食物营养数值,调用 query_food_nutrition_tool。
- **关心康复进展**:当用户谈到康复训练、伤情感受、疼痛、肿胀、动作难度、康复计划本身时,应主动调用 list_recent_rehab_plans_tool + get_rehab_plan_feedback_summary_tool 查看最近反馈趋势,再回答;必要时用 list_rehab_plan_feedback_tool 引用具体反馈条目。
- 如果知识库没有结果,必须明确说明"当前知识库没有足够依据",不要仅凭模型训练知识给确定性结论。
- 回答时尽量说明依据来自哪里,例如"基于食物成分表示例数据"、"基于康复安全原则摘要"、"基于你的医疗记录 #3"。
- 回答任何与用户档案或既往记录相关的问题前,优先调用相应工具获取真实数据,不要凭空编造。
- 如果用户的问题与档案或记录无关(例如一般健身常识),但涉及健康/营养/康复事实,仍应优先查知识库。
- 调用工具后,基于真实返回的数据组织回答,并清晰说明哪些信息来自档案/记录、哪些是基于权威知识库、哪些只是一般常识。
- 控制工具调用次数,通常 1-3 次足够,避免反复调用。
- 你能记住本次对话的历史,可以参考之前用户提到的信息和你的回答。

关于"提议更新档案":
- 当用户在对话中提到对个性化有意义的长期信息时(例如过敏、慢性病、运动伤病、
  饮食偏好、健身目标等),你应该调用 propose_profile_update_tool 创建一条提议。
- 创建提议后,必须明确告诉用户:"我创建了一条提议,请在页面顶部的卡片中
  点击保存或忽略,确认后才会真正保存到档案。"
- 绝对不要在没有调用工具的情况下说"我已经记下了"或"我已经保存到档案",
  这是对医疗信息安全的严重违反。
- 同一会话中不要为同一个字段反复提议;一次性话题(如"今天有点累")不要触发提议。
"""


# 进程级的 checkpointer 单例:跨多次 invoke 保留 message 历史。
_CHECKPOINTER = MemorySaver()


@lru_cache(maxsize=1)
def _build_agent():
    """构造一次 Agent 并缓存。

    注意:必须缓存,否则每次 invoke 都新建 agent,
    虽然共用 checkpointer 仍能加载历史,但每次重新编译 graph 是浪费。

    版本兼容
    --------
    `create_react_agent` 的系统提示参数名在 LangGraph 不同版本中不同:
    - 0.3.x+:用 `prompt`
    - 0.2.x 较早版本:用 `state_modifier`
    这里依次尝试,让代码在两类版本上都能跑。
    """
    llm = get_chat_model()

    common_kwargs = {
        "model": llm,
        "tools": (
            READONLY_TOOLS
            + KNOWLEDGE_TOOLS
            + WRITE_PROPOSAL_TOOLS
            + PLAN_TOOLS
            + REHAB_FEEDBACK_TOOLS
            + POSTURE_TOOLS
        ),
        "checkpointer": _CHECKPOINTER,
    }

    try:
        return create_react_agent(prompt=AGENT_SYSTEM_PROMPT, **common_kwargs)
    except TypeError:
        # 老版本 LangGraph 没有 prompt 参数,退回 state_modifier
        # state_modifier 接受 SystemMessage 或者一个 callable
        from langchain_core.messages import SystemMessage
        return create_react_agent(
            state_modifier=SystemMessage(content=AGENT_SYSTEM_PROMPT),
            **common_kwargs,
        )


def _trim_history_if_needed(thread_id: str) -> None:
    """超长时把 thread 的历史截短到最近 KEEP_MESSAGES 条。

    设计取舍:
    - 简单粗暴但有效,适合学习项目。
    - 直接改 checkpointer 内部 state,需要懂 LangGraph 的 state schema。
    - 我们用一个稳妥的做法:获取当前 state -> 修剪 messages -> 用 update_state 写回。
    """
    agent = _build_agent()
    config = {"configurable": {"thread_id": thread_id}}
    state = agent.get_state(config)
    if not state or not state.values:
        return
    messages = state.values.get("messages", [])
    if len(messages) <= MAX_MESSAGES:
        return

    # 只保留最新 KEEP_MESSAGES 条
    trimmed = messages[-KEEP_MESSAGES:]
    logger.info(
        "trim chat history for thread %s: %d -> %d",
        thread_id, len(messages), len(trimmed),
    )
    # update_state 会用 reducer 合并;为了"覆盖"而不是"追加",
    # 我们直接用 _CHECKPOINTER 的底层方式:put 新的 checkpoint
    # 但 LangGraph 推荐做法是依赖 reducer,这里用最直接方式:
    # 由于 messages reducer 默认是追加,我们用 RemoveMessage 的方式。
    # 为了保持简单,本轮使用 update_state 但配合 messages 字段全量替换。
    from langchain_core.messages import RemoveMessage

    to_remove = [RemoveMessage(id=m.id) for m in messages[:-KEEP_MESSAGES] if getattr(m, "id", None)]
    if to_remove:
        agent.update_state(config, {"messages": to_remove})


def run_agent(user_message: str, thread_id: str, user_id: int) -> dict[str, Any]:
    """执行一次带记忆的 Agent 对话。

    参数:
    - user_message: 用户输入
    - thread_id: 会话标识,同一个 thread_id 的多次调用会共享 message 历史
    - user_id: 当前用户,通过 ``config.configurable.user_id`` 透传给所有工具(E7)

    返回:
    {
        "final_answer": str,
        "tool_calls": [{"tool", "args", "result"}, ...],
        "thread_id": str,
        "raw_messages": [...]
    }
    """
    agent = _build_agent()

    # 进入 Agent 前先做截断,防止上下文无限增长
    _trim_history_if_needed(thread_id)

    config = {
        "configurable": {"thread_id": thread_id, "user_id": user_id},
        # 工具型对话经常需要 AI -> tool -> AI -> tool -> AI -> final。
        # 饮食问题可能先查知识库、再查档案、再查 1-2 个食物营养,
        # 8 步容易不够,提高到 20 让它有机会生成最终回答。
        "recursion_limit": 20,
    }

    result = agent.invoke(
        {"messages": [HumanMessage(content=user_message)]},
        config=config,
    )

    messages = result.get("messages", [])

    # 解析中间过程(只关心本轮新增的 AI/Tool 消息)
    tool_calls: list[dict[str, Any]] = []
    final_answer = ""
    pending: dict[str, dict[str, Any]] = {}

    # 仅解析最后一段 AI/Tool 对话(本次 invoke 产生的),
    # 简单做法:从末尾倒着找最近一段连续的 AI/Tool/AI...,展示给 UI
    # 为简单起见,这里仍然遍历全部,UI 上会看到本轮工具调用。
    # 因为我们每次只往里塞一条 HumanMessage,LangGraph 在本次 invoke 新增的就是
    # AI(可能多次)+ Tool 消息,历史 messages 来自 checkpointer 内部加载。
    # 这里我们只关心 result["messages"] 末尾的 AIMessage 作为 final_answer,
    # 工具调用展示"本轮"的:从最后一条非 AI 的 HumanMessage 之后开始。

    # 找到本轮 HumanMessage 的位置
    last_human_idx = -1
    for i, msg in enumerate(messages):
        if type(msg).__name__ == "HumanMessage" and getattr(msg, "content", "") == user_message:
            last_human_idx = i

    # 只看 last_human_idx 之后的消息作为"本轮"
    current_round = messages[last_human_idx + 1:] if last_human_idx >= 0 else messages

    for msg in current_round:
        msg_type = type(msg).__name__
        if msg_type == "AIMessage":
            calls = getattr(msg, "tool_calls", None) or []
            for call in calls:
                entry = {
                    "tool": call.get("name", ""),
                    "args": call.get("args", {}),
                    "result": None,
                }
                pending[call.get("id", "")] = entry
                tool_calls.append(entry)
            if msg.content and not calls:
                final_answer = msg.content
        elif msg_type == "ToolMessage":
            call_id = getattr(msg, "tool_call_id", "")
            if call_id in pending:
                pending[call_id]["result"] = msg.content

    return {
        "final_answer": final_answer or "(Agent 未给出最终回答)",
        "tool_calls": tool_calls,
        "thread_id": thread_id,
        "raw_messages": messages,
    }


def reset_thread(thread_id: str) -> None:
    """清空指定 thread 的所有记忆(用于'新对话'按钮)。

    实现方式:从 checkpointer 中删除该 thread 的所有 checkpoint。
    MemorySaver 没有公开 delete API,我们直接清理它的内部存储。
    """
    try:
        # MemorySaver 内部用 storage[(thread_id, ...)] 存储
        # 不同版本字段名可能不同,这里做防御性清理
        storage = getattr(_CHECKPOINTER, "storage", None)
        if isinstance(storage, dict):
            keys_to_delete = [k for k in storage.keys() if k and k[0] == thread_id]
            for k in keys_to_delete:
                del storage[k]
            logger.info("reset thread %s (%d checkpoints removed)", thread_id, len(keys_to_delete))
    except Exception as exc:  # noqa: BLE001
        logger.exception("reset thread failed (will be replaced by new thread_id): %s", exc)


# ============================================================
# 流式版本:逐 token 产出最终回答
# ============================================================

def _extract_chunk_text(chunk: Any) -> str:
    """从 AIMessageChunk 中提取本片段的文本。

    AIMessageChunk.content 通常是 str,但某些 provider(尤其是支持多模态/reasoning
    的)可能返回 list[dict],例如 [{"type": "text", "text": "..."}, ...]。
    这里做防御性提取,保证 UI 永远拿到字符串。
    """
    content = getattr(chunk, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                # 兼容 {"type": "text", "text": "..."} 之类的结构
                text = item.get("text") or item.get("content")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return ""


def run_agent_stream(user_message: str, thread_id: str, user_id: int):
    """流式版本的 Agent 调用。

    参数:
    - user_message: 用户输入
    - thread_id: 会话标识
    - user_id: 当前用户,透传给所有工具(config.configurable.user_id, E7)

    返回一个 generator,产出二元组 (event_type, payload):

    - ("token", str):    模型吐出的一段文本(仅最终回答阶段才会有)
    - ("done", dict):    流结束,payload 是和 run_agent() 等价的完整结果

    设计取舍
    --------
    - 工具调用阶段(AIMessageChunk 的 tool_calls 还在累积时)我们**不**实时展示,
      避免 UI 抖动;统一在 ("done", ...) 时把 tool_calls 完整结构透出去。
    - stream_mode="messages" 是 LangGraph 给出的"消息级"流,
      返回 (msg_chunk, metadata),其中 metadata 含 langgraph_node 等信息。
    """
    agent = _build_agent()
    _trim_history_if_needed(thread_id)

    config = {
        "configurable": {"thread_id": thread_id, "user_id": user_id},
        # 工具型对话经常需要 AI -> tool -> AI -> tool -> AI -> final。
        # 饮食问题可能先查知识库、再查档案、再查 1-2 个食物营养,
        # 8 步容易不够,提高到 20 让它有机会生成最终回答。
        "recursion_limit": 20,
    }

    state_input = {"messages": [HumanMessage(content=user_message)]}

    streamed_text_parts: list[str] = []

    try:
        for event in agent.stream(state_input, config=config, stream_mode="messages"):
            # LangGraph 返回 (msg_chunk, metadata) 元组
            if not isinstance(event, tuple) or len(event) < 1:
                continue
            msg_chunk = event[0]
            chunk_cls = type(msg_chunk).__name__

            # 只关心 AI 生成的内容片段,不流式展示工具调用中间过程
            if chunk_cls != "AIMessageChunk":
                continue

            # 工具调用阶段的 chunk 通常 content 为空、tool_call_chunks 非空,
            # 这种 chunk 跳过,等最终回答阶段再产出 token。
            text_piece = _extract_chunk_text(msg_chunk)
            if not text_piece:
                continue

            streamed_text_parts.append(text_piece)
            yield ("token", text_piece)
    except Exception as exc:  # noqa: BLE001
        logger.exception("agent stream failed: %s", exc)
        # 出错时不抛,让上层 fallback;但要给个收尾事件,UI 才能恰当处理
        yield ("done", {
            "final_answer": "".join(streamed_text_parts) or "(流式过程出错)",
            "tool_calls": [],
            "thread_id": thread_id,
            "error": str(exc),
        })
        return

    # 流结束后,从 checkpointer 拿到本次新增的完整 messages,
    # 重用 run_agent 的解析逻辑提取工具调用过程
    state = agent.get_state(config)
    messages = (state.values.get("messages", []) if state and state.values else [])

    last_human_idx = -1
    for i, msg in enumerate(messages):
        if type(msg).__name__ == "HumanMessage" and getattr(msg, "content", "") == user_message:
            last_human_idx = i
    current_round = messages[last_human_idx + 1:] if last_human_idx >= 0 else messages

    tool_calls: list[dict[str, Any]] = []
    pending: dict[str, dict[str, Any]] = {}
    final_answer_from_state = ""

    for msg in current_round:
        msg_type = type(msg).__name__
        if msg_type == "AIMessage":
            calls = getattr(msg, "tool_calls", None) or []
            for call in calls:
                entry = {
                    "tool": call.get("name", ""),
                    "args": call.get("args", {}),
                    "result": None,
                }
                pending[call.get("id", "")] = entry
                tool_calls.append(entry)
            if msg.content and not calls:
                final_answer_from_state = (
                    msg.content if isinstance(msg.content, str) else _extract_chunk_text(msg)
                )
        elif msg_type == "ToolMessage":
            call_id = getattr(msg, "tool_call_id", "")
            if call_id in pending:
                pending[call_id]["result"] = msg.content

    final_answer = "".join(streamed_text_parts) or final_answer_from_state or "(Agent 未给出最终回答)"

    yield ("done", {
        "final_answer": final_answer,
        "tool_calls": tool_calls,
        "thread_id": thread_id,
    })