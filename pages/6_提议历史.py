"""提议历史与审计页面。

设计重点
--------
- 这是医疗合规的"审计入口":展示 AI 在何时建议过修改我的哪个字段,
  以及当时是接受、忽略还是仍待处理。
- 待确认条目仍在 AI 助手页面顶部直接处理,这里也提供入口,作为统一视图。
- "还原"按钮把已处理条目搬回 pending,但不会自动撤销已写入档案的值
  (避免引入复杂的操作日志撤销机制)。
"""

import streamlit as st

from services import auth_service
from services.proposal_service import (
    accept_proposal,
    count_proposals_by_status,
    field_label,
    list_proposals_by_status,
    reject_proposal,
    restore_proposal,
)
from storage.db import init_db
from ui.auth_widgets import render_sidebar_user

init_db()
auth_service.require_login()
render_sidebar_user()

user_id = st.session_state["user_id"]

st.title("📋 AI 提议历史")
st.caption("AI 在对话中提议过的所有档案更新,以及它们当前的处理状态。")

# 顶部统计概览
counts = count_proposals_by_status(user_id)
col1, col2, col3, col4 = st.columns(4)
with col1:
    st.metric("⏳ 待确认", counts["pending"])
with col2:
    st.metric("✅ 已保存", counts["accepted"])
with col3:
    st.metric("🗑️ 已忽略", counts["rejected"])
with col4:
    st.metric("📦 全部", sum(counts.values()))

st.divider()

STATUS_BADGES = {
    "pending": "⏳ 待确认",
    "accepted": "✅ 已保存",
    "rejected": "🗑️ 已忽略",
}


def _render_proposal_card(proposal: dict, key_prefix: str) -> None:
    """渲染一个提议卡片。

    key_prefix:Streamlit widget 的前缀。
    同一个 proposal 在不同 tab(全部/已保存等)被渲染多次时,key 会冲突,
    所以用 tab 名字做前缀让它们互相隔离。
    """
    proposal_id = proposal["id"]
    field = proposal["target_field"]
    label = field_label(field)
    status = proposal.get("status", "pending")
    badge = STATUS_BADGES.get(status, status)
    created_at = proposal.get("created_at") or ""
    resolved_at = proposal.get("resolved_at") or ""
    current = proposal.get("current_value") or "(空)"
    proposed = proposal["proposed_value"]
    reason = proposal.get("reason") or "(未填)"

    with st.container(border=True):
        st.markdown(f"**#{proposal_id} · 字段:`{field}` ({label})** · {badge}")

        col_l, col_r = st.columns(2)
        with col_l:
            st.markdown("**当时档案值**")
            st.code(current, language="text")
        with col_r:
            st.markdown("**AI 提议值**")
            st.code(proposed, language="text")
        st.caption(f"AI 提议原因: {reason}")
        st.caption(f"创建于: {created_at}" + (f" · 处理于: {resolved_at}" if resolved_at else ""))

        # 按状态决定可用操作
        if status == "pending":
            mode = st.radio(
                "合并方式",
                ["追加(默认,推荐)", "覆盖现有值"],
                horizontal=True,
                key=f"{key_prefix}_merge_mode_{proposal_id}",
            )
            mode_key = "append" if mode.startswith("追加") else "overwrite"
            btn_save, btn_reject, _ = st.columns([1, 1, 4])
            with btn_save:
                if st.button(
                    "💾 保存",
                    key=f"{key_prefix}_accept_{proposal_id}",
                    type="primary",
                ):
                    result = accept_proposal(user_id, proposal_id, mode=mode_key)
                    if result.get("ok"):
                        st.success(f"已保存到档案。当前值: {result['final_value']}")
                        st.rerun()
                    else:
                        st.error(result.get("error", "保存失败"))
            with btn_reject:
                if st.button("🗑️ 忽略", key=f"{key_prefix}_reject_{proposal_id}"):
                    reject_proposal(user_id, proposal_id)
                    st.rerun()
        else:
            # accepted / rejected 都可以"还原"为 pending
            btn_restore, _ = st.columns([1, 4])
            with btn_restore:
                if st.button(
                    "↩️ 还原为待确认",
                    key=f"{key_prefix}_restore_{proposal_id}",
                ):
                    result = restore_proposal(user_id, proposal_id)
                    if result.get("ok"):
                        from_status = STATUS_BADGES.get(
                            result.get("from_status", ""),
                            result.get("from_status", ""),
                        )
                        st.success(f"已从 {from_status} 还原为待确认。可去 AI 助手页处理。")
                        if result.get("from_status") == "accepted":
                            st.warning(
                                "提示:还原只把状态改回 pending,**不会自动从档案中撤销**当时合并的值。"
                                "如需修改档案,请前往'我的健康'页面手动操作。"
                            )
                        st.rerun()
                    else:
                        st.error(result.get("error", "还原失败"))


def _render_list(status: str | None, key_prefix: str) -> None:
    proposals = list_proposals_by_status(user_id, status)
    if not proposals:
        if status is None:
            st.info("尚无任何 AI 提议。在 AI 助手页面对话时,AI 可能会主动建议保存信息。")
        elif status == "pending":
            st.info("当前没有待确认的提议。")
        elif status == "accepted":
            st.info("尚无已保存的 AI 提议。")
        else:
            st.info("尚无已忽略的 AI 提议。")
        return
    for proposal in proposals:
        _render_proposal_card(proposal, key_prefix=key_prefix)


tab_all, tab_pending, tab_accepted, tab_rejected = st.tabs(
    ["全部", "⏳ 待确认", "✅ 已保存", "🗑️ 已忽略"]
)

with tab_all:
    _render_list(None, key_prefix="all")

with tab_pending:
    _render_list("pending", key_prefix="pending")

with tab_accepted:
    _render_list("accepted", key_prefix="accepted")

with tab_rejected:
    _render_list("rejected", key_prefix="rejected")
