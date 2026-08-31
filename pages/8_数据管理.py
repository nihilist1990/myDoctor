"""数据管理页面。

设计重点
--------
- 用户可以导出本地所有个人数据(JSON)。
- 用户可以按区域删除数据,删除操作必须输入确认文本。
- 删除医疗记录时 service 会同步清理用户医疗记录向量库,避免隐私残留。
- 公共知识库不属于用户数据,不随用户数据清理。
"""

import streamlit as st

from services import auth_service
from services.data_management_service import (
    clear_all_user_data,
    clear_medical_records,
    clear_plan_tasks,
    clear_plans,
    clear_posture_assessments,
    clear_profile,
    clear_proposals,
    export_as_json_bytes,
    get_data_overview,
)
from storage.db import init_db
from ui.auth_widgets import render_sidebar_user

init_db()
auth_service.require_login()
render_sidebar_user()

user_id = st.session_state["user_id"]

st.title("🧹 数据管理")
st.caption("导出或删除本地保存的个人健康数据。")

st.warning(
    "本页面涉及敏感个人健康数据。删除操作不可恢复。"
    "建议在删除前先导出 JSON 备份。"
)

# ============================================================
# 数据概览
# ============================================================

overview = get_data_overview(user_id)

st.markdown("### 📊 数据概览")
col1, col2, col3, col4 = st.columns(4)
with col1:
    st.metric("健康档案", "有" if overview["has_profile"] else "无")
    st.metric("医疗记录", overview["medical_records"])
with col2:
    st.metric("健身计划", overview["fitness_plans"])
    st.metric("饮食计划", overview["diet_plans"])
with col3:
    st.metric("康复计划", overview["rehab_plans"])
    st.metric("体态评估", overview.get("posture_assessments", 0))
with col4:
    st.metric("AI 提议", overview["proposals"])

st.divider()

# ============================================================
# 导出
# ============================================================

st.markdown("### 📤 导出数据")
st.caption(
    "导出内容包括:健康档案、医疗记录、健身/饮食/康复/体态计划、体态照片评估、AI 提议历史。"
)

export_bytes = export_as_json_bytes(user_id)
st.download_button(
    label="⬇️ 下载 JSON 导出文件",
    data=export_bytes,
    file_name="mydoctor_export.json",
    mime="application/json",
    type="primary",
)

st.divider()

# ============================================================
# 删除工具函数
# ============================================================

def _confirm_box(label: str, key: str) -> bool:
    """统一的删除确认输入框。"""
    st.caption(f"如确认{label},请在下方输入 `DELETE`。")
    value = st.text_input("确认文本", key=key, placeholder="DELETE")
    return value == "DELETE"


# ============================================================
# 分区删除
# ============================================================

st.markdown("### 🗑️ 删除数据")

with st.expander("删除健康档案"):
    st.write("清空 user_profiles 中的所有个人档案字段,但保留空档案行。")
    if _confirm_box("删除健康档案", "confirm_clear_profile"):
        if st.button("确认删除健康档案", key="btn_clear_profile"):
            clear_profile(user_id)
            st.success("健康档案已清空。")
            st.rerun()

with st.expander("删除所有医疗记录"):
    st.write("删除 medical_records 表所有记录,并同步清理用户医疗记录向量索引。")
    st.info("公共知识库索引不会被删除。")
    if _confirm_box("删除所有医疗记录", "confirm_clear_records"):
        if st.button("确认删除医疗记录", key="btn_clear_records"):
            clear_medical_records(user_id)
            st.success("医疗记录及其向量索引已清空。")
            st.rerun()

with st.expander("删除所有计划"):
    st.write("删除健身/饮食/康复/体态计划,以及对应的计划生成任务记录。")
    if _confirm_box("删除所有计划", "confirm_clear_plans"):
        if st.button("确认删除所有计划", key="btn_clear_plans"):
            clear_plans(user_id)
            st.success("所有计划已删除。")
            st.rerun()

with st.expander("删除体态照片评估"):
    st.write(
        "删除 posture_assessments 表中的所有体态评估记录(含研判结论与问答过程)。"
        "原图从不落盘,删除后无图片残留;评估不进向量库,无需额外清理。"
    )
    if _confirm_box("删除体态照片评估", "confirm_clear_posture_assessments"):
        if st.button("确认删除体态评估", key="btn_clear_posture_assessments"):
            clear_posture_assessments(user_id)
            st.success("体态照片评估已删除。")
            st.rerun()

with st.expander("删除 AI 提议历史"):
    st.write("删除 pending_proposals 表中的所有 AI 提议历史。")
    if _confirm_box("删除 AI 提议历史", "confirm_clear_proposals"):
        if st.button("确认删除 AI 提议历史", key="btn_clear_proposals"):
            clear_proposals(user_id)
            st.success("AI 提议历史已删除。")
            st.rerun()

with st.expander("删除计划生成任务记录"):
    st.write("删除 plan_tasks 表中的后台生成任务与待确认计划记录(不影响已保存的计划)。")
    if _confirm_box("删除计划生成任务记录", "confirm_clear_plan_tasks"):
        if st.button("确认删除任务记录", key="btn_clear_plan_tasks"):
            clear_plan_tasks(user_id)
            st.success("计划生成任务记录已删除。")
            st.rerun()

with st.expander("⚠️ 清空全部用户数据"):
    st.error(
        "这会清空:健康档案、医疗记录、用户医疗记录向量索引、健身/饮食/康复/体态计划、"
        "体态照片评估、AI 提议历史。"
    )
    st.info("公共知识库索引不会被删除。")
    if _confirm_box("清空全部用户数据", "confirm_clear_all"):
        if st.button("永久清空全部用户数据", key="btn_clear_all", type="primary"):
            clear_all_user_data(user_id)
            st.success("全部用户数据已清空。")
            st.rerun()
