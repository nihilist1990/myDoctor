"""康复计划页面。

设计重点
--------
- 顶部"理解你的伤情"卡片:展示从档案/记录里读到的康复线索;
  如果完全没有,引导用户去填档案或填临时场景描述。
- 表单允许用户填"当前场景描述"和"额外诉求"。
- 阶段(phase)由 LLM 预填,用户可手动覆盖,覆盖后整个计划重新生成。
- 红色信号、必须避免的动作、建议专科都在 UI 上显眼位置高亮。
"""

import json
from datetime import datetime

import pandas as pd
import streamlit as st

from services import auth_service
from services.profile_service import get_profile
from services.rehab_feedback_service import (
    add_feedback,
    analyze_plan_feedback,
    delete_feedback,
    evaluate_feedback,
    list_feedback,
    summarize_plan_feedback,
)
from services.rehab_service import (
    PHASE_LABELS,
    delete_plan,
    detect_rehab_evidence,
    generate_plan,
    generate_plan_stream,
    list_plans,
    save_plan,
    set_plan_status,
)
from storage.db import init_db
from ui.auth_widgets import render_sidebar_user

init_db()
auth_service.require_login()
render_sidebar_user()

user_id = st.session_state["user_id"]

FEEDBACK_LEVEL_STYLE = {
    "info": lambda msg: st.info(msg),
    "warn": lambda msg: st.warning(msg),
    "danger": lambda msg: st.error(msg),
}

DAY_LEVEL_BADGE = {
    "info": "🟢",
    "warn": "🟡",
    "danger": "🔴",
}


def _render_feedback_advisor(plan: dict, key_prefix: str) -> None:
    """按计划展示反馈趋势 + 建议动作,并提供一键操作。

    - stop: 一键暂停计划
    - regress: 一键生成退阶版新计划(不覆盖旧的)
    - progress: 一键生成进阶评估版新计划(不覆盖旧的)
    - continue / no_data: 只显示信息
    """
    plan_id = plan["id"]
    analysis = analyze_plan_feedback(user_id, plan_id)
    severity = analysis.get("severity", "info")
    renderer = FEEDBACK_LEVEL_STYLE.get(severity, st.info)

    with st.container(border=True):
        st.markdown("### 📊 反馈趋势与建议")
        renderer(analysis.get("message", ""))

        day_levels = analysis.get("day_levels") or []
        if day_levels:
            preview = " → ".join(
                f"{DAY_LEVEL_BADGE.get(d['level'], '')} {d['day']}"
                for d in day_levels[-7:]
            )
            st.caption(f"最近日趋势: {preview}")

            # 时间线可视化:info=0 / warn=1 / danger=2,越高越差
            level_score = {"info": 0, "warn": 1, "danger": 2}
            df = pd.DataFrame(
                {
                    "day": [d["day"] for d in day_levels],
                    "level": [d["level"] for d in day_levels],
                    "score": [level_score.get(d["level"], 0) for d in day_levels],
                }
            )
            chart_df = df.set_index("day")[["score"]]
            st.line_chart(chart_df, height=180, use_container_width=True)
            st.caption(
                "y 轴含义:0=info 状态良好;1=warn 需关注;2=danger 需暂停或就医。"
            )
            with st.expander("查看每日反馈明细"):
                st.dataframe(df, use_container_width=True, hide_index=True)

        action = analysis.get("recommend_action")

        if plan.get("status") == "stopped":
            st.error(
                "该计划当前状态为 **stopped**"
                + (f":{plan.get('status_reason','')}" if plan.get("status_reason") else "")
            )

        if action == "stop":
            col_stop, col_ignore = st.columns([1, 3])
            with col_stop:
                if st.button(
                    "⛔ 立即暂停此计划",
                    key=f"{key_prefix}_stop_{plan_id}",
                    type="primary",
                    disabled=plan.get("status") == "stopped",
                ):
                    set_plan_status(
                        user_id,
                        plan_id,
                        "stopped",
                        analysis.get("message", "danger streak"),
                    )
                    st.success("已暂停该计划。请及时就医或联系物理治疗师。")
                    st.rerun()
            with col_ignore:
                st.caption(
                    "如果只是单次不适且已恢复,你也可以继续记录反馈观察,"
                    "但强烈建议先咨询医生。"
                )

        elif action == "regress":
            with st.form(f"{key_prefix}_regress_form_{plan_id}"):
                st.caption(
                    "点击后会基于本计划的场景 + '需要退阶' 提示生成一份**新计划**,"
                    "不覆盖当前计划;你可以自行删除旧计划。"
                )
                scenario = st.text_input(
                    "退阶时的场景描述(默认沿用原目标)",
                    value=plan.get("target_condition", ""),
                    key=f"{key_prefix}_regress_scenario_{plan_id}",
                )
                submitted = st.form_submit_button("🟡 生成退阶版新计划")
                if submitted:
                    with st.spinner("正在生成退阶版计划..."):
                        result = generate_plan(
                            user_id,
                            scenario_description=scenario,
                            user_intent=(
                                "本次为退阶方案。用户上次训练出现疼痛偏高或难度偏高。"
                                "请降低次数/组数或换更保守的动作,并保留监测和红色信号。"
                            ),
                            forced_phase=plan.get("phase"),
                        )
                    if result.get("ok"):
                        new_id = save_plan(
                            user_id,
                            target_condition=result.get("target_condition", ""),
                            phase=result.get("phase", ""),
                            plan_text=result["plan_text"],
                            safety_notes=result.get("safety_notes", ""),
                            plan_json=result.get("plan_json") or {},
                        )
                        st.success(
                            f"已生成退阶版新计划 #{new_id}。请刷新查看。"
                        )
                        st.rerun()
                    else:
                        st.error(result.get("reason", "生成失败"))

        elif action == "progress":
            with st.form(f"{key_prefix}_progress_form_{plan_id}"):
                st.caption(
                    "近期表现稳定,可以尝试生成一份**进阶评估版**新计划,"
                    "同样不覆盖当前计划。"
                )
                scenario = st.text_input(
                    "进阶时的场景描述(可补充当前功能水平)",
                    value=plan.get("target_condition", ""),
                    key=f"{key_prefix}_progress_scenario_{plan_id}",
                )
                submitted = st.form_submit_button("🟢 生成进阶评估版")
                if submitted:
                    with st.spinner("正在生成进阶版计划..."):
                        result = generate_plan(
                            user_id,
                            scenario_description=scenario,
                            user_intent=(
                                "本次为进阶评估。用户最近 3 天执行良好且疼痛可控。"
                                "在保证安全的前提下,可尝试引入更进一步的动作或增加剂量,"
                                "但仍需满足 protocol 的进阶标准和红色信号提示。"
                            ),
                            forced_phase=None,
                        )
                    if result.get("ok"):
                        new_id = save_plan(
                            user_id,
                            target_condition=result.get("target_condition", ""),
                            phase=result.get("phase", ""),
                            plan_text=result["plan_text"],
                            safety_notes=result.get("safety_notes", ""),
                            plan_json=result.get("plan_json") or {},
                        )
                        st.success(
                            f"已生成进阶评估版新计划 #{new_id}。请刷新查看。"
                        )
                        st.rerun()
                    else:
                        st.error(result.get("reason", "生成失败"))


