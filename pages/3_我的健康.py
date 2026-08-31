"""我的健康:统一的个人信息录入入口。

合并了原来的"我的档案"和"医疗记录"两个页面。用户只需在这一个页面维护:
- 健康档案 tab:基础信息、医疗信息、健身/饮食偏好(单例 user_profiles)
- 医疗记录 tab:体检/就诊/检查/用药/症状等多条文档(medical_records)

数据模型不变,service 层零改动——只是把两个入口合并成一个。
"""

import json

import streamlit as st

from config.settings import is_embedding_available
from services import auth_service
from services.profile_service import get_profile, save_profile
from services.record_service import (
    create_record,
    delete_record,
    draft_summary,
    get_record,
    list_records,
)
from storage.db import init_db
from ui.auth_widgets import render_sidebar_user
from ui.posture_assessment_widget import render_posture_assessment_tab

init_db()
auth_service.require_login()
render_sidebar_user()

user_id = st.session_state["user_id"]

st.title("🧬 我的健康")
st.caption("在一个页面维护你的健康档案和医疗记录,这些信息会用于所有计划的安全生成。")

profile_tab, records_tab, posture_tab = st.tabs(
    ["📋 健康档案", "🗂️ 医疗记录", "📷 体态评估"]
)

# ============================================================
# 健康档案(原 5_我的档案.py)
# ============================================================
with profile_tab:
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
        lifestyle_notes = st.text_area("生活作息/方式备注", value=profile.get("lifestyle_notes") or "")

        st.subheader("医疗信息")
        st.caption("手术史、伤病等信息会作为健身/康复计划的硬性安全依据,请如实填写。")
        chronic_conditions = st.text_area("慢性病", value=profile.get("chronic_conditions") or "")
        allergies = st.text_area("过敏史", value=profile.get("allergies") or "")
        current_medications = st.text_area("当前用药", value=profile.get("current_medications") or "")
        surgery_history = st.text_area(
            "手术史",
            value=profile.get("surgery_history") or "",
            placeholder="例如:三个月前右膝半月板缝合手术",
        )
        family_history = st.text_area("家族病史", value=profile.get("family_history") or "")
        contraindications = st.text_area("禁忌/医生明确限制", value=profile.get("contraindications") or "")

        st.subheader("运动与饮食偏好")
        col3, col4 = st.columns(2)
        with col3:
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
        with col4:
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
            },
        )
        st.success("健康档案已保存。")


# ============================================================
# 医疗记录(原 3_医疗记录.py)
# ============================================================
with records_tab:
    RISK_BADGES = {
        "high": "🔴 高风险",
        "medium": "🟡 中风险",
        "low": "🟢 低风险",
    }

    with st.expander("🔍 向量索引(用于 AI 语义检索)"):
        if not is_embedding_available():
            st.info("当前未配置 ARK_EMBEDDING_MODEL,语义检索未启用。")
            st.caption(
                "在 .env 中加上 `ARK_EMBEDDING_MODEL=ep-xxxxx`(方舟控制台创建的 "
                "embedding endpoint)即可启用。"
            )
        else:
            st.caption(
                "新增/删除记录时索引会自动同步。如果你想批量重建索引(例如改了切分策略,"
                "或想把之前未索引的存量记录补进去),点击下方按钮。"
            )
            if st.button("🔁 重建所有医疗记录的向量索引"):
                with st.spinner("正在重建索引,这可能需要 10-60 秒..."):
                    from agents.retrieval.medical_record_indexer import reindex_all

                    all_records = list_records(user_id)
                    stats = reindex_all(user_id, all_records)
                st.success(
                    f"重建完成:已索引 {stats['records_indexed']} 条记录,"
                    f"共 {stats['chunks_total']} 个片段(跳过 {stats['records_skipped']} 条空记录)。"
                )

    list_tab, create_tab, detail_tab = st.tabs(["记录列表", "新增记录", "记录详情"])

    with list_tab:
        record_type_filter = st.selectbox(
            "筛选记录类型",
            ["全部", "体检报告", "就诊记录", "检查报告", "用药记录", "症状记录", "其他"],
        )
        records = list_records(user_id, record_type_filter)

        if not records:
            st.info("暂无记录。你可以切换到“新增记录”添加第一条医疗记录。")
        else:
            for record in records:
                with st.container(border=True):
                    badge = RISK_BADGES.get(record.get("risk_level"), "")
                    st.write(f"**{record['title']}** {badge}")
                    st.caption(
                        f"#{record['id']} · {record['record_type']} · "
                        f"{record.get('record_date') or '未填写日期'}"
                    )
                    st.write(record.get("ai_summary") or "暂无摘要")
                    if record.get("urgent_warning"):
                        st.error("❗ 该记录存在紧急信号,请立即就医。")
                    if st.button("删除", key=f"delete_{record['id']}"):
                        delete_record(user_id, record["id"])
                        st.rerun()

    with create_tab:
        with st.form("create_record_form"):
            record_type = st.selectbox(
                "记录类型",
                ["体检报告", "就诊记录", "检查报告", "用药记录", "症状记录", "其他"],
            )
            title = st.text_input("标题", placeholder="例如:年度体检报告")
            record_date = st.date_input("记录日期", value=None)
            original_text = st.text_area(
                "原始内容",
                height=240,
                placeholder="在这里粘贴体检报告、医生建议、检查结果或症状记录...",
            )
            submitted = st.form_submit_button("解析并保存")

        if submitted:
            if not title.strip():
                st.error("请填写标题。")
            elif not original_text.strip():
                st.error("请填写原始内容。")
            else:
                with st.spinner("AI 正在结构化解析记录..."):
                    summary = draft_summary(
                        user_id, original_text, record_type=record_type, title=title.strip()
                    )
                record_id = create_record(
                    user_id,
                    {
                        "record_type": record_type,
                        "title": title.strip(),
                        "record_date": record_date.isoformat() if record_date else None,
                        "original_text": original_text,
                        **summary,
                    },
                )
                st.success(f"已保存医疗记录 #{record_id}")
                if summary.get("urgent_warning"):
                    st.error("❗ 该记录被判定为紧急信号,请立即就医确认。")
                elif summary.get("risk_level") == "high":
                    st.warning("⚠️ 该记录风险等级为高,请尽快咨询医生。")

        from ui.progress import render_recent_logs
        render_recent_logs("record_summarize", limit=5)

    with detail_tab:
        records = list_records(user_id)
        if not records:
            st.info("暂无记录可查看。")
        else:
            record_options = {f"#{r['id']} {r['title']}": r["id"] for r in records}
            selected_label = st.selectbox("选择记录", list(record_options.keys()))
            selected = get_record(user_id, record_options[selected_label])

            if selected:
                badge = RISK_BADGES.get(selected.get("risk_level"), "")
                st.subheader(f"{selected['title']}  {badge}")
                st.caption(
                    f"{selected['record_type']} · {selected.get('record_date') or '未填写日期'}"
                )

                if selected.get("urgent_warning"):
                    st.error("❗ 紧急信号:请立即咨询医生或拨打急救电话。")

                structured: dict = {}
                try:
                    structured = json.loads(selected.get("structured_data_json") or "{}")
                except json.JSONDecodeError:
                    structured = {}

                st.markdown("### AI 摘要")
                st.write(selected.get("ai_summary") or "暂无摘要")

                findings = structured.get("key_findings") or []
                if findings:
                    st.markdown("### 关键发现")
                    for item in findings:
                        st.markdown(f"- {item}")

                indicators = structured.get("abnormal_indicators") or []
                if indicators:
                    st.markdown("### 异常指标")
                    st.table(
                        [
                            {
                                "指标": i.get("name", ""),
                                "数值": i.get("value", ""),
                                "状态": i.get("status", ""),
                            }
                            for i in indicators
                        ]
                    )

                st.markdown("### 风险提示")
                st.warning(selected.get("risk_notes") or "暂无风险提示")

                with st.expander("查看完整结构化数据(JSON)"):
                    st.json(structured or {"note": "无结构化数据"})

                st.markdown("### 原始文本")
                st.text_area(
                    "原始文本",
                    selected.get("original_text") or "",
                    height=220,
                    disabled=True,
                )


# ============================================================
# 体态照片评估(VLM ⇄ LLM 多轮研判 → 用户确认)
# ============================================================
with posture_tab:
    render_posture_assessment_tab(user_id)
