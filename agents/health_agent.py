"""AI 助手对外入口。

设计重点
--------
1. 这是 UI 和 Agent 之间的薄层包装,负责:
   - 根据 AGENT_MODE 选择 react 或 conductor 实现
   - LLM 配置缺失 → 占位回复
   - Agent 调用失败 → 回退到 chat chain
   - chat chain 也失败 → 安全文案
2. 通过 AGENT_MODE 环境变量在两种 Agent 实现之间无缝切换,UI 无感知。
3. 返回结构同时包含 final_answer、tool_calls、thread_id,UI 可以选择展示。
"""

from __future__ import annotations

import logging
from typing import Any

from agents.prompts import MEDICAL_SAFETY_DISCLAIMER
from config.settings import get_agent_mode, is_llm_available
from services.profile_service import get_profile

logger = logging.getLogger(__name__)


def _placeholder_reply(user_message: str) -> dict[str, Any]:
    profile = get_profile()
    name = profile.get("name") or "用户"
    text = (
        f"{name},我已经收到你的问题: {user_message}\n\n"
        "当前未检测到 LLM 配置,这是 Web 原型占位回复。\n"
        "请参考 .env.example 配置 ARK_API_KEY / ARK_MODEL 后重启应用以启用 AI。\n\n"
        f"{MEDICAL_SAFETY_DISCLAIMER}"
    )
    return {"final_answer": text, "tool_calls": [], "mode": "placeholder"}


def _safe_fallback_reply(error: Exception) -> dict[str, Any]:
    logger.exception("agent/chain failed: %s", error)
    return {
        "final_answer": (
            "AI 服务暂时无法响应,请稍后再试。\n"
            "如有紧急健康问题,请直接咨询医生或拨打急救电话。"
        ),
        "tool_calls": [],
        "mode": "error",
    }


def answer(user_message: str, thread_id: str | None = None) -> dict[str, Any]:
    """对外暴露的对话入口(非流式)。

    参数:
    - user_message: 用户输入
    - thread_id: 会话标识。同一个 thread_id 的多次调用会共享对话记忆。
                  传 None 时,Agent 不会有记忆(每次都是全新会话)。

    返回 dict,字段:
    - final_answer: str
    - tool_calls: list[dict]
    - mode: "agent" / "chain" / "placeholder" / "error"
    - thread_id: str | None
    - intent: dict | None    # 仅 conductor 模式有
    """
    if not is_llm_available():
        return _placeholder_reply(user_message)

    effective_thread = thread_id or "default-thread"
    agent_mode = get_agent_mode()

    # 优先按 AGENT_MODE 走对应实现
    try:
        if agent_mode == "conductor":
            from agents.health_agent_conductor import run_conductor

            result = run_conductor(user_message, thread_id=effective_thread)
            result["mode"] = "conductor"
            return result
        else:
            from agents.health_agent_react import run_agent

            result = run_agent(user_message, thread_id=effective_thread)
            result["mode"] = "agent"
            return result
    except Exception as exc:  # noqa: BLE001
        logger.exception("agent (%s) failed, fallback to chat chain: %s", agent_mode, exc)

    # 回退到不带工具的 chat chain(无记忆)
    try:
        from agents.chains.chat_chain import run_chat
        from services.record_service import list_records

        profile = get_profile()
        record_count = len(list_records())
        text = run_chat(profile, record_count, user_message)
        return {
            "final_answer": text,
            "tool_calls": [],
            "mode": "chain",
            "thread_id": thread_id,
        }
    except Exception as exc:  # noqa: BLE001
        return _safe_fallback_reply(exc)


# 兼容旧接口名:页面层只取 final_answer 字段使用。
def answer_with_placeholder(user_message: str) -> str:
    return answer(user_message).get("final_answer", "")


# ============================================================
# 流式入口
# ============================================================

def answer_stream(user_message: str, thread_id: str | None = None):
    """流式对话入口,产出 (event_type, payload) 二元组。

    事件类型:
    - ("intent", dict):  仅 conductor 模式会有,意图分类完成后立即发出
    - ("token", str):    模型吐出的一段文本
    - ("done", dict):    流结束,payload 含 final_answer / tool_calls / mode / thread_id

    根据 AGENT_MODE 路由到 react 或 conductor 流式实现。

    Fallback 策略
    --------------
    - LLM 不可用 → 一次性 yield 占位回复的 token + done
    - Agent stream 异常 → 退回 answer()(非流式),把结果一次性 yield 出去
    """
    if not is_llm_available():
        placeholder = _placeholder_reply(user_message)
        text = placeholder.get("final_answer", "")
        if text:
            yield ("token", text)
        yield ("done", {**placeholder, "thread_id": thread_id})
        return

    effective_thread = thread_id or "default-thread"
    agent_mode = get_agent_mode()

    try:
        if agent_mode == "conductor":
            from agents.health_agent_conductor import run_conductor_stream

            stream_fn = run_conductor_stream
            mode_name = "conductor"
        else:
            from agents.health_agent_react import run_agent_stream

            stream_fn = run_agent_stream
            mode_name = "agent"

        done_payload: dict[str, Any] | None = None
        for event_type, payload in stream_fn(user_message, thread_id=effective_thread):
            if event_type == "intent":
                yield ("intent", payload)
            elif event_type == "token":
                yield ("token", payload)
            elif event_type == "done":
                done_payload = payload
        if done_payload is None:
            done_payload = {
                "final_answer": "",
                "tool_calls": [],
                "thread_id": effective_thread,
            }
        done_payload["mode"] = mode_name
        yield ("done", done_payload)
        return
    except Exception as exc:  # noqa: BLE001
        logger.exception(
            "agent stream (%s) failed, fallback to non-streaming answer: %s",
            agent_mode, exc,
        )

    # 退回非流式 answer(它内部还有更深一层 fallback 到 chat chain)
    try:
        fallback = answer(user_message, thread_id=thread_id)
        text = fallback.get("final_answer", "")
        if text:
            yield ("token", text)
        yield ("done", fallback)
    except Exception as exc:  # noqa: BLE001
        safe = _safe_fallback_reply(exc)
        if safe.get("final_answer"):
            yield ("token", safe["final_answer"])
        yield ("done", safe)