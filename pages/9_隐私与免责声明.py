import streamlit as st

from agents.prompts import MEDICAL_SAFETY_DISCLAIMER

st.title("🔐 隐私与免责声明")

st.warning(MEDICAL_SAFETY_DISCLAIMER)

st.markdown(
    """
    ## 数据说明

    当前原型会把你的档案、医疗记录和健身计划保存在本地 SQLite 数据库中：

    `data/mydoctor.db`

    这是学习项目阶段的本地存储方案，不适合直接用于真实生产环境。

    ## 医疗边界

    本应用不会、也不应当：

    - 替代医生诊断；
    - 替代线下检查；
    - 提供处方；
    - 建议用户自行停药、换药或调整剂量；
    - 处理急救场景。

    ## 未来生产化需要补充

    如果未来真的上线，需要补充：

    - 用户登录与权限隔离；
    - 数据加密；
    - 操作审计；
    - 数据导出和删除；
    - 敏感个人信息授权；
    - 中国内地个人信息保护法相关合规设计。
    """
)
