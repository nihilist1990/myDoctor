"""我的计划:查看和管理已保存的所有计划。

按领域分 tab 展示健身/饮食/康复/体态计划。康复计划在这里承载完整的
反馈闭环(每日反馈、趋势、暂停、退阶/进阶),UI 逻辑在
``ui/rehab_feedback_panel.py``。

生成计划统一在"生成计划"页;本页只读 + 反馈 + 删除。
"""

import json

import streamlit as st

from services import auth_service
from services.diet_service import delete_plan as delete_diet
from services.diet_service import list_plans as list_diet
from services.fitness_service import delete_plan as delete_fitness
from services.fitness_service import list_plans as list_fitness
from services.posture_service import delete_plan as delete_posture
from services.posture_service import list_plans as list_posture
from services.rehab_service import PHASE_LABELS, delete_plan as delete_rehab
from services.rehab_service import list_plans as list_rehab
from storage.db import init_db
from ui.auth_widgets import render_sidebar_user
from ui.rehab_feedback_panel import (
    render_feedback_advisor,
    render_feedback_history,
    render_plan_days,
)

init_db()
auth_service.require_login()
render_sidebar_user()

user_id = st.session_state["user_id"]

st.title("📋 我的计划")
st.caption("查看已保存的计划。康复计划可在此记录每日训练反馈并获得进阶/退阶建议。")

rehab_tab, fitness_tab, diet_tab, posture_tab = st.tabs(
    ["🩹 康复", "🏃 健身", "🥗 饮食", "🧘 体态"]
)


def _parse_plan_json(raw):
    try:
        return json.loads(raw or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}


# ============================================================
# 康复(含反馈闭环)
# ============================================================
with rehab_tab:
    plans = list_rehab(user_id)
    if not plans:
        st.info("暂无康复计划。请到「生成计划」页生成。")
    else:
        for plan in plans:
            target = plan.get("target_condition") or "(未明确目标)"
            phase = plan.get("phase", "")
            phase_label = PHASE_LABELS.get(phase, phase)
            status = plan.get("status") or "active"
            status_badge = "⛔ 已暂停" if status == "stopped" else "✅ 活跃"
            with st.container(border=True):
                st.write(f"**{target}**  ·  {phase_label}  ·  #{plan['id']}  ·  {status_badge}")
                st.caption(plan.get("created_at", ""))
                if status == "stopped" and plan.get("status_reason"):
                    st.error(f"暂停原因:{plan['status_reason']}")
                st.markdown(plan.get("plan_text", ""))
                if plan.get("safety_notes"):
                    st.warning(plan["safety_notes"])

                plan_json = _parse_plan_json(plan.get("plan_json"))
                if plan_json.get("weekly_schedule"):
                    render_feedback_advisor(plan, key_prefix=f"rehab_{plan['id']}")
                    with st.container(border=True):
                        st.markdown("**🗒️ 记录/查看本计划的执行反馈**")
                        render_plan_days(
                            plan_json,
                            plan["id"],
                            key_prefix=f"rehab_{plan['id']}",
                            plan_status=status,
                        )
                        st.divider()
                        st.markdown("**反馈历史**")
                        render_feedback_history(plan["id"], key_prefix=f"rehab_{plan['id']}")

                if st.button("🗑️ 删除计划", key=f"delete_rehab_{plan['id']}"):
                    delete_rehab(user_id, plan["id"])
                    st.rerun()


# ============================================================
# 健身
# ============================================================
with fitness_tab:
    plans = list_fitness(user_id)
    if not plans:
        st.info("暂无健身计划。")
    else:
        for plan in plans:
            with st.container(border=True):
                st.write(f"**{plan.get('goal') or '健身计划'}**  ·  #{plan['id']}")
                st.caption(plan.get("created_at", ""))
                st.markdown(plan.get("plan_text", ""))
                if plan.get("safety_notes"):
                    st.warning(plan["safety_notes"])
                plan_json = _parse_plan_json(plan.get("plan_json"))
                if plan_json.get("safety_screen"):
                    removed = plan_json["safety_screen"].get("removed_exercises") or []
                    if removed:
                        st.caption("已自动剔除禁忌动作:" + ", ".join(removed))
                if st.button("🗑️ 删除", key=f"delete_fit_{plan['id']}"):
                    delete_fitness(user_id, plan["id"])
                    st.rerun()


# ============================================================
# 饮食
# ============================================================
with diet_tab:
    plans = list_diet(user_id)
    if not plans:
        st.info("暂无饮食计划。")
    else:
        for plan in plans:
            with st.container(border=True):
                st.write(f"**{plan.get('header_summary') or '饮食计划'}**  ·  #{plan['id']}")
                st.caption(plan.get("created_at", ""))
                st.markdown(plan.get("plan_text", ""))
                if plan.get("safety_notes"):
                    st.warning(plan["safety_notes"])
                if st.button("🗑️ 删除", key=f"delete_diet_{plan['id']}"):
                    delete_diet(user_id, plan["id"])
                    st.rerun()


# ============================================================
# 体态
# ============================================================
with posture_tab:
    plans = list_posture(user_id)
    if not plans:
        st.info("暂无体态计划。")
    else:
        for plan in plans:
            with st.container(border=True):
                target = plan.get("target_condition") or "体态调整"
                level = plan.get("training_level", "")
                st.write(f"**{target}** [{level}]  ·  #{plan['id']}")
                st.caption(plan.get("created_at", ""))
                st.markdown(plan.get("plan_text", ""))
                if plan.get("safety_notes"):
                    st.warning(plan["safety_notes"])
                if st.button("🗑️ 删除", key=f"delete_posture_{plan['id']}"):
                    delete_posture(user_id, plan["id"])
                    st.rerun()
