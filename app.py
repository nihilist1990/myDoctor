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

# 计划任务的启动清理(sweep_stale_tasks)放在 ui.plan_task_panel 模块级,
# 所有计划页都会 import 它,用户即使直接打开某个计划页也能触发;
# cache_resource 保证全进程只执行一次。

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

    1. **健康信息管理**：在一个页面维护健康档案和体检/就诊等医疗记录。
    2. **计划生成**：根据健康档案、手术史和医疗记录,生成安全优先的
       康复/饮食/健身/体态计划(各领域共享上下文,自动规避高风险动作)。

    请从左侧页面开始：

    - `我的健康`：填写基础信息、医疗信息、手术史和运动饮食偏好,添加医疗记录。
    - `生成计划`：勾选需要的计划类型,一次生成多个相互协调的方案。
    - `我的计划`：查看已保存计划,记录康复训练反馈。
    - `AI 助手`：对话式健康咨询入口。
    """
)

col1, col2, col3 = st.columns(3)

with col1:
    st.info("📋 先完善我的健康")

with col2:
    st.info("🎯 再生成计划")

with col3:
    st.info("📋 在我的计划中跟踪")
