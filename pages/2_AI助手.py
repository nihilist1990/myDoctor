"""AI 助手页面。

设计重点
--------
- 调用真正的 React Agent,带工具调用 + 多轮记忆 + 写入提议机制。
- 顶部展示"待确认提议"卡片,用户必须主动 Save 或 Reject,Agent 不能直接写库。
- thread_id 存在 st.session_state,跨 rerun 稳定,实现持续会话。
"""

import json
import uuid

import streamlit as st

from agents.health_agent import answer_stream
from agents.prompts import MEDICAL_SAFETY_DISCLAIMER
from services import auth_service
from services.proactive_care_service import collect_care_signals
from services.proposal_service import (
    accept_proposal,
    field_label,
    list_pending_proposals,
    reject_proposal,
)
from storage.db import init_db
from ui.auth_widgets import render_sidebar_user

init_db()
auth_service.require_login()
render_sidebar_user()

user_id = st.session_state["user_id"]

st.title("💬 AI 助手")
st.caption("基于 LangGraph React Agent,带工具调用 + 多轮对话记忆 + 用户确认式写入。")
st.warning(MEDICAL_SAFETY_DISCLAIMER)


def _new_thread() -> str:
    return f"chat-{uuid.uuid4()}"


def _reset_conversation() -> None:
    """重置对话:新建 thread_id,清空 UI 历史,并清空 Agent 内部 checkpointer。"""
    old_thread = st.session_state.get("chat_thread_id")
    if old_thread:
        try:
            from agents.health_agent_react import reset_thread

            reset_thread(old_thread)
        except Exception:  # noqa: BLE001
            pass

    st.session_state.chat_thread_id = _new_thread()
    st.session_state.chat_messages = [
        {
            "role": "assistant",
            "content": "已开启新对话。你可以问我:你的档案、最近医疗记录、健身建议等。",
            "tool_calls": [],
        }
    ]


# 初始化会话状态
if "chat_thread_id" not in st.session_state:
    st.session_state.chat_thread_id = _new_thread()

if "chat_messages" not in st.session_state:
    st.session_state.chat_messages = [
        {
            "role": "assistant",
            "content": "你好,我是 MyDoctor AI。可以问我:你的档案、最近医疗记录、健身建议等。",
            "tool_calls": [],
        }
    ]


# ============================================================
# 顶部:主动关怀卡片
# ============================================================

_CARE_LEVEL_STYLES = {
    "danger": ("🚨 需要立即关注", st.error),
    "warn": ("⚠️ 有几件事值得留意", st.warning),
    "info": ("👋 一切正常,聊聊?", st.success),
}


def _render_care_card() -> None:
    """打招呼卡片:收集用户当前值得关心的信号并展示。"""
    signals = collect_care_signals(user_id)
    top_level = signals.get("top_level", "info")
    header_text, renderer = _CARE_LEVEL_STYLES.get(top_level, _CARE_LEVEL_STYLES["info"])

    with st.container(border=True):
        renderer(f"**{header_text}**\n\n{signals.get('greeting_hint','')}")

        rehab_signals = signals.get("rehab_signals") or []
        if rehab_signals:
            st.markdown("**康复计划提醒**")
            for s in rehab_signals:
                icon = {"danger": "🔴", "warn": "🟡", "info": "🟢"}.get(s["level"], "")
                st.markdown(
                    f"- {icon} 计划 #{s['plan_id']} · {s.get('target','')} · "
                    f"{s.get('message','')}"
                )

        urgent = signals.get("urgent_records") or []
        if urgent:
            st.markdown("**近期高风险医疗记录**")
            for r in urgent:
                badge = "❗" if r.get("urgent_warning") else "🔴"
                st.markdown(
                    f"- {badge} #{r['id']} {r.get('record_type','')} "
                    f"{r.get('record_date','')} · {r.get('title','')}"
                )

        pending_count = signals.get("pending_proposal_count", 0)
        if pending_count:
            st.caption(f"还有 {pending_count} 条 AI 提议未处理。")

        # 快捷入口:让 AI 直接查看当前情况
        col_ask, col_reset = st.columns([1, 1])
        with col_ask:
            if st.button("🤖 让 AI 帮我看看最近怎么样", use_container_width=True):
                st.session_state.chat_pending_prompt = (
                    "帮我看看最近的康复训练反馈和医疗记录趋势,给我一个简短复盘和下一步建议。"
                )
                st.rerun()


_render_care_card()


# ============================================================
# 顶部:待确认提议卡片
# ============================================================

