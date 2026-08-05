"""操作日志页面。

展示所有 LLM 调用和关键操作的日志，包括 AI 助手、康复/饮食/体态/健身计划生成、医疗记录解析等。
"""

import json

import streamlit as st

from services import auth_service
from services.log_service import count_logs, list_logs
from storage.db import init_db
from ui.auth_widgets import render_sidebar_user

init_db()
auth_service.require_login()
render_sidebar_user()

user_id = st.session_state["user_id"]

st.title("📋 操作日志")
st.caption("记录所有 LLM 调用和关键操作，包括调用方、耗时、状态等。")
st.caption("只显示当前账户自己的操作日志(系统级事件不在此展示)。")

LOG_TYPE_LABELS = {
    "agent_chat": "AI 对话",
    "agent_tool_call": "工具调用",
    "plan_rehab_generate": "康复计划生成",
    "plan_diet_generate": "饮食计划生成",
    "plan_posture_generate": "体态方案生成",
    "plan_fitness_generate": "健身计划生成",
    "record_summarize": "医疗记录解析",
}

SOURCE_OPTIONS = [None] + list(LOG_TYPE_LABELS.values())

# ============================================================
# 筛选器
# ============================================================
col_filter, col_limit = st.columns([3, 1])
with col_filter:
    log_type_filter = st.selectbox(
        "筛选类型",
        [None] + list(LOG_TYPE_LABELS.keys()),
        format_func=lambda x: "全部" if x is None else LOG_TYPE_LABELS.get(x, x),
    )
with col_limit:
    limit = st.selectbox("显示条数", [20, 50, 100, 200], index=1)

# ============================================================
# 统计概览
# ============================================================
total = count_logs(user_id)
cols = st.columns(5)
renderers = [
    ("全部", total, ""),
    ("成功", count_logs(user_id, source="success"), "✅"),
    ("失败", count_logs(user_id, source="failed"), "❌"),
    ("康复", count_logs(user_id, log_type="plan_rehab_generate"), "🩹"),
    ("饮食", count_logs(user_id, log_type="plan_diet_generate"), "🥗"),
]
for i, (label, count, emoji) in enumerate(renderers):
    cols[i].metric(f"{emoji} {label}", count)

# ============================================================
# 日志列表
# ============================================================
logs = list_logs(user_id, limit=limit, log_type=log_type_filter)

if not logs:
    st.info("暂无操作日志。")
    st.stop()

for log_entry in logs:
    log_id = log_entry["id"]
    log_type = log_entry.get("log_type", "")
    source = log_entry.get("source", "")
    status = log_entry.get("status", "")
    summary = log_entry.get("summary", "")
    duration_ms = log_entry.get("duration_ms")
    created_at = log_entry.get("created_at", "")

    with st.container(border=True):
        col1, col2, col3, col4 = st.columns([2, 1, 1, 1])
        with col1:
            label = LOG_TYPE_LABELS.get(log_type, log_type)
            st.markdown(f"**{label}** #{log_id}")
        with col2:
            st.caption(f"来源:{source}")
        with col3:
            status_emoji = {"success": "✅", "failed": "❌", "running": "⏳"}.get(status, "❓")
            st.caption(f"{status_emoji} {status}")
        with col4:
            if duration_ms is not None:
                sec = duration_ms / 1000
                st.caption(f"⏱ {sec:.1f}s")

        st.write(summary)
        st.caption(created_at)

        if log_entry.get("input_json") or log_entry.get("output_json") or log_entry.get("error_message"):
            with st.expander(f"查看详情 #{log_id}"):
                if log_entry.get("input_json"):
                    st.markdown("**输入参数**")
                    try:
                        st.json(json.loads(log_entry["input_json"]))
                    except (json.JSONDecodeError, TypeError):
                        st.code(log_entry["input_json"])
                if log_entry.get("output_json"):
                    st.markdown("**输出摘要**")
                    try:
                        st.json(json.loads(log_entry["output_json"]))
                    except (json.JSONDecodeError, TypeError):
                        st.code(log_entry["output_json"])
                if log_entry.get("error_message"):
                    st.error(log_entry["error_message"])