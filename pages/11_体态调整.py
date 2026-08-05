"""体态调整页面。

设计要点
--------
- 用户显式选目标体态问题 + 训练强度
- 不做时间轴/phase 推断
- 顶部有明确免责声明:非医学诊断,持续疼痛/神经症状请就医
- 展示规则引擎筛选出的候选动作,便于调试
- 保存历史方便复用
"""

import streamlit as st

from services import auth_service
from services.posture_service import (
    LEVEL_LABELS,
    delete_plan,
    generate_plan_stream,
    list_available_conditions,
    list_plans,
    save_plan,
)
from storage.db import init_db
from ui.auth_widgets import render_sidebar_user

init_db()
auth_service.require_login()
render_sidebar_user()

user_id = st.session_state["user_id"]

st.title("🧘 体态调整")
st.caption("针对头前引、含胸驼背等常见姿态问题的日常改善方案。")
st.warning(
    "本页面**不构成医学诊断**,也不承诺矫正效果。"
    "若出现持续疼痛、麻木、放射痛等症状,请就医评估。"
    "结构性问题(如脊柱侧弯、Scheuermann)需要专科处理,不适合自我训练。"
)

# ============================================================
# 顶部:目标 + 强度选择
# ============================================================

# 公共体态知识库,不需要 user_id(Q16.1):所有用户共享同一份 protocol_library
conditions = list_available_conditions()
if not conditions:
    st.info("体态知识库尚未初始化,请先构建 protocol_library.json。")
    st.stop()

condition_options = {c["condition_name_zh"]: c["condition"] for c in conditions}
default_condition_label = list(condition_options.keys())[0]

col_cond, col_level = st.columns([2, 1])
with col_cond:
    chosen_label = st.selectbox("选择要调整的体态问题", list(condition_options.keys()))
    chosen_condition = condition_options[chosen_label]
with col_level:
    level_options = list(LEVEL_LABELS.keys())
    level_display = {k: f"{k} · {v}" for k, v in LEVEL_LABELS.items()}
    chosen_level = st.selectbox(
        "训练强度",
        level_options,
        format_func=lambda k: level_display[k],
        index=0,
        help=(
            "gentle=温和入门(推荐从这开始);"
            "standard=常规训练;"
            "challenge=进阶训练。"
        ),
    )

# ============================================================
# 生成 + 历史
# ============================================================

generate_tab, history_tab = st.tabs(["生成方案", "历史方案"])

with generate_tab:
    with st.form("posture_plan_form"):
        user_intent = st.text_area(
            "额外补充(可选)",
            placeholder=(
                "例如:我每天久坐 8 小时、我不想用器械、我每天只能花 10 分钟练。"
            ),
            height=80,
        )
        submitted = st.form_submit_button("🧘 生成体态调整方案")

    if submitted:
        from ui.progress import render_plan_progress

        result = render_plan_progress(
            generate_plan_stream(
                user_id,
                condition=chosen_condition,
                training_level=chosen_level,
                user_intent=user_intent,
            ),
            running_label="AI 正在生成体态调整方案...",
            completed_label="体态调整方案已生成",
        )
        st.session_state.generated_posture_plan = result

    if "generated_posture_plan" in st.session_state:
        result = st.session_state.generated_posture_plan
        if not result.get("ok"):
            st.error(result.get("reason", "生成失败"))
        else:
            st.markdown("### 📋 生成结果")
            st.markdown(result["plan_text"])

            plan_json = result.get("plan_json") or {}

            red_flags = plan_json.get("red_flags") or []
            if red_flags:
                st.warning(
                    "**⚠️ 红色信号(出现任意一条请停止训练并考虑就医)**\n\n"
                    + "\n".join(f"- {f}" for f in red_flags)
                )

            specialists = plan_json.get("recommended_specialist") or []
            if specialists:
                st.info(
                    "**👨‍⚕️ 建议同时寻求的专业人士**\n\n"
                    + "\n".join(f"- {s}" for s in specialists)
                )

            rule_engine = plan_json.get("rule_engine") or {}
            if rule_engine.get("candidate_exercises"):
                with st.expander("🧠 规则引擎筛选出的候选动作"):
                    st.caption(
                        f"condition={rule_engine.get('condition')} · "
                        f"level={rule_engine.get('level')} · "
                        f"protocol={rule_engine.get('protocol_id')}"
                    )
                    for ex in rule_engine.get("candidate_exercises", []):
                        st.markdown(
                            f"- `{ex.get('exercise_id')}` **{ex.get('name_zh')}** · "
                            f"tags={ex.get('exercise_tags')}"
                        )

            if result.get("safety_notes"):
                st.caption(f"**安全提示**:{result['safety_notes']}")

            with st.expander("查看完整结构化方案 (JSON)"):
                st.json(plan_json)

            if st.button("💾 保存该方案"):
                plan_id = save_plan(
                    user_id,
                    target_condition=result.get("target_condition", chosen_label),
                    training_level=result.get("training_level", chosen_level),
                    plan_text=result["plan_text"],
                    safety_notes=result.get("safety_notes", ""),
                    plan_json=plan_json,
                )
                st.success(f"已保存体态方案 #{plan_id}")


with history_tab:
    plans = list_plans(user_id)
    if not plans:
        st.info("暂无历史体态方案。")
    else:
        for plan in plans:
            with st.container(border=True):
                target = plan.get("target_condition") or "(未明确目标)"
                level = plan.get("training_level", "")
                level_label = LEVEL_LABELS.get(level, level)
                st.write(f"**{target}**  ·  {level_label}")
                st.caption(plan.get("created_at", ""))
                st.markdown(plan.get("plan_text", ""))
                if plan.get("safety_notes"):
                    st.warning(plan["safety_notes"])
                if st.button("🗑️ 删除", key=f"delete_posture_{plan['id']}"):
                    delete_plan(user_id, plan["id"])
                    st.rerun()

# ============================================================
# 操作日志
# ============================================================
from ui.progress import render_recent_logs
render_recent_logs("plan_posture_generate", limit=5)
