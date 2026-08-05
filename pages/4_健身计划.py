import streamlit as st

from services import auth_service
from services.fitness_service import generate_plan_stream, list_plans, save_plan
from services.profile_service import get_profile
from storage.db import init_db
from ui.auth_widgets import render_sidebar_user

init_db()
auth_service.require_login()
render_sidebar_user()

user_id = st.session_state["user_id"]

st.title("🏃 健身计划")
st.caption("根据健康档案、运动目标和限制生成安全优先的训练计划。")

profile = get_profile(user_id)

plan_tab, history_tab = st.tabs(["生成计划", "历史计划"])

with plan_tab:
    st.subheader("当前档案摘要")
    col1, col2, col3 = st.columns(3)
    with col1:
        st.write(f"**目标：** {profile.get('fitness_goal') or '尚未填写'}")
    with col2:
        st.write(f"**水平：** {profile.get('training_level') or '尚未填写'}")
    with col3:
        st.write(f"**限制：** {profile.get('injuries') or '尚未填写'}")

    with st.form("fitness_plan_form"):
        goal = st.selectbox("训练目标", ["减脂", "增肌", "提升体能", "康复/恢复训练", "综合健康管理"])
        weekly_available_days = st.slider("每周可训练天数", 1, 7, int(profile.get("weekly_available_days") or 3))
        session_duration_minutes = st.slider(
            "每次训练时长（分钟）",
            15,
            120,
            int(profile.get("session_duration_minutes") or 40),
            step=5,
        )
        available_equipment = st.text_input("可用器械", value=profile.get("available_equipment") or "徒手、哑铃")
        injuries = st.text_input("运动限制/伤病", value=profile.get("injuries") or "")
        submitted = st.form_submit_button("生成计划")

    if submitted:
        from ui.progress import render_plan_progress

        draft = render_plan_progress(
            generate_plan_stream(
                user_id,
                profile,
                {
                    "goal": goal,
                    "weekly_available_days": weekly_available_days,
                    "session_duration_minutes": session_duration_minutes,
                    "available_equipment": available_equipment,
                    "injuries": injuries,
                },
            ),
            running_label="AI 正在生成结构化健身计划...",
            completed_label="健身计划已生成",
        )
        st.session_state.generated_plan = draft

    if "generated_plan" in st.session_state:
        draft = st.session_state.generated_plan
        st.markdown("### 生成结果")
        st.markdown(draft["plan_text"])
        st.warning(draft.get("safety_notes") or "")

        if draft.get("plan_json"):
            with st.expander("查看完整结构化计划 (JSON)"):
                st.json(draft["plan_json"])

        if st.button("保存该计划"):
            plan_id = save_plan(
                user_id,
                draft["goal"],
                draft["plan_text"],
                draft.get("safety_notes") or "",
                plan_json=draft.get("plan_json"),
            )
            st.success(f"已保存健身计划 #{plan_id}")

with history_tab:
    plans = list_plans(user_id)
    if not plans:
        st.info("暂无历史计划。")
    else:
        for plan in plans:
            with st.container(border=True):
                st.write(f"**{plan['goal']}**")
                st.caption(plan["created_at"])
                st.markdown(plan["plan_text"])
                st.warning(plan.get("safety_notes") or "")

# ============================================================
# 操作日志
# ============================================================
from ui.progress import render_recent_logs
render_recent_logs("plan_fitness_generate", limit=5)
