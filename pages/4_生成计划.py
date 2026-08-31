"""生成计划:唯一的计划生成入口。

合并了原来的健身/饮食/康复/体态/综合五个生成页面。用户勾选需要的领域,
填一次场景描述,后台异步生成(comprehensive 任务),完成后在这里确认保存。

所有领域共享同一份健康上下文(HealthContext)和手术/伤病安全门,
不会再出现"健身计划不知道用户做过半月板手术"这类字段级遗漏。
"""

import streamlit as st

from services import auth_service
from services.plan_task_service import submit_task
from storage.db import init_db
from ui.auth_widgets import render_sidebar_user
from ui.plan_task_panel import render_task_panel

init_db()
auth_service.require_login()
render_sidebar_user()

user_id = st.session_state["user_id"]

st.title("🎯 生成计划")
st.caption(
    "勾选需要的计划类型,描述你的场景。各领域 Agent 会共享你的健康档案、"
    "手术史和医疗记录,自动规避高风险动作。生成在后台进行,可随时离开页面。"
)

DOMAIN_LABELS = {
    "rehab": "康复计划",
    "diet": "饮食计划",
    "fitness": "健身计划",
    "posture": "体态调整",
}

DOMAIN_ICONS = {
    "rehab": "🩹",
    "diet": "🥗",
    "fitness": "🏃",
    "posture": "🧘",
}

# ============================================================
# 任务面板:有进行中/待确认任务时接管,不显示表单
# ============================================================
task_active = render_task_panel(user_id, "comprehensive", "🎯 计划")

if not task_active:
    with st.form("unified_plan_form"):
        st.markdown("### 选择要创建的计划")
        col1, col2 = st.columns(2)
        selected_domains: list[str] = []
        with col1:
            for domain in ["rehab", "diet"]:
                label = f"{DOMAIN_ICONS[domain]} {DOMAIN_LABELS[domain]}"
                if st.checkbox(label, key=f"chk_{domain}", value=True):
                    selected_domains.append(domain)
        with col2:
            for domain in ["fitness", "posture"]:
                label = f"{DOMAIN_ICONS[domain]} {DOMAIN_LABELS[domain]}"
                if st.checkbox(label, key=f"chk_{domain}", value=True):
                    selected_domains.append(domain)

        st.markdown("### 场景描述(所有计划共享)")
        scenario_description = st.text_area(
            "",
            placeholder="例如: 右膝半月板修复术后第 12 周,想控制体重并恢复训练",
            height=80,
            key="unified_scenario",
        )

        user_intent = st.text_area(
            "额外诉求(可选)",
            placeholder="例如: 以无器械动作为主,饮食清淡",
            height=80,
            key="unified_intent",
        )

        # 仅勾选康复时显示阶段选择
        forced_phase = None
        if "rehab" in selected_domains and len(selected_domains) == 1:
            phase_options = ["(auto) 让 AI 判定", "acute", "subacute", "recovery", "strengthening"]
            chosen_phase = st.selectbox(
                "康复阶段(默认 AI 判定,可手动覆盖)",
                phase_options,
                index=0,
                help=(
                    "acute=急性期(0-72h);subacute=亚急性;recovery=恢复期;"
                    "strengthening=强化期。多领域同时生成时由 AI 自动判定。"
                ),
            )
            if not chosen_phase.startswith("(auto)"):
                forced_phase = chosen_phase

        submitted = st.form_submit_button(
            "🚀 生成计划",
            type="primary",
            disabled=not selected_domains,
        )

    if submitted and selected_domains:
        submit_task(
            user_id,
            "comprehensive",
            {
                "scenario_description": scenario_description,
                "user_intent": user_intent,
                "selected_domains": selected_domains,
                "forced_phase": forced_phase,
            },
            title=(scenario_description or "综合计划")[:40],
        )
        st.rerun()
    elif submitted:
        st.warning("请至少选择一个计划类型。")
