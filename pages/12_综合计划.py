"""综合计划页面。

设计重点
--------
- 用户勾选要创建的计划类型（康复/饮食/健身/体态）
- 输入一次场景描述，所有 Agent 共享
- Context Enrichment 先收集跨领域线索
- 按依赖顺序执行各 Specialist Agent
- 综合展示所有结果 + 跨领域关联提示
"""

import streamlit as st

from services import auth_service
from services.plan_orchestrator import generate_plan_stream
from storage.db import init_db
from ui.auth_widgets import render_sidebar_user

init_db()
auth_service.require_login()
render_sidebar_user()

user_id = st.session_state["user_id"]

st.title("🎯 综合计划")
st.caption("一次输入，同时生成多个计划。Agent 之间自动交换发现，生成更协调的方案。")

st.warning(
    "本页面生成的计划**不自动保存**。如需保存请到各计划页面手动保存。"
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
# 表单
# ============================================================

with st.form("orchestrator_form"):
    st.markdown("### 选择要创建的计划")
    col1, col2 = st.columns(2)
    with col1:
        selected_domains = []
        for domain in ["rehab", "diet"]:
            label = f"{DOMAIN_ICONS[domain]} {DOMAIN_LABELS[domain]}"
            if st.checkbox(label, key=f"chk_{domain}", value=True):
                selected_domains.append(domain)
    with col2:
        for domain in ["fitness", "posture"]:
            label = f"{DOMAIN_ICONS[domain]} {DOMAIN_LABELS[domain]}"
            if st.checkbox(label, key=f"chk_{domain}"):
                selected_domains.append(domain)

    st.markdown("### 场景描述（所有计划共享）")
    scenario_description = st.text_area(
        "",
        placeholder="例如: 右膝半月板修复术后第 4 周，想控制体重",
        height=80,
        key="orchestrator_scenario",
    )

    user_intent = st.text_area(
        "额外诉求（可选）",
        placeholder="例如: 以无器械动作为主，饮食清淡",
        height=80,
        key="orchestrator_intent",
    )

    submitted = st.form_submit_button(
        "🚀 生成综合计划",
        type="primary",
        disabled=not selected_domains,
    )

# ============================================================
# 执行
# ============================================================

if submitted and selected_domains:
    st.divider()
    st.markdown("## ⏳ 执行进度")

    progress_bar = st.progress(0)
    status_container = st.empty()

    results: dict = {}
    cross_links: list = []
    extra_context: dict = {}

    with st.status("正在生成综合计划...", expanded=True) as status:
        for event in generate_plan_stream(
            user_id,
            scenario_description=scenario_description,
            user_intent=user_intent,
            selected_domains=selected_domains,
        ):
            etype = event[0]
            if etype == "step_start":
                _, key, pct, message = event
                progress_bar.progress(int(pct))
                status.write(f"⏳ {message}")
            elif etype == "step_done":
                _, key, pct, message, duration = event
                progress_bar.progress(int(pct))
                status.write(f"✅ {message} · 耗时 {duration:.1f}s")
            elif etype == "step_error":
                _, key, pct, message, reason = event
                progress_bar.progress(int(pct))
                status.write(f"❌ {message}:{reason}")
            elif etype == "domain_start":
                _, domain, pct, message = event
                progress_bar.progress(int(pct))
                status.write(f"⏳ {DOMAIN_ICONS.get(domain,'')} {message}")
            elif etype == "domain_done":
                _, domain, pct, message, result = event
                progress_bar.progress(int(pct))
                icon = "✅" if result.get("ok", False) else "❌"
                status.write(f"{icon} {DOMAIN_ICONS.get(domain,'')} {message}")
            elif etype == "done":
                final = event[1]
                results = final.get("results", {})
                cross_links = final.get("cross_links", [])
                extra_context = final.get("extra_context", {})

        progress_bar.progress(100)
        status.update(label="综合计划生成完成", state="complete", expanded=False)

    # ============================================================
    # 展示结果
    # ============================================================

    st.divider()
    st.markdown("## 📋 综合结果")

    # 跨领域关联提示
    if cross_links:
        st.success("**🔗 跨领域关联**")
        for link in cross_links:
            st.markdown(f"- **{link['domains']}**: {link['message']}")

    # 各领域结果
    for domain in selected_domains:
        result = results.get(domain, {})
        label = DOMAIN_LABELS.get(domain, domain)
        icon = DOMAIN_ICONS.get(domain, "📄")

        with st.container(border=True):
            st.markdown(f"### {icon} {label}")

            if not result.get("ok", False):
                st.error(result.get("reason", "生成失败"))
                continue

            plan_text = result.get("plan_text", "")
            if plan_text:
                st.markdown(plan_text)
            else:
                st.info("该计划暂无可展示内容。")

            safety_notes = result.get("safety_notes", "")
            if safety_notes:
                st.warning(safety_notes)

            plan_json = result.get("plan_json", {})
            if plan_json:
                with st.expander(f"查看 {label} 结构化数据 (JSON)"):
                    st.json(plan_json)

    # 跨领域线索展示
    if extra_context:
        with st.expander("🧠 跨领域上下文（Agent 间交换的信息）"):
            summary = extra_context.get("summary", "")
            if summary:
                st.caption(f"整体摘要: {summary}")
            st.json(extra_context)

elif submitted and not selected_domains:
    st.warning("请至少选择一个计划类型。")