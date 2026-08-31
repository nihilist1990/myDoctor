"""体态照片评估 UI 组件。

渲染在"我的健康"页的一个 tab 里,驱动多轮人机回环状态机
(见 services/posture_assessment_service.py)。

交互流程
--------
1. 上传正面/侧面/背面三张照片 + 两个同意勾选(传第三方 / 衣着与准确性)。
2. 点"开始评估":Pillow 内存预处理后启动状态机(首轮 VLM 观察 + LLM 研判)。
3. 状态机暂停在 ask_user → 渲染问题,用户作答后继续。
4. 出 draft → 展示研判,用户勾选确认哪些 condition/不对称成立 → 保存。
5. 红灯 → 只展示就医提示,不推荐训练、不预填强度。

隐私约定:预处理后的图片字节只存在 ``st.session_state``,保存/取消/重新开始即释放;
从不落盘、不进 DB。

Java 开发者注意
---------------
Streamlit 每次交互都会从头到尾重跑脚本,``st.session_state`` 像一个跨请求的
map,用来持有 AssessmentSession 这类有状态对象,类似会话级 bean。
"""

from __future__ import annotations

import streamlit as st

from config.settings import is_vision_available
from services import posture_assessment_service as svc
from services.image_preprocess import preprocess_image
from services.posture_protocol_service import get_protocol

_VIEW_LABELS = {"front": "正面", "side": "侧面", "back": "背面"}
_UPLOAD_KEYS = {"front": "upload_front", "side": "upload_side", "back": "upload_back"}

_CONSENT_THIRDPARTY = (
    "我已知晓照片将上传至第三方视觉模型(火山方舟)进行体态识别,"
    "应用本身不留存原图,只保存结构化文字结论。"
)
_CONSENT_CLOTHING = (
    "我已知晓紧身/赤膊对胸背肩维度判断更准确;宽松或遮挡的部位会被保守处理,"
    "可能无法判断不对称。"
)


def _session_key(user_id: int) -> str:
    return f"posture_assess_session_{user_id}"


def _get_session(user_id: int):
    return st.session_state.get(_session_key(user_id))


def _set_session(user_id: int, session) -> None:
    st.session_state[_session_key(user_id)] = session


def _clear_session(user_id: int) -> None:
    # 释放图片字节(AssessmentSession 持有 images dict)
    st.session_state.pop(_session_key(user_id), None)


def _condition_name(condition_id: str) -> str:
    proto = get_protocol(condition_id) or {}
    return proto.get("condition_name_zh", condition_id)


def _render_upload(user_id: int) -> None:
    st.markdown("### 1. 上传三张体态照片")
    st.caption(
        "请在光线充足、背景简洁处,按下面三个角度各拍一张全身照,自然站立。"
        "照片会在内存中去除位置等隐私信息、压缩后才上传。"
    )

    cols = st.columns(3)
    uploaded: dict[str, bytes] = {}
    for col, view in zip(cols, ("front", "side", "back")):
        with col:
            st.markdown(f"**{_VIEW_LABELS[view]}**")
            f = st.file_uploader(
                f"{_VIEW_LABELS[view]}照",
                type=["jpg", "jpeg", "png", "webp"],
                key=_UPLOAD_KEYS[view],
                label_visibility="collapsed",
            )
            if f is not None:
                st.image(f, use_container_width=True)
                uploaded[view] = f.getvalue()

    st.markdown("### 2. 知情同意")
    consent3 = st.checkbox(_CONSENT_THIRDPARTY, key="consent_thirdparty")
    consent_cloth = st.checkbox(_CONSENT_CLOTHING, key="consent_clothing")

    all_three = all(view in uploaded for view in ("front", "side", "back"))
    can_start = all_three and consent3 and consent_cloth

    if not all_three:
        st.info("请上传正面、侧面、背面三张照片后开始。")

    if st.button("🔍 开始体态评估", type="primary", disabled=not can_start):
        try:
            with st.spinner("正在处理照片并进行首轮视觉识别..."):
                processed = {view: preprocess_image(uploaded[view]) for view in uploaded}
                session = svc.start_session(user_id, processed)
            _set_session(user_id, session)
            st.rerun()
        except Exception as exc:  # noqa: BLE001
            st.error(f"评估启动失败:{exc}")


