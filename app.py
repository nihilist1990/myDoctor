import streamlit as st

from agents.prompts import MEDICAL_SAFETY_DISCLAIMER
from services import auth_service
from storage.db import init_db
from ui.auth_widgets import render_sidebar_user

st.set_page_config(
    page_title="MyDoctor AI",
    page_icon="🩺",
    layout="wide",
    initial_sidebar_state="expanded",
)

init_db()

# 首页保持开放访问(未登录也能看到欢迎语),已登录则渲染 sidebar 用户信息。
# 具体业务页各自在顶部 require_login()(PR#6 补齐)。
if auth_service.current_user() is not None:
    render_sidebar_user()

st.title("🩺 MyDoctor AI")
st.subheader("个人健康记录与健身计划助手")

st.warning(MEDICAL_SAFETY_DISCLAIMER)

st.markdown(
    """
    欢迎使用 MyDoctor AI Web 原型。

    当前版本聚焦两个 MVP 能力：

    1. **医疗记录管理**：保存体检报告、就诊记录、症状记录等信息。
    2. **健身计划生成**：根据健康档案、运动目标和限制生成低风险训练计划。

    请从左侧页面开始：

    - `我的档案`：先填写基础信息、医疗信息和健身信息。
    - `医疗记录`：添加或查看个人医疗记录。
    - `健身计划`：生成并保存训练计划。
    - `AI 助手`：查看未来 Agent 对话入口。
    """
)

col1, col2, col3 = st.columns(3)

with col1:
    st.info("📋 先完善健康档案")

with col2:
    st.info("🗂️ 再添加医疗记录")

with col3:
    st.info("🏃 最后生成健身计划")
