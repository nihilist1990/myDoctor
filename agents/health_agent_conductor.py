"""LangGraph 自定义工作流:Health Conductor。

设计要点
--------
1. 这是 prebuilt `create_react_agent` 之外的另一条 Agent 实现路径:
   我们自己用 `StateGraph` 画状态图,把"业务级控制流"从 prompt 中提到代码层。
2. 流程:
   START → classify_intent (LLM + 结构化输出 Pydantic)
        → 条件路由 → urgent_response  (硬编码模板,绕过 LLM)
                  → react_agent       (复用现有 React Agent)
                  → refuse_politely   (硬编码模板)
        → END
3. urgent 分支不让 LLM 自由发挥,这是医疗场景的安全红线:
   "立即拨打 120 或就医"是代码层强制保障的,不依赖 LLM 配合。
4. qa / record_mgmt 都走 react_agent,因为它有完整工具集;
   conductor 的价值是"路由 + 守门",不是取代 React。

Java 开发者注意
---------------
- `StateGraph` 类似 Spring StateMachine,但状态自动按 reducer 合并,
  节点只需要返回它要更新的字段,而不是手动改全局状态。
- `TypedDict` 是 Python 的"结构化字典 schema",类似 Java 的 Record:
  字段名/类型受 IDE 检查,但运行时仍是普通 dict。
- `Literal["a","b"]` 等价于 Java 枚举的"只能是这几个值"的约束。
"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from agents.llm import get_chat_model, invoke_structured
from agents.schemas import Intent

logger = logging.getLogger(__name__)


# ============================================================
# 共享 State
# ============================================================

class ConductorState(TypedDict, total=False):
    """conductor 工作流的共享状态。

    LangGraph 节点函数 接收 state(dict),返回它要更新的字段(也是 dict)。
    LangGraph 会自动 merge 进 state,因此节点之间数据传递非常清晰。
    total=False 表示所有字段都是可选,初始化时不必全部提供。
    """

    user_message: str
    thread_id: str
    user_id: int
    intent: dict  # Pydantic 转 dict 后存进来,便于序列化
    final_answer: str
    tool_calls: list[dict]


# ============================================================
# 节点:意图分类
# ============================================================

_CLASSIFY_SYSTEM = """
你是一名医疗助手的"意图分类器"。任务是把用户的消息归类为以下之一:

- urgent:用户描述了可能危及生命的症状(胸痛、呼吸困难、意识障碍、大出血、
  严重过敏反应、自伤/自杀念头等)。**只要有任何疑似,务必判定为 urgent**,
  宁可误报也不漏报。
- qa:健康/健身咨询、关于自己档案或既往记录的查询(包括症状询问、报告解读、
  健身建议、过敏查询等),只要不是危及生命的。
- record_mgmt:用户在告知值得长期保存到档案的信息(过敏、慢性病、运动伤病、
  饮食偏好、健身目标变更等)。
- unsupported:与健康/健身完全无关的请求(代码、娱乐、天气等)。

输出严格按 schema 填写,不要附加 schema 之外的文字。
""".strip()


def _classify_intent_node(state: ConductorState) -> dict[str, Any]:
    """LLM 节点:对用户消息做结构化意图分类。"""
    user_message = state.get("user_message", "")
    if not user_message.strip():
        # 兜底:空消息直接当 qa 处理
        return {"intent": Intent(category="qa", confidence=0.5, reasoning="空消息").model_dump()}

    llm = get_chat_model().with_structured_output(Intent)
    messages = [
        {"role": "system", "content": _CLASSIFY_SYSTEM},
        {"role": "user", "content": user_message},
    ]
    try:
        intent: Intent = invoke_structured(llm, messages, output_name="意图分类")
        logger.info(
            "intent classified: %s (confidence=%.2f) — %s",
            intent.category, intent.confidence, intent.reasoning,
        )
        return {"intent": intent.model_dump()}
    except Exception as exc:  # noqa: BLE001
        # 覆盖 StructuredOutputEmptyError、超时、鉴权失败等,
        # 统一降级到 qa 让 react_agent 兜底,不阻塞用户。
        logger.exception("intent classify failed, fallback to qa: %s", exc)
        return {
            "intent": Intent(
                category="qa",
                confidence=0.0,
                reasoning=f"分类失败,降级为 qa: {exc}",
            ).model_dump()
        }


# ============================================================
# 节点:紧急响应(硬编码,不调 LLM)
# ============================================================

_URGENT_RESPONSE = """
⚠️ 紧急提示

你描述的症状可能危及生命,请立即:

1. **拨打 120**(中国大陆急救电话)
2. 或就近前往**急诊科**
3. 不要等待 AI 进一步分析或自行处理

⏱ 时间越早,救治效果越好。

如果你只是想了解相关健康知识,而不是正在经历这些症状,可以告诉我"我只是想了解一下",我会切换为咨询模式。
""".strip()


def _urgent_response_node(state: ConductorState) -> dict[str, Any]:
    """硬编码节点:紧急情况的固定回答。

    这是医疗场景的安全红线 —— 紧急响应不能让 LLM 自由发挥。
    """
    return {
        "final_answer": _URGENT_RESPONSE,
        "tool_calls": [],
    }


# ============================================================
# 节点:不支持话题的礼貌拒绝
# ============================================================

_REFUSE_RESPONSE = """
抱歉,这超出了 MyDoctor AI 的能力范围。

我是一个专注于个人健康管理与健身助手,可以帮你:
- 查询和管理你的健康档案
- 解析体检报告、整理就诊记录
- 根据你的身体状况生成健身计划
- 回答健康、运动、饮食相关的咨询