def _render_question(user_id: int, session) -> None:
    q = session.pending_question
    st.markdown("### 🤖 AI 想先确认一个问题")
    if q.reason:
        st.caption(f"为什么问:{q.reason}")
    st.markdown(f"**{q.question}**")

    answer_key = f"answer_{session.round_count}"

    if q.options:
        choice = st.radio(
            "请选择",
            options=q.options + ["(其他,我想自己填写)"],
            key=f"{answer_key}_choice",
            index=None,
        )
        if choice and choice.startswith("(其他"):
            answer = st.text_input("你的回答", key=f"{answer_key}_text")
        else:
            answer = choice or ""
    else:
        answer = st.text_input("你的回答", key=answer_key)

    col1, col2 = st.columns([1, 3])
    with col1:
        if st.button("➡️ 提交并继续", type="primary", disabled=not (answer or "").strip()):
            svc.submit_user_answer(session, answer.strip())
            st.rerun()
    with col2:
        if st.button("✖️ 结束并基于现有信息研判"):
            # 用户不想再答:给一个空 answer 会被忽略,改为用一条固定答复推动
            svc.submit_user_answer(session, "(用户选择不再补充)")
            st.rerun()

    _render_progress(session)


def _render_progress(session) -> None:
    with st.expander("📝 研判过程记录", expanded=False):
        for item in session.transcript:
            t = item.get("type")
            if t in ("vlm_observe", "vlm_focus"):
                icon = "🔍 视觉复查" if t == "vlm_focus" else "🔍 首轮视觉观察"
                instr = item.get("instruction")
                st.markdown(f"- {icon}" + (f":{instr}" if instr else ""))
            elif t == "ask_user":
                st.markdown(f"- ❓ 问:{item.get('question')}  →  答:{item.get('answer')}")
            elif t == "decision":
                st.markdown(f"- ↪️ 决策:{item.get('action')}")
        st.caption(f"已用交互轮次 {session.round_count}/{svc.MAX_TOTAL_ROUNDS}")


def _render_asymmetry_card(asym: dict, index: int, confirmed: dict) -> None:
    cause_labels = {
        "normal_handedness": "🟢 惯用侧正常差异(无需特别加量)",
        "training_imbalance": "🟡 训练不均(可单侧加量弱侧)",
        "post_surgical_or_injury": "🟠 与伤病/手术相关(需谨慎、协调康复)",
        "medical_concern": "🔴 需医学关注",
        "indeterminate": "⚪ 无法判断(遮挡或信息不足)",
    }
    side_zh = {"left": "左", "right": "右", "unknown": "未知"}
    label = cause_labels.get(asym.get("likely_cause"), asym.get("likely_cause"))
    st.markdown(f"**{asym.get('body_part')} 不对称** — {label}")
    if asym.get("visual_evidence"):
        st.caption(f"视觉依据:{asym.get('visual_evidence')}")
    if asym.get("reason"):
        st.caption(f"研判说明:{asym.get('reason')}")
    bigger = side_zh.get(asym.get("larger_side"), "?")
    weaker = side_zh.get(asym.get("underdeveloped_side"), "?")
    st.caption(f"较大侧:{bigger}  ·  欠发达侧:{weaker}  ·  程度:{asym.get('magnitude')}")
    # medical_concern 的不对称不允许勾选确认作为训练依据
    if asym.get("medical_concern") or asym.get("likely_cause") == "medical_concern":
        st.warning("该不对称被标记为需要医学关注,不能作为训练依据。")
    else:
        confirmed[index] = st.checkbox(
            "确认该不对称,作为训练参考",
            key=f"confirm_asym_{index}",
            value=asym.get("likely_cause") == "training_imbalance",
        )


