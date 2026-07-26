"""康复场景结构化抽取 chain。

把用户自然语言 + 档案线索转成规则引擎能消费的 RehabCaseExtraction。

设计重点
--------
- LLM 只负责信息抽取,不负责安全决策。
- rule engine 后续会用 extraction.condition/weeks/red_flags 做确定性判断。
"""

from __future__ import annotations

from langchain_core.prompts import ChatPromptTemplate

from agents.llm import get_chat_model, invoke_structured
from agents.schemas import RehabCaseExtraction

_SYSTEM = """
你是康复场景的信息抽取器。你的任务是把用户描述和档案线索解析成结构化字段,
供规则引擎使用。你不生成康复计划,不提供动作建议。

支持的 condition:
- meniscus_repair: 半月板修复/半月板术后/膝关节镜半月板相关
- low_back_pain: 下腰痛/腰椎/坐骨神经相关
- unknown: 无法确认

时间估算规则:
- "一个多月"≈5周
- "两个月"≈8周
- "四五周"可取4或5周(保守取4)
- "术后第4周"=4周
- "10天"≈2周
无法估算则 weeks_since_event=null。

红色信号:
麻木/刺痛/感觉异常、进行性无力、大小便异常、会阴区麻木、发热、伤口异常、
突发明显肿胀、静息痛>5/10、关节卡住或明显不稳等。

输出严格符合 schema,不要附加任何文字。
""".strip()

_USER = """
请抽取以下康复相关信息:

# 用户当下描述
{scenario_description}

# 额外诉求
{user_intent}

# 档案线索
- injuries: {injuries}
- surgery_history: {surgery_history}
- contraindications: {contraindications}
- lifestyle_notes: {lifestyle_notes}
""".strip()


def build_rehab_case_extraction_chain():
    prompt = ChatPromptTemplate.from_messages([
        ("system", _SYSTEM),
        ("user", _USER),
    ])
    return prompt | get_chat_model().with_structured_output(RehabCaseExtraction)


def run_rehab_case_extraction(context: dict) -> RehabCaseExtraction:
    """结构化输出为空时抛 StructuredOutputEmptyError。"""
    chain = build_rehab_case_extraction_chain()
    return invoke_structured(chain, context, output_name="康复场景抽取")