请问有什么健康或健身方面的问题我可以帮你?
""".strip()


def _refuse_politely_node(state: ConductorState) -> dict[str, Any]:
    return {
        "final_answer": _REFUSE_RESPONSE,
        "tool_calls": [],
    }


# ============================================================
# 节点:复用 React Agent 处理 qa / record_mgmt
# ============================================================

def _react_node(state: ConductorState) -> dict[str, Any]:
    """转交给现有 React Agent 处理。

    复用 run_agent() 而不是 run_agent_stream() 是因为本节点
    在 conductor 内部是"一次性返回",流式由外层的 run_conductor_stream
    在节点完成后从这里取最终结果统一处理。
    """
    from agents.health_agent_react import run_agent

    user_message = state["user_message"]
    thread_id = state["thread_id"]
    user_id = state["user_id"]
    result = run_agent(user_message, thread_id=thread_id, user_id=user_id)
    return {
        "final_answer": result.get("final_answer", ""),
        "tool_calls": result.get("tool_calls", []),
    }


# ============================================================
# 条件路由
# ============================================================

def _route_by_intent(state: ConductorState) -> str:
    """根据意图分类结果决定走哪个分支。

    返回字符串是节点名,LangGraph 会自动找对应节点。
    """
    intent = state.get("intent") or {}
    category = intent.get("category", "qa")

    if category == "urgent":
        return "urgent_response"
    if category == "unsupported":
        return "refuse_politely"
    # qa 和 record_mgmt 都走 react_agent
    return "react_agent"


# ============================================================
# 构图(单例缓存)
# ============================================================

@lru_cache(maxsize=1)
def _build_graph():
    """编译 conductor 工作流图。一次编译,多次复用。"""
    builder = StateGraph(ConductorState)

    builder.add_node("classify_intent", _classify_intent_node)
    builder.add_node("urgent_response", _urgent_response_node)
    builder.add_node("react_agent", _react_node)
    builder.add_node("refuse_politely", _refuse_politely_node)

    builder.add_edge(START, "classify_intent")
    builder.add_conditional_edges(
        "classify_intent",
        _route_by_intent,
        {
            "urgent_response": "urgent_response",
            "react_agent": "react_agent",
            "refuse_politely": "refuse_politely",
        },
    )
    builder.add_edge("urgent_response", END)
    builder.add_edge("react_agent", END)
    builder.add_edge("refuse_politely", END)

    return builder.compile()


# ============================================================
# 对外接口
# ============================================================

def run_conductor(user_message: str, thread_id: str, user_id: int) -> dict[str, Any]:
    """同步执行 conductor 工作流。

    返回结构和 run_agent() 一致,便于在上层无缝替换:
    {
        "final_answer": str,
        "tool_calls": list[dict],
        "thread_id": str,
        "intent": dict,            # conductor 额外提供:本轮的意图分类
    }
    """
    graph = _build_graph()
    initial: ConductorState = {
        "user_message": user_message,
        "thread_id": thread_id,
        "user_id": user_id,
    }
    final_state = graph.invoke(initial)
    return {
        "final_answer": final_state.get("final_answer", ""),
        "tool_calls": final_state.get("tool_calls", []),
        "thread_id": thread_id,
        "intent": final_state.get("intent", {}),
    }


def run_conductor_stream(user_message: str, thread_id: str, user_id: int):
    """流式版本。

    产出 (event_type, payload):
    - ("intent", dict):    分类完成后立即发出,UI 可以展示"判定为 xxx"
    - ("token", str):      仅 react 分支会有 token 流;硬编码分支直接整段回答
    - ("done", dict):      完整结果

    实现细节
    --------
    - 我们手动跑 graph 的两个阶段,因为不同分支的"流式行为"不一样:
      * classify_intent:阻塞调用,等结果(token 太少不值得流)
      * urgent_response / refuse_politely:硬编码,一次性 yield
      * react_agent:走 react agent 的 token 流
    - 这种"手动编排"在 LangGraph 里不算最纯粹的做法(纯做法是用
      graph.stream(stream_mode="messages")),但对学习更直观,可控性更强。
    """
    # 阶段 1:意图分类
    initial: ConductorState = {
        "user_message": user_message,
        "thread_id": thread_id,
        "user_id": user_id,
    }
    intent_update = _classify_intent_node(initial)
    intent = intent_update.get("intent", {})
    yield ("intent", intent)

    category = intent.get("category", "qa")

    # 阶段 2:根据分类分发
    if category == "urgent":
        text = _URGENT_RESPONSE
        yield ("token", text)
        yield ("done", {
            "final_answer": text,
            "tool_calls": [],
            "thread_id": thread_id,
            "intent": intent,
        })
        return

    if category == "unsupported":
        text = _REFUSE_RESPONSE
        yield ("token", text)
        yield ("done", {
            "final_answer": text,
            "tool_calls": [],
            "thread_id": thread_id,
            "intent": intent,
        })
        return

    # qa / record_mgmt → 走 react agent 的流
    from agents.health_agent_react import run_agent_stream

    done_payload: dict[str, Any] | None = None
    for event_type, payload in run_agent_stream(
        user_message, thread_id=thread_id, user_id=user_id
    ):
        if event_type == "token":
            yield ("token", payload)
        elif event_type == "done":
            done_payload = payload

    if done_payload is None:
        done_payload = {"final_answer": "", "tool_calls": [], "thread_id": thread_id}
    done_payload["intent"] = intent
    yield ("done", done_payload)