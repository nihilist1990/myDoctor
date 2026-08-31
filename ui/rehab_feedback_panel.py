"""康复计划反馈面板(从原 9_康复计划.py 抽出)。

纯 UI 渲染 + 调 rehab/rehab_feedback service,不含生成表单。
被"我的计划"页引用,承载康复闭环:每日反馈录入、趋势图、暂停、退阶/进阶。

退阶/进阶仍直接同步调 generate_plan + save_plan(不经 plan_tasks):
它由用户查看反馈时主动触发、在 st.spinner 内完整耗尽 generator,
LogContext 会正常关闭,没有 stuck-running 风险。
"""

from __future__ import annotations

import pandas as pd
import streamlit as st

from services.rehab_feedback_service import (
    add_feedback,
    analyze_plan_feedback,
    delete_feedback,
    evaluate_feedback,
    list_feedback,
    summarize_plan_feedback,
)
from services.rehab_service import (
    generate_plan,
    save_plan,
    set_plan_status,
)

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


def render_feedback_advisor(plan: dict, key_prefix: str) -> None:
    """按计划展示反馈趋势 + 建议动作,并提供一键操作。"""
    user_id = st.session_state["user_id"]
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
            st.caption("y 轴含义:0=info 状态良好;1=warn 需关注;2=danger 需暂停或就医。")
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
                        st.success(f"已生成退阶版新计划 #{new_id}。请刷新查看。")
                        st.rerun()
                    else:
                        st.error(result.get("reason", "生成失败"))

        elif action == "progress":
            with st.form(f"{key_prefix}_progress_form_{plan_id}"):
                st.caption(
                    "近期表现稳定,可以尝试生成一份**进阶评估版**新计划,同样不覆盖当前计划。"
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
                        st.success(f"已生成进阶评估版新计划 #{new_id}。请刷新查看。")
                        st.rerun()
                    else:
                        st.error(result.get("reason", "生成失败"))


def render_plan_days(
    plan_json: dict, rehab_plan_id: int | None, key_prefix: str, plan_status: str = "active"
) -> None:
    """展示每日计划,允许对每个动作录入反馈。"""
    user_id = st.session_state["user_id"]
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

                with st.expander(f"记录 {title} 的执行反馈"):
                    fb_key = f"{key_prefix}_fb_{rehab_plan_id}_{day_label}_{ex_idx}"
                    completed = st.checkbox("完成本动作", key=f"{fb_key}_c")
                    pain_score = st.slider("疼痛评分 (0=无痛,10=剧痛)", 0, 10, 0, key=f"{fb_key}_p")
                    swelling = st.checkbox("训练后肿胀加重", key=f"{fb_key}_s")
                    difficulty = st.selectbox(
                        "难度", ["", "easy", "ok", "hard"], key=f"{fb_key}_d"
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
                        renderer = FEEDBACK_LEVEL_STYLE.get(evaluation["level"], st.info)
                        renderer(f"已保存反馈 #{feedback_id}\n\n{evaluation['message']}")


def render_feedback_history(rehab_plan_id: int, key_prefix: str) -> None:
    user_id = st.session_state["user_id"]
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

    if len(items) >= 3:
        chart_data = []
        for item in items:
            pain = item.get("pain_score")
            if pain is not None:
                chart_data.append({"day": item.get("day", "?"), "序列": "疼痛评分", "数值": pain})
            if item.get("swelling"):
                chart_data.append({"day": item.get("day", "?"), "序列": "肿胀", "数值": 1})
        if len(chart_data) >= 3:
            df = pd.DataFrame(chart_data)
            st.subheader("📈 疼痛趋势")
            st.line_chart(
                df.pivot(index="day", columns="序列", values="数值"),
                use_container_width=True,
                height=200,
            )

    analysis = analyze_plan_feedback(user_id, rehab_plan_id)
    if analysis.get("recommend_action") and analysis["recommend_action"] not in ("no_data", "continue"):
        renderer = FEEDBACK_LEVEL_STYLE.get(analysis.get("severity", "info"), st.info)
        with st.container(border=True):
            renderer(f"**反馈顾问建议**:{analysis.get('message','')}")
            st.caption("可在上方'反馈趋势与建议'卡片中操作暂停或生成退阶/进阶计划。")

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
