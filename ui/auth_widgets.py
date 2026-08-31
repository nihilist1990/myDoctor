"""Streamlit 认证相关 UI 组件。

设计原则
--------
- **只对自己可见**:sidebar 只显示当前登录者的用户名(防漏 7,无跨用户 UI)。
- **组件内静默**:`current_user()` 返回 None 时直接 return,不抛不 warn(E11)。
"""

from __future__ import annotations

import streamlit as st

from services import auth_service


def render_sidebar_user() -> None:
    """在 sidebar 底部渲染"当前登录用户 + 退出按钮"。

    ``session_state.clear()`` 后接下来的一次 rerun 可能拿到 None,
    此时直接返回不渲染,不显示错误(E11)。
    """
    user = auth_service.current_user()
    if not user:
        return

    with st.sidebar:
        st.markdown("---")
        st.markdown(f"👤 当前登录:**{user['username']}**")
        col1, col2 = st.columns(2)
        with col1:
            if st.button("账户设置", key="_sidebar_account_settings"):
                st.switch_page("pages/10_账户设置.py")
        with col2:
            if st.button("退出登录", key="_sidebar_logout"):
                auth_service.logout()
                st.switch_page("pages/0_登录.py")
