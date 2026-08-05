"""饮食计划页面。

设计重点
--------
- 顶部展示"档案依据快照",让用户清楚 AI 用了哪些数据;无依据时引导填档案。
- 表单只让用户补充"额外诉求",其他依据自动从档案/记录读取(数据驱动)。
- 生成结果用 markdown 渲染 + JSON 可展开 + 保存按钮。
- 高风险条目(过敏、用药相互作用)用红色 badge 高亮。
"""

import streamlit as st

from services import auth_service
from services.diet_service import (
    build_diet_context,
    delete_plan,
    generate_plan_stream,
    list_plans,
    save_plan,
)
from services.profile_service import get_profile
from storage.db import init_db
from ui.auth_widgets import render_sidebar_user

init_db()
auth_service.require_login()
render_sidebar_user()

user_id = st.session_state["user_id"]

st.title("🥗 饮食计划")
st.caption("以你的健康档案和医疗记录为依据,生成个性化饮食方向。")
st.warning(
    "本计划仅作参考,**不替代注册营养师/医生**的专业建议。慢性病、孕期、哺乳期、"
    "儿童或老年场景请遵医嘱。"
)


# ============================================================
# 顶部:档案依据快照
# ============================================================

profile = get_profile(user_id)


def _badge(value: str) -> str:
    return value if value not in (None, "", 0) else "(尚未填写)"


with st.container(border=True):
    st.markdown("### 📂 当前可用的依据")
    col_l, col_r = st.columns(2)
    with col_l:
        st.write(f"**慢性病**:{_badge(profile.get('chronic_conditions'))}")
        st.write(f"**过敏史**:{_badge(profile.get('allergies'))}")
        st.write(f"**当前用药**:{_badge(profile.get('current_medications'))}")
        st.write(f"**家族病史**:{_badge(profile.get('family_history'))}")
    with col_r:
        st.write(f"**饮食偏好**:{_badge(profile.get('diet_preferences'))}")
        st.write(f"**健身目标**:{_badge(profile.get('fitness_goal'))}")
        st.write(f"**禁忌/医生限制**:{_badge(profile.get('contraindications'))}")
        st.write(f"**生活方式备注**:{_badge(profile.get('lifestyle_notes'))}")

    has_meaningful_profile = any(
        profile.get(f) for f in (
            "chronic_conditions", "allergies", "current_medications",
            "diet_preferences", "fitness_goal", "contraindications",
        )
    )
    if not has_meaningful_profile:
        st.info(
            "档案中尚无足够依据,AI 只能给出通用建议。"
            "建议先去**我的档案**填写慢性病、过敏、用药、饮食偏好等关键字段。"
        )


# ============================================================
# 权威知识库索引管理
# ============================================================
with st.expander("📚 权威知识库(nutrition + rehab)"):
    st.caption(
        "当前包含食物成分表示例 CSV、膳食指南摘要、WHO 健康饮食摘要、"
        "康复安全原则和若干康复协议摘要。点击重建后,饮食/康复/AI 助手都会使用这些知识。"
    )
    if st.button("🔁 重建全部权威知识库索引"):
        from config.settings import is_embedding_available

        if not is_embedding_available():
            st.error("Embedding 未启用。请设置 EMBEDDING_PROVIDER=local 或配置 ARK_EMBEDDING_MODEL。")
        else:
            with st.spinner("正在索引权威知识库..."):
                from agents.retrieval.knowledge_indexer import reindex_all_knowledge

                # 公共知识库,不需要 user_id(Q16.1):所有用户共享同一份索引
                stats = reindex_all_knowledge()
            st.success(
                f"知识库索引完成:食物 {stats['food_rows_indexed']} 条,"
                f"Markdown 知识片段 {stats['markdown_chunks_indexed']} 个,"
                f"总计 {stats['chunks_total']} 个片段。"
            )


# ============================================================
# 生成 + 历史
# ============================================================

generate_tab, history_tab = st.tabs(["生成计划", "历史计划"])


with generate_tab:
    with st.form("diet_plan_form"):
        # 用 session_state 持久化输入框的值,这样调试区也能读到当前值
        user_intent = st.text_area(
            "额外诉求(可选)",
            key="diet_user_intent",
            placeholder="例如:我想低脂、最近备孕、想控糖、晚上常加班吃晚饭晚...",
            height=80,
        )
        submitted = st.form_submit_button("🥗 生成饮食计划")

    if submitted:
        from ui.progress import render_plan_progress

        result = render_plan_progress(
            generate_plan_stream(user_id, user_intent),
            running_label="AI 正在生成饮食计划...",
            completed_label="饮食计划已生成",
        )
        # 把本次使用的 user_intent 也存进结果,便于调试区回放
        result["_debug_user_intent"] = user_intent
        st.session_state.generated_diet_plan = result

    if "generated_diet_plan" in st.session_state:
        result = st.session_state.generated_diet_plan
        st.markdown("### 📋 生成结果")
        st.markdown(result["plan_text"])

        if result.get("safety_notes"):
            st.warning(f"**安全提示**\n\n{result['safety_notes']}")

        # 高风险 avoid_foods 单独高亮
        plan_json = result.get("plan_json") or {}
        high_risk = [
            f for f in (plan_json.get("avoid_foods") or [])
            if f.get("severity") == "high"
        ]
        if high_risk:
            st.error("**🔴 高风险禁忌(过敏 / 药物相互作用 / 重要医学限制)**")
            for f in high_risk:
                st.markdown(f"- **{f.get('food','')}** — {f.get('reason','')}")

        knowledge_items = plan_json.get("knowledge_items") or []
        if knowledge_items:
            with st.expander("📚 本次引用的权威知识条目"):
                for item in knowledge_items:
                    if item.get("food_name"):
                        st.markdown(
                            f"- **{item.get('food_name','')}**({item.get('category','')}): "
                            f"能量 {item.get('energy_kcal')} kcal, "
                            f"蛋白质 {item.get('protein_g')}g, "
                            f"脂肪 {item.get('fat_g')}g, "
                            f"碳水 {item.get('carb_g')}g, "
                            f"膳食纤维 {item.get('fiber_g')}g, "
                            f"钠 {item.get('sodium_mg')}mg; "
                            f"来源: {item.get('source')}"
                        )
                    else:
                        st.markdown(
                            f"- **{item.get('source','未知来源')}** "
                            f"({item.get('domain','')}/{item.get('source_authority','')}): "
                            f"{str(item.get('content',''))[:180]}..."
                        )

        if plan_json:
            with st.expander("查看完整结构化计划 (JSON)"):
                st.json(plan_json)

        if st.button("💾 保存该计划"):
            plan_id = save_plan(
                user_id,
                header_summary=result.get("header_summary", ""),
                plan_text=result["plan_text"],
                safety_notes=result.get("safety_notes", ""),
                plan_json=plan_json,
            )
            st.success(f"已保存饮食计划 #{plan_id}")


with history_tab:
    plans = list_plans(user_id)
    if not plans:
        st.info("暂无历史饮食计划。")
    else:
        for plan in plans:
            with st.container(border=True):
                header = plan.get("header_summary") or "(无总体方向)"
                st.write(f"**{header}**")
                st.caption(plan.get("created_at", ""))
                st.markdown(plan.get("plan_text", ""))
                if plan.get("safety_notes"):
                    st.warning(plan["safety_notes"])
                if st.button("🗑️ 删除", key=f"delete_diet_{plan['id']}"):
                    delete_plan(user_id, plan["id"])
                    st.rerun()


# ============================================================
# 调试:让你能看到我们装配给 LLM 的 context
# ============================================================
with st.expander("🔧 调试:查看本次会传给 AI 的上下文(不发送)"):
    # 1) 上次实际生成时使用的 user_intent(点过"生成"按钮才有)
    last_used_intent = st.session_state.get("generated_diet_plan", {}).get(
        "_debug_user_intent", ""
    )
    # 2) 表单当前框里的值(实时,即使没点生成也能看)
    current_intent = st.session_state.get("diet_user_intent", "")

    debug_intent = current_intent or last_used_intent

    if last_used_intent and last_used_intent != current_intent:
        st.caption(
            f"⚠️ 表单当前值('{current_intent or '(空)'}') "
            f"与上次实际生成用的值('{last_used_intent}') 不同。"
            f"下方上下文按表单当前值预览。"
        )

    st.caption("AI 在生成计划时会拿到下面这些信息(医疗记录已做摘要):")
    context = build_diet_context(user_id, debug_intent)
    st.json(context)

# ============================================================
# 操作日志
# ============================================================
from ui.progress import render_recent_logs
render_recent_logs("plan_diet_generate", limit=5)
