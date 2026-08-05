"""登录 / 注册页面。

用户未登录时的入口。已登录用户被 ``switch_page`` 到首页,避免绕过账户切换。
"""

from __future__ import annotations

import streamlit as st

from services import auth_service
from storage.db import init_db

st.set_page_config(page_title="登录 · MyDoctor", page_icon="🔐", layout="centered")

init_db()

# 已登录用户不应停留在登录页
if auth_service.current_user() is not None:
    st.switch_page("pages/1_首页.py")

st.title("🔐 登录 MyDoctor")
st.caption("首次使用请注册账号;所有健康数据都归属你的账户,不与他人共享。")

login_tab, register_tab = st.tabs(["登录", "注册"])

with login_tab:
    with st.form("login_form", clear_on_submit=False):
        username = st.text_input("用户名", key="login_username")
        password = st.text_input("密码", type="password", key="login_password")
        submitted = st.form_submit_button("登录", type="primary", use_container_width=True)

    if submitted:
        try:
            user = auth_service.login(username, password)
            st.success(f"欢迎回来,{user['username']}")
            st.switch_page("pages/1_首页.py")
        except ValueError as exc:
            # 用户名不存在与密码错误已合并成同一提示,防用户名枚举
            st.error(str(exc))


with register_tab:
    with st.form("register_form", clear_on_submit=False):
        r_username = st.text_input("用户名", key="reg_username", help="2-20 位,支持中文/英文/数字/下划线")
        r_password = st.text_input(
            "密码",
            type="password",
            key="reg_password",
            help="至少 8 位,须同时含字母和数字",
        )
        r_password_confirm = st.text_input(
            "确认密码", type="password", key="reg_password_confirm"
        )
        r_submitted = st.form_submit_button("注册并登录", type="primary", use_container_width=True)

    if r_submitted:
        if r_password != r_password_confirm:
            st.error("两次输入的密码不一致")
        else:
            try:
                auth_service.register(r_username, r_password)
                # 注册成功后自动登录,给用户一个连贯的首次进入体验
                user = auth_service.login(r_username, r_password)
                st.success(f"注册成功,已登录 {user['username']}")
                st.switch_page("pages/1_首页.py")
            except ValueError as exc:
                st.error(str(exc))
