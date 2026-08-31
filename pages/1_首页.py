import streamlit as st

from agents.prompts import MEDICAL_SAFETY_DISCLAIMER
from services import auth_service
from services.fitness_service import list_plans
from services.profile_service import get_profile
from services.record_service import list_records
from storage.db import init_db
from ui.auth_widgets import render_sidebar_user

init_db()
auth_service.require_login()
render_sidebar_user()

user_id = st.session_state["user_id"]

st.title("🏠 首页")
st.caption("健康档案、医疗记录和健身计划概览")
st.warning(MEDICAL_SAFETY_DISCLAIMER)

profile = get_profile(user_id)
records = list_records(user_id)
plans = list_plans(user_id)

filled_fields = [value for value in profile.values() if value not in (None, "")]
profile_completion = min(int(len(filled_fields) / 24 * 100), 100)

col1, col2, col3 = st.columns(3)
with col1:
    st.metric("健康档案完整度", f"{profile_completion}%")
with col2:
    st.metric("医疗记录", len(records))
with col3:
    st.metric("健身计划", len(plans))

st.divider()

left, right = st.columns(2)

with left:
    st.subheader("当前健康目标")
    st.write(f"**健身目标：** {profile.get('fitness_goal') or '尚未填写'}")
    st.write(f"**训练水平：** {profile.get('training_level') or '尚未填写'}")
    st.write(f"**运动限制：** {profile.get('injuries') or '尚未填写'}")
    st.write(f"**过敏史：** {profile.get('allergies') or '尚未填写'}")

with right:
    st.subheader("今日建议")
    st.markdown(
        """
        - 如果你还没有填写档案，请先完善基础信息。
        - 如果存在膝盖、腰部或慢性病限制，生成计划前请明确记录。
        - 运动中出现明显疼痛、胸闷或头晕，应立即停止并考虑就医。
        """
    )

st.divider()

st.subheader("最近医疗记录")
if not records:
    st.info("暂无医疗记录。请前往“我的健康”页面添加。")
else:
    for record in records[:5]:
        with st.container(border=True):
            risk_level = record.get("risk_level")
            badge = {
                "high": "🔴 高风险",
                "medium": "🟡 中风险",
                "low": "🟢 低风险",
            }.get(risk_level, "")
            st.write(f"**{record['title']}** {badge}")
            st.caption(f"{record['record_type']} · {record.get('record_date') or '未填写日期'}")
            st.write(record.get("ai_summary") or "暂无摘要")
            if record.get("urgent_warning"):
                st.error("❗ 该记录存在紧急信号,请立即就医确认。")
