import streamlit as st

from services import auth_service
from services.profile_service import get_profile, save_profile
from storage.db import init_db
from ui.auth_widgets import render_sidebar_user

init_db()
auth_service.require_login()
render_sidebar_user()

user_id = st.session_state["user_id"]

st.title("👤 我的档案")
st.caption("维护个人基础信息、医疗信息、健身目标和偏好。")

profile = get_profile(user_id)

with st.form("profile_form"):
    st.subheader("基础信息")
    col1, col2 = st.columns(2)
    with col1:
        name = st.text_input("姓名/昵称", value=profile.get("name") or "")
        age = st.number_input("年龄", min_value=0, max_value=120, value=int(profile.get("age") or 0))
        gender = st.selectbox("性别", ["", "男", "女", "其他/不便透露"], index=["", "男", "女", "其他/不便透露"].index(profile.get("gender") or ""))
    with col2:
        height_cm = st.number_input("身高 cm", min_value=0.0, max_value=250.0, value=float(profile.get("height_cm") or 0.0))
        weight_kg = st.number_input("体重 kg", min_value=0.0, max_value=300.0, value=float(profile.get("weight_kg") or 0.0))
        occupation = st.text_input("职业", value=profile.get("occupation") or "")
    lifestyle_notes = st.text_area("生活方式备注", value=profile.get("lifestyle_notes") or "")

    st.subheader("医疗信息")
    chronic_conditions = st.text_area("慢性病", value=profile.get("chronic_conditions") or "")
    allergies = st.text_area("过敏史", value=profile.get("allergies") or "")
    current_medications = st.text_area("当前用药", value=profile.get("current_medications") or "")
    surgery_history = st.text_area("手术史", value=profile.get("surgery_history") or "")
    family_history = st.text_area("家族病史", value=profile.get("family_history") or "")
    contraindications = st.text_area("禁忌/医生明确限制", value=profile.get("contraindications") or "")

    st.subheader("健身信息")
    fitness_goal = st.selectbox(
        "健身目标",
        ["", "减脂", "增肌", "提升体能", "康复/恢复训练", "综合健康管理"],
        index=["", "减脂", "增肌", "提升体能", "康复/恢复训练", "综合健康管理"].index(profile.get("fitness_goal") or ""),
    )
    training_level = st.selectbox(
        "训练水平",
        ["", "新手", "初级", "中级", "高级"],
        index=["", "新手", "初级", "中级", "高级"].index(profile.get("training_level") or ""),
    )
    weekly_available_days = st.slider("每周可训练天数", 0, 7, int(profile.get("weekly_available_days") or 3))
    session_duration_minutes = st.slider("每次训练时长（分钟）", 0, 120, int(profile.get("session_duration_minutes") or 40), step=5)
    available_equipment = st.text_input("可用器械", value=profile.get("available_equipment") or "")
    preferred_exercises = st.text_input("喜欢的运动", value=profile.get("preferred_exercises") or "")
    disliked_exercises = st.text_input("不喜欢的运动", value=profile.get("disliked_exercises") or "")
    injuries = st.text_area("运动伤病/限制", value=profile.get("injuries") or "")
    diet_preferences = st.text_area("饮食偏好/忌口", value=profile.get("diet_preferences") or "")
    response_preference = st.selectbox(
        "AI 回答偏好",
        ["", "简洁", "详细解释", "先结论后解释"],
        index=["", "简洁", "详细解释", "先结论后解释"].index(profile.get("response_preference") or ""),
    )

    submitted = st.form_submit_button("保存档案")

if submitted:
    save_profile(
        user_id,
        {
            "name": name,
            "age": age or None,
            "gender": gender,
            "height_cm": height_cm or None,
            "weight_kg": weight_kg or None,
            "occupation": occupation,
            "lifestyle_notes": lifestyle_notes,
            "chronic_conditions": chronic_conditions,
            "allergies": allergies,
            "current_medications": current_medications,
            "surgery_history": surgery_history,
            "family_history": family_history,
            "contraindications": contraindications,
            "fitness_goal": fitness_goal,
            "training_level": training_level,
            "weekly_available_days": weekly_available_days,
            "session_duration_minutes": session_duration_minutes,
            "available_equipment": available_equipment,
            "preferred_exercises": preferred_exercises,
            "disliked_exercises": disliked_exercises,
            "injuries": injuries,
            "diet_preferences": diet_preferences,
            "response_preference": response_preference,
        }
    )
    st.success("健康档案已保存。")