def _render_plan_days(plan_json: dict, rehab_plan_id: int | None, key_prefix: str, plan_status: str = "active") -> None:
    """展示每日计划,允许对每个动作录入反馈。

    rehab_plan_id=None 表示未保存计划,不允许录入反馈(反馈需要 plan_id 关联)。
    """
    weekly = plan_json.get("weekly_schedule") or []
    if not weekly:
        st.caption("此计划未包含 weekly_schedule,反馈将暂不可用。")
        return

    for day in weekly:
        day_label = day.get("day") or "未标注"
        focus = day.get("focus") or ""
        with st.container(border=True):
            st.markdown(f"### {day_label} · {focus}")
            planned = day.get("planned_exercises") or []
            if day.get("monitoring"):
                st.caption(f"监测:{day['monitoring']}")
            stops = day.get("stop_conditions") or []
            if stops:
                st.caption("停止条件:" + "；".join(stops))

            for ex_idx, ex in enumerate(planned):
                exercise_id = ex.get("exercise_id") or ""
                title = ex.get("name", "")
                if exercise_id:
                    title = f"{title} (`{exercise_id}`)"
                st.markdown(
                    f"- **{title}**: {ex.get('sets_or_duration','')}；"
                    f"{ex.get('description','')}"
                )
                if ex.get("pain_threshold"):
                    st.caption(f"疼痛标尺:{ex['pain_threshold']}")

                if rehab_plan_id is None:
                    continue

                if plan_status == "stopped":
                    st.caption("该计划已暂停,不再接收新反馈。")
                    continue

                # 反馈表单
                with st.expander(f"记录 {title} 的执行反馈"):
                    fb_key = f"{key_prefix}_fb_{rehab_plan_id}_{day_label}_{ex_idx}"
                    completed = st.checkbox("完成本动作", key=f"{fb_key}_c")
                    pain_score = st.slider(
                        "疼痛评分 (0=无痛,10=剧痛)",
                        0, 10, 0,
                        key=f"{fb_key}_p",
                    )
                    swelling = st.checkbox("训练后肿胀加重", key=f"{fb_key}_s")
                    difficulty = st.selectbox(
                        "难度",
                        ["", "easy", "ok", "hard"],
                        key=f"{fb_key}_d",
                    )
                    notes = st.text_input("备注(可选)", key=f"{fb_key}_n")

                    if st.button("💾 保存反馈", key=f"{fb_key}_save"):
                        feedback_id = add_feedback(
                            user_id,
                            rehab_plan_id=rehab_plan_id,
                            day=day_label,
                            exercise_id=exercise_id,
                            exercise_name=ex.get("name", ""),
                            completed=completed,
                            pain_score=pain_score,
                            swelling=swelling,
                            difficulty=difficulty,
                            notes=notes,
                        )
                        evaluation = evaluate_feedback({
                            "completed": completed,
                            "pain_score": pain_score,
                            "swelling": swelling,
                            "difficulty": difficulty,
                        })
                        renderer = FEEDBACK_LEVEL_STYLE.get(
                            evaluation["level"], st.info
                        )
                        renderer(
                            f"已保存反馈 #{feedback_id}\n\n"
                            f"{evaluation['message']}"
                        )


def _render_feedback_history(rehab_plan_id: int, key_prefix: str) -> None:
    items = list_feedback(user_id, rehab_plan_id)
    if not items:
        st.caption("暂无反馈记录。")
        return
    summary = summarize_plan_feedback(user_id, rehab_plan_id)
    counts = summary["counts"]
    st.markdown(
        f"**反馈汇总**:共 {summary['total']} 条 · "
        f"🟢 info {counts.get('info', 0)} · "
        f"🟡 warn {counts.get('warn', 0)} · "
        f"🔴 danger {counts.get('danger', 0)}"
    )

    # 趋势可视化
    if len(items) >= 3:
        chart_data = []
        for item in items:
            pain = item.get("pain_score")
            if pain is not None:
                chart_data.append({
                    "day": item.get("day", "?"),
                    "序列": "疼痛评分",
                    "数值": pain,
                })
            if item.get("swelling"):
                chart_data.append({
                    "day": item.get("day", "?"),
                    "序列": "肿胀",
                    "数值": 1,
                })
        if len(chart_data) >= 3:
            df = pd.DataFrame(chart_data)
            st.subheader("📈 疼痛趋势")
            st.line_chart(
                df.pivot(index="day", columns="序列", values="数值"),
                use_container_width=True,
                height=200,
            )

    # 反馈顾问面板
    analysis = analyze_plan_feedback(user_id, rehab_plan_id)
    if analysis.get("recommend_action") and analysis["recommend_action"] not in ("no_data", "continue"):
        action = analysis["recommend_action"]
        severity = analysis.get("severity", "info")
        renderer = FEEDBACK_LEVEL_STYLE.get(severity, st.info)
        with st.container(border=True):
            renderer(f"**反馈顾问建议**:{analysis.get('message','')}")
            if action == "stop":
                st.markdown("建议**暂停**当前计划。如已就医,可点击下方生成新计划。")
                if st.button("🩹 生成新计划", key=f"{key_prefix}_new_plan_{rehab_plan_id}"):
                    st.session_state.regen_plan_id = rehab_plan_id
                    st.rerun()
            elif action == "regress":
                st.markdown("建议生成**退阶版**计划:降低组数/次数或换更保守动作。")
                if st.button("⬇️ 生成退阶版", key=f"{key_prefix}_regress_{rehab_plan_id}"):
                    st.session_state.regress_plan_id = rehab_plan_id
                    st.rerun()
            elif action == "progress":
                st.markdown("目前执行状态良好,如满足进阶标准可考虑评估。")
                if st.button("⬆️ 评估进阶", key=f"{key_prefix}_progress_{rehab_plan_id}"):
                    st.session_state.progress_plan_id = rehab_plan_id
                    st.rerun()

    for item in items:
        evaluation = evaluate_feedback(item)
        with st.container(border=True):
            st.markdown(
                f"**{item.get('day')} · {item.get('exercise_name')}** "
                f"(`{item.get('exercise_id') or '-'}`)"
            )
            st.caption(item.get("created_at", ""))
            st.write(
                f"完成:{'是' if item.get('completed') else '否'} · "
                f"疼痛:{item.get('pain_score')} · "
                f"肿胀:{'是' if item.get('swelling') else '否'} · "
                f"难度:{item.get('difficulty') or '-'}"
            )
            if item.get("notes"):
                st.caption(f"备注:{item['notes']}")
            renderer = FEEDBACK_LEVEL_STYLE.get(evaluation["level"], st.info)
            renderer(evaluation["message"])
            if st.button("删除该反馈", key=f"{key_prefix}_del_fb_{item['id']}"):
                delete_feedback(user_id, item["id"])
                st.rerun()


st.title("🩹 康复计划")
st.caption("以你的伤病/术后/疼痛医疗记录为依据,生成阶段化康复方向。")
st.warning(
    "本计划仅作参考,**不替代物理治疗师/康复科医生的现场指导**。"
    "动作执行前最好有专业人士监督;若出现红色信号请立即停止并就医。"
)


# ============================================================
# 顶部:理解你的伤情(依据快照)
# ============================================================

scenario_description = st.text_area(
    "🧐 当前场景描述(可选,临时输入,不会保存到档案)",
    placeholder=(
        "例如:右膝半月板部分切除术后第 4 周、慢性下腰痛已 2 个月、"
        "上周扭伤右脚踝。\n\n"
        "档案里没有相关记录时,这里就是 AI 唯一能依据的信息,请尽量精确。"
    ),
    height=100,
)


evidence = detect_rehab_evidence(user_id, scenario_description)


with st.container(border=True):
    st.markdown("### 🧐 我从你的档案/记录中读到的康复线索")

    if evidence.get("from_profile"):
        st.markdown("**来自健康档案:**")
        for line in evidence["from_profile"]:
            st.markdown(f"- {line}")

    if evidence.get("from_records"):
        st.markdown("**来自医疗记录:**")
        for r in evidence["from_records"]:
            risk_badge = {
                "high": "🔴",
                "medium": "🟡",
                "low": "🟢",
            }.get(r.get("risk_level"), "")
            st.markdown(
                f"- {risk_badge} #{r['id']} {r.get('record_type','')} "
                f"{r.get('record_date','')} · {r.get('title','')}"
            )
            if r.get("ai_summary"):
                st.caption(r["ai_summary"])

    if evidence.get("from_scenario"):
        st.info(
            f"**当前临时场景描述**(本次生成会使用,但不保存到档案):\n\n"
            f"{evidence['from_scenario']}"
        )

    if not evidence.get("has_evidence"):
        st.warning(
            "档案/记录中未检测到伤病/术后/疼痛相关信息,"
            "**当前无法生成康复计划**。\n\n"
            "你可以:\n"
            "1. 前往**我的档案**填写「运动伤病/限制」「手术史」「禁忌」等字段;\n"
            "2. 或在上方「当前场景描述」中填写具体伤情描述后再生成。"
        )


# ============================================================
# 反馈顾问按钮处理
# ============================================================
if "regress_plan_id" in st.session_state:
    plan_id = st.session_state.pop("regress_plan_id")
    plan_text = "上次训练有不适迹象,请退阶:降低强度、减少组数或换更保守动作。"
    if st.session_state.get("scenario_from_advisor"):
        scenario_description = st.session_state["scenario_from_advisor"]
    if scenario_description.strip():
        scenario_description = scenario_description.strip() + f"\n\n{plan_text}"
    else:
        scenario_description = plan_text
    st.info("已根据反馈顾问建议,在场景描述中追加退阶指令。请调整后生成。")

if "progress_plan_id" in st.session_state:
    st.session_state.pop("progress_plan_id")
    st.info("进阶评估建议由专业物理治疗师进行。当前计划执行顺利,可维持并逐步增加训练量。")

# ============================================================
# 生成 + 历史
# ============================================================

generate_tab, history_tab = st.tabs(["生成计划", "历史计划"])