def _render_pending_proposals() -> None:
    """渲染所有 pending 的 AI 提议;用户必须主动确认才会落库。"""
    proposals = list_pending_proposals(user_id)
    if not proposals:
        return

    st.markdown("### 📋 待你确认的 AI 提议")
    st.caption("AI 在对话中识别出可能值得保存的长期信息,请你决定是否更新档案。")

    for proposal in proposals:
        proposal_id = proposal["id"]
        field = proposal["target_field"]
        label = field_label(field)
        current = proposal.get("current_value") or "(空)"
        proposed = proposal["proposed_value"]
        reason = proposal.get("reason") or "(未填)"

        with st.container(border=True):
            st.markdown(f"**提议 #{proposal_id} · 字段:`{field}` ({label})**")
            col_l, col_r = st.columns(2)
            with col_l:
                st.markdown("**当前值**")
                st.code(current, language="text")
            with col_r:
                st.markdown("**AI 提议值**")
                st.code(proposed, language="text")
            st.caption(f"AI 提议原因: {reason}")

            mode = st.radio(
                "合并方式",
                ["追加(默认,推荐)", "覆盖现有值"],
                horizontal=True,
                key=f"merge_mode_{proposal_id}",
            )
            mode_key = "append" if mode.startswith("追加") else "overwrite"

            btn_save, btn_reject, _ = st.columns([1, 1, 4])
            with btn_save:
                if st.button("💾 保存", key=f"accept_{proposal_id}", type="primary"):
                    result = accept_proposal(user_id, proposal_id, mode=mode_key)
                    if result.get("ok"):
                        st.success(
                            f"已保存到档案。字段 `{field}` 当前值: {result['final_value']}"
                        )
                        st.rerun()
                    else:
                        st.error(result.get("error", "保存失败"))
            with btn_reject:
                if st.button("🗑️ 忽略", key=f"reject_{proposal_id}"):
                    reject_proposal(user_id, proposal_id)
                    st.rerun()

    st.divider()


_render_pending_proposals()


# ============================================================
# 顶部操作栏:新对话 + 当前 thread_id 显示
# ============================================================

col_btn, col_info = st.columns([1, 4])
with col_btn:
    if st.button("🆕 新对话", use_container_width=True):
        _reset_conversation()
        st.rerun()
with col_info:
    st.caption(f"当前会话 ID: `{st.session_state.chat_thread_id[:16]}...`(记忆作用范围)")


def _render_tool_calls(tool_calls: list[dict]) -> None:
    """把 Agent 调用工具的过程渲染到展开区。"""
    if not tool_calls:
        return
    with st.expander(f"🔧 Agent 调用了 {len(tool_calls)} 个工具(点击查看)"):
        for i, call in enumerate(tool_calls, 1):
            st.markdown(f"**步骤 {i}: 调用 `{call.get('tool', '')}`**")
            args = call.get("args") or {}
            if args:
                st.markdown("参数:")
                st.code(json.dumps(args, ensure_ascii=False, indent=2), language="json")
            result = call.get("result")
            if result:
                st.markdown("返回:")
                try:
                    parsed = json.loads(result)
                    st.code(json.dumps(parsed, ensure_ascii=False, indent=2), language="json")
                except (json.JSONDecodeError, TypeError):
                    st.code(str(result))
            st.divider()


# 渲染历史消息
for message in st.session_state.chat_messages:
    with st.chat_message(message["role"]):
        st.write(message["content"])
        if message["role"] == "assistant":
            _render_tool_calls(message.get("tool_calls", []))


user_message = st.chat_input("请输入你的健康或健身问题...")

# 关怀卡片里的"帮我看看最近怎么样"按钮会写入这个 pending prompt,
# 这里消费一次,让它像用户主动输入一样触发一次问答。
if not user_message and st.session_state.get("chat_pending_prompt"):
    user_message = st.session_state.pop("chat_pending_prompt")

if user_message:
    st.session_state.chat_messages.append(
        {"role": "user", "content": user_message, "tool_calls": []}
    )
    with st.chat_message("user"):
        st.write(user_message)

    # 流式渲染助手回答
    with st.chat_message("assistant"):
        # 工具调用阶段没有可流的文本,显示一个临时 spinner 提示用户在等
        thinking_placeholder = st.empty()
        thinking_placeholder.markdown("_思考中..._")

        # 意图徽章(只有 conductor 模式才会出现 intent 事件)
        intent_placeholder = st.empty()

        answer_placeholder = st.empty()
        streamed_text = ""
        final_payload: dict = {}
        intent_info: dict = {}

        for event_type, payload in answer_stream(
            user_message,
            thread_id=st.session_state.chat_thread_id,
            user_id=user_id,
        ):
            if event_type == "intent":
                intent_info = payload or {}
                category = intent_info.get("category", "")
                badge = {
                    "urgent": "🚨 紧急",
                    "qa": "💬 咨询",
                    "record_mgmt": "📝 记录管理",
                    "unsupported": "🚫 不支持",
                }.get(category, category)
                intent_placeholder.caption(
                    f"意图分类:{badge}(置信度 {intent_info.get('confidence', 0):.2f})"
                )
            elif event_type == "token":
                # 第一个 token 到达后,清掉"思考中"提示
                if not streamed_text:
                    thinking_placeholder.empty()
                streamed_text += payload
                # ▌ 是打字机光标,流结束后会去掉
                answer_placeholder.markdown(streamed_text + "▌")
            elif event_type == "done":
                final_payload = payload

        # 流结束:去掉光标
        thinking_placeholder.empty()
        final_text = streamed_text or final_payload.get("final_answer", "")
        answer_placeholder.markdown(final_text)

        tool_calls = final_payload.get("tool_calls", [])
        _render_tool_calls(tool_calls)

    st.session_state.chat_messages.append(
        {
            "role": "assistant",
            "content": final_text,
            "tool_calls": tool_calls,
        }
    )

    # 如果本轮 Agent 调用了提议工具,强制 rerun 让顶部提议卡片立即出现
    if any(
        call.get("tool") == "propose_profile_update_tool"
        for call in tool_calls
    ):
        st.rerun()