"""账户设置:修改密码。

约定
----
- 页面顶部 ``require_login()``(E10)。
- 改密成功后 ``session_state.clear()`` 并跳回登录页(Q18.3),
  强制用新密码重新登录一次,防止旧凭证滞留。
"""

from __future__ import annotations

import streamlit as st

from services import auth_service
from storage.db import init_db
from ui.auth_widgets import render_sidebar_user

st.set_page_config(page_title="账户设置", page_icon="⚙️")

init_db()
auth_service.require_login()
render_sidebar_user()

user = auth_service.current_user()
assert user is not None  # require_login 已保证

st.title("⚙️ 账户设置")
st.caption(f"当前账户:**{user['username']}**")

st.subheader("修改密码")
with st.form("change_password_form", clear_on_submit=True):
    old_pw = st.text_input("当前密码", type="password", key="cpw_old")
    new_pw = st.text_input(
        "新密码",
        type="password",
        key="cpw_new",
        help="至少 8 位,同时含字母和数字,且不与原密码相同",
    )
    new_pw_confirm = st.text_input("确认新密码", type="password", key="cpw_new_confirm")
    submitted = st.form_submit_button("修改密码", type="primary")

if submitted:
    if new_pw != new_pw_confirm:
        st.error("两次输入的新密码不一致")
    else:
        try:
            auth_service.change_password(user["id"], old_pw, new_pw)
        except ValueError as exc:
            st.error(str(exc))
        else:
            # 强制重新登录:清 session 并跳登录页(Q18.3)
            st.session_state.clear()
            st.success("密码已修改,请用新密码重新登录")
            st.switch_page("pages/0_登录.py")