with generate_tab:
    with st.form("rehab_plan_form"):
        user_intent = st.text_area(
            "额外诉求(可选)",
            placeholder="例如:我希望尽快回归慢跑、我希望以无器械动作为主、我每天能花 30 分钟练。",
            height=80,
        )

        # 阶段:用户可在已有的 phase 基础上覆盖。第一次生成前,选 (auto) 让 LLM 决定。
        phase_options = ["(auto) 让 AI 判定", "acute", "subacute", "recovery", "strengthening"]
        chosen_phase = st.selectbox(
            "康复阶段(默认 AI 判定,可手动覆盖)",
            phase_options,
            index=0,
            help=(
                "auto: AI 根据医疗记录/场景描述判定;"
                "其他选项会强制 AI 按所选阶段生成动作。\n\n"
                "acute=急性期(伤后 0-72h,以 RICE 为主);"
                "subacute=亚急性期(1-2 周);"
                "recovery=恢复期;"
                "strengthening=强化期。"
            ),
        )
        forced_phase = None if chosen_phase.startswith("(auto)") else chosen_phase

        submitted = st.form_submit_button(
            "🩹 生成康复计划",
            disabled=not evidence.get("has_evidence"),
        )

    if submitted:
        # 用 st.status 显示步骤,st.progress 显示总体进度。
        # 直接迭代 generate_plan_stream 的事件,不造假进度。
        progress_bar = st.progress(0, text="准备生成...")
        status_container = st.status(
            "AI 正在生成康复计划...", state="running", expanded=True
        )
        step_lines: list[str] = []
        result: dict = {}
        with status_container:
            for event in generate_plan_stream(
                user_id,
                scenario_description=scenario_description,
                user_intent=user_intent,
                forced_phase=forced_phase,
            ):
                kind = event[0]
                if kind == "step_start":
                    _, key, pct, msg = event
                    step_lines.append(f"⏳ {msg} ...")
                    status_container.write(f"⏳ {msg}")
                    progress_bar.progress(max(0, pct - 5), text=msg)
                elif kind == "step_done":
                    _, key, pct, msg, duration = event
                    # 替换最后一行(step_start 那条)为完成态
                    if step_lines and step_lines[-1].startswith("⏳"):
                        step_lines.pop()
                    step_lines.append(f"✅ {msg} · {duration:.1f}s")
                    status_container.write(f"✅ {msg} · {duration:.1f}s")
                    progress_bar.progress(pct, text=msg)
                elif kind == "step_error":
                    _, key, pct, msg, reason = event
                    step_lines.append(f"❌ {msg} · {reason}")
                    status_container.write(f"❌ {msg}\n\n**原因:** {reason}")
                    status_container.update(state="error")
                elif kind == "done":
                    _, result = event
                    if result.get("ok"):
                        progress_bar.progress(100, text="完成")
                        status_container.update(
                            label="✅ 康复计划生成完成", state="complete"
                        )
                    else:
                        progress_bar.progress(0, text="生成失败")
                        status_container.update(
                            label="⚠️ 生成未完成", state="error"
                        )
        st.session_state.generated_rehab_plan = result

    if "generated_rehab_plan" in st.session_state:
        result = st.session_state.generated_rehab_plan
        if not result.get("ok"):
            st.error(result.get("reason", "生成失败"))
            if result.get("red_flag_symptoms"):
                st.error(
                    "**检测到红色信号,暂不生成康复动作计划:**\n\n"
                    + "\n".join(f"- {x}" for x in result["red_flag_symptoms"])
                )
            if result.get("case_extraction"):
                with st.expander("查看本次康复场景抽取结果"):
                    st.json(result["case_extraction"])
        else:
            st.markdown("### 📋 生成结果")

            target = result.get("target_condition", "")
            phase = result.get("phase", "")
            phase_label = PHASE_LABELS.get(phase, phase)
            st.markdown(f"**针对场景**:{target}  |  **康复阶段**:{phase_label}")

            st.markdown(result["plan_text"])

            plan_json = result.get("plan_json") or {}

            # 红色信号单独高亮
            red_flags = plan_json.get("red_flags") or []
            if red_flags:
                st.error("**🔴 红色信号(出现任意一条都必须立即停止并就医)**")
                for f in red_flags:
                    st.markdown(f"- {f}")

            avoid = plan_json.get("avoid_actions") or []
            if avoid:
                st.warning("**⚠️ 本阶段必须避免的动作**\n\n" + "\n".join(f"- {a}" for a in avoid))

            specialists = plan_json.get("recommended_specialist") or []
            if specialists:
                st.info(
                    "**👨‍⚕️ 建议同时寻求的专业人士**\n\n"
                    + "\n".join(f"- {s}" for s in specialists)
                )

            knowledge_items = plan_json.get("rehab_knowledge_items") or []
            if knowledge_items:
                with st.expander("📚 本次引用的权威康复知识"):
                    for item in knowledge_items:
                        st.markdown(
                            f"- **{item.get('source','未知来源')}** "
                            f"({item.get('domain','')}/{item.get('source_authority','')}): "
                            f"{str(item.get('content',''))[:220]}..."
                        )

            case_extraction = plan_json.get("case_extraction") or {}
            if case_extraction:
                with st.expander("🧾 LLM 场景抽取结果"):
                    st.json(case_extraction)

            rule_engine = plan_json.get("rule_engine") or {}
            if rule_engine.get("candidate_exercises"):
                with st.expander("🧠 规则引擎筛选出的候选动作"):
                    st.caption(
                        f"condition={rule_engine.get('condition')} · "
                        f"phase={rule_engine.get('phase')} · "
                        f"protocol={rule_engine.get('protocol_id')}"
                    )
                    phase_info = rule_engine.get("phase_info") or {}
                    if phase_info:
                        st.info(
                            f"**阶段推断**:{phase_info.get('reason','')} "
                            f"(来源:{phase_info.get('source','')})"
                        )
                    for ex in rule_engine.get("candidate_exercises", []):
                        st.markdown(
                            f"- `{ex.get('exercise_id')}` **{ex.get('name_zh')}** · "
                            f"tags={ex.get('exercise_tags')} · risk={ex.get('risk_tags')}"
                        )

            if result.get("safety_notes"):
                st.caption(f"**安全提示**:{result['safety_notes']}")

            with st.expander("查看完整结构化计划 (JSON)"):
                st.json(plan_json)

            if st.button("💾 保存该计划"):
                plan_id = save_plan(
                    user_id,
                    target_condition=target,
                    phase=phase,
                    plan_text=result["plan_text"],
                    safety_notes=result.get("safety_notes", ""),
                    plan_json=plan_json,
                )
                st.session_state.last_saved_rehab_plan_id = plan_id
                st.success(f"已保存康复计划 #{plan_id}。可在下面记录执行反馈,或前往「历史计划」查看。")

            saved_plan_id = st.session_state.get("last_saved_rehab_plan_id")
            if saved_plan_id:
                st.divider()
                st.markdown(f"#### 🗒️ 记录执行反馈(计划 #{saved_plan_id})")
                _render_plan_days(
                    plan_json,
                    saved_plan_id,
                    key_prefix=f"gen_{saved_plan_id}",
                    plan_status="active",
                )


with history_tab:
    plans = list_plans(user_id)
    if not plans:
        st.info("暂无历史康复计划。")
    else:
        for plan in plans:
            with st.container(border=True):
                target = plan.get("target_condition") or "(未明确目标)"
                phase = plan.get("phase", "")
                phase_label = PHASE_LABELS.get(phase, phase)
                status = plan.get("status") or "active"
                status_badge = "⛔ 已暂停" if status == "stopped" else "✅ 活跃"
                st.write(f"**{target}**  ·  {phase_label}  ·  #{plan['id']}  ·  {status_badge}")
                st.caption(plan.get("created_at", ""))
                if status == "stopped" and plan.get("status_reason"):
                    st.error(f"暂停原因:{plan['status_reason']}")
                st.markdown(plan.get("plan_text", ""))
                if plan.get("safety_notes"):
                    st.warning(plan["safety_notes"])

                try:
                    hist_plan_json = json.loads(plan.get("plan_json") or "{}")
                except Exception:  # noqa: BLE001
                    hist_plan_json = {}

                if hist_plan_json.get("weekly_schedule"):
                    _render_feedback_advisor(plan, key_prefix=f"hist_{plan['id']}")

                    with st.container(border=True):
                        st.markdown("**🗒️ 记录/查看本计划的执行反馈**")
                        _render_plan_days(
                            hist_plan_json,
                            plan["id"],
                            key_prefix=f"hist_{plan['id']}",
                            plan_status=plan.get("status", "active"),
                        )
                        st.divider()
                        st.markdown("**反馈历史**")
                        _render_feedback_history(plan["id"], key_prefix=f"hist_{plan['id']}")

                if st.button("🗑️ 删除计划", key=f"delete_rehab_{plan['id']}"):
                    delete_plan(user_id, plan["id"])
                    st.rerun()