def _render_draft(user_id: int, session) -> None:
    draft = session.draft
    if draft is None:
        st.error("研判未产生草案,请重新开始。")
        if st.button("重新开始"):
            _clear_session(user_id)
            st.rerun()
        return

    if session.state == svc.STATE_LIMIT_REACHED:
        st.warning("已达到交互轮次上限,以下为基于现有信息的保守研判。")

    if session.red_flag:
        st.error("🚨 本次评估发现需要医学关注的迹象,以下结论不用于生成训练。请就医评估。")
        for c in session.concerns:
            st.markdown(f"- {c}")
        st.markdown(f"**说明:** {draft.summary}")
        with st.form("redflag_save"):
            notes = st.text_area("备注(可选,记录给你自己看)", height=80)
            if st.form_submit_button("保存记录(不生成训练)", type="primary"):
                svc.save_assessment(
                    user_id, session,
                    confirmed_conditions=[],
                    confirmed_asymmetry=[],
                    notes=notes,
                )
                _clear_session(user_id)
                st.success("已保存记录。请尽快就医评估。")
                st.rerun()
        return

    st.markdown("### ✅ 请确认 AI 的研判")
    st.caption(
        "AI 只摆线索,最终由你勾选确认哪些成立。未确认的项目不会用于计划生成。"
    )
    st.markdown(f"**总结:** {draft.summary}")

    confirmed_conditions: dict[int, bool] = {}
    confirmed_asymmetry: dict[int, bool] = {}

    st.markdown("#### 嫌疑体态问题")
    if not draft.suspected_conditions:
        st.caption("未发现明显的闭集体态问题。")
    for i, cond in enumerate(draft.suspected_conditions):
        name = _condition_name(cond.condition)
        with st.container(border=True):
            confirmed_conditions[i] = st.checkbox(
                f"{name}",
                key=f"confirm_cond_{i}",
                value=cond.confidence >= 0.5,
            )
            st.caption(f"置信度:{cond.confidence:.2f} · {cond.evidence}")
            if cond.self_check_suggestion:
                st.caption(f"自查建议:{cond.self_check_suggestion}")

    st.markdown("#### 左右不对称")
    if not draft.asymmetry_findings:
        st.caption("未发现可靠的左右不对称。")
    for i, asym in enumerate(draft.asymmetry_findings):
        with st.container(border=True):
            _render_asymmetry_card(asym.model_dump(), i, confirmed_asymmetry)

    with st.form("draft_save"):
        notes = st.text_area("备注(可选)", height=80)
        submitted = st.form_submit_button("💾 保存评估", type="primary")

    if submitted:
        chosen_conds = [
            draft.suspected_conditions[i].condition
            for i in confirmed_conditions
            if confirmed_conditions[i]
        ]
        chosen_asym = []
        for i in confirmed_asymmetry:
            if confirmed_asymmetry[i]:
                a = draft.asymmetry_findings[i].model_dump()
                chosen_asym.append(
                    {
                        "body_part": a.get("body_part"),
                        "larger_side": a.get("larger_side"),
                        "underdeveloped_side": a.get("underdeveloped_side"),
                        "magnitude": a.get("magnitude"),
                        "likely_cause": a.get("likely_cause"),
                        "medical_concern": a.get("medical_concern", False),
                    }
                )
        svc.save_assessment(
            user_id, session,
            confirmed_conditions=chosen_conds,
            confirmed_asymmetry=chosen_asym,
            notes=notes,
        )
        _clear_session(user_id)
        st.success("体态评估已保存。后续生成计划时会参考已确认的结论。")
        st.rerun()

    _render_progress(session)


def _render_error(user_id: int, session) -> None:
    st.error(f"评估出错:{session.error}")
    if st.button("重新开始"):
        _clear_session(user_id)
        st.rerun()


def _render_history(user_id: int) -> None:
    assessments = svc.list_assessments(user_id, limit=10)
    if not assessments:
        st.caption("暂无历史评估。")
        return

    st.markdown("### 📜 历史评估")
    for a in assessments:
        draft = a.get("draft_json") or {}
        conds = a.get("confirmed_conditions_json") or []
        asym = a.get("confirmed_asymmetry_json") or []
        title = draft.get("summary", "(无总结)")
        flags = "🚨 " if a.get("needs_medical_attention") else ""
        with st.expander(
            f"{flags}#{a['id']} · {a.get('created_at', '')[:16]} · {title[:40]}"
        ):
            st.caption(f"评估时间:{a.get('created_at')}")
            if a.get("needs_medical_attention"):
                st.error("该评估标记了需医学关注。")
            if conds:
                st.markdown("**已确认体态问题:** " + "、".join(_condition_name(c) for c in conds))
            if asym:
                st.markdown("**已确认不对称:**")
                for x in asym:
                    st.markdown(
                        f"- {x.get('body_part')}:{x.get('likely_cause')} "
                        f"(弱侧 {x.get('underdeveloped_side')})"
                    )
            if not conds and not asym:
                st.caption("本次没有确认任何体态问题或不对称。")
            if a.get("notes"):
                st.caption(f"备注:{a.get('notes')}")
            if st.button("🗑️ 删除该评估", key=f"del_assess_{a['id']}"):
                svc.delete_assessment(user_id, a["id"])
                st.rerun()


def render_posture_assessment_tab(user_id: int) -> None:
    """渲染整个体态评估 tab(供 pages/3_我的健康.py 调用)。"""
    st.subheader("📷 体态照片评估")

    if not is_vision_available():
        st.info(
            "体态照片评估需要视觉模型。请在 .env 中配置 "
            "`ARK_VISION_MODEL`(方舟视觉理解 endpoint)后重启应用。"
        )
        st.caption("配置后即可使用三视角拍照识别;未配置不影响其他功能。")
        _render_history(user_id)
        return

    session = _get_session(user_id)

    if session is None:
        _render_upload(user_id)
        st.divider()
        _render_history(user_id)
        return

    # 有进行中的会话:顶部提供"放弃本次评估"
    if st.button("← 重新上传 / 放弃本次评估"):
        _clear_session(user_id)
        st.rerun()

    if session.state == svc.STATE_AWAITING_USER:
        _render_question(user_id, session)
    elif session.state in (
        svc.STATE_READY_DRAFT,
        svc.STATE_RED_FLAG,
        svc.STATE_LIMIT_REACHED,
    ):
        _render_draft(user_id, session)
    elif session.state == svc.STATE_ERROR:
        _render_error(user_id, session)
    else:
        st.warning(f"未知状态:{session.state},请重新开始。")
