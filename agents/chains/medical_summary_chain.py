"""医疗记录解析 chain(结构化输出版本)。

设计重点
--------
1. 使用 `ChatModel.with_structured_output(MedicalSummary)`:
   - LangChain 会把 Pydantic schema 转成 JSON Schema 发给模型
   - 模型按 schema 输出
   - LangChain 自动 parse 成 Pydantic 对象返回
2. Prompt 不再要求 Markdown 格式,而是要求按 schema 填字段。
3. 输出的 Pydantic 对象既能进数据库存结构化字段,
   也能转成字典在 UI 渲染,职责清晰。

Java 开发者注意
---------------
- `with_structured_output(MedicalSummary)` 类似 Spring 里把响应自动反序列化为 DTO,
  调用方拿到的就是类型安全的对象,不需要手动 json.loads。
- 不再用 StrOutputParser(),因为这次 chain 的"输出解析器"已经
  内嵌在 with_structured_output 里了。
"""

from __future__ import annotations

from langchain_core.prompts import ChatPromptTemplate

from agents.llm import get_chat_model, invoke_structured
from agents.prompts import MEDICAL_SUMMARY_USER_TEMPLATE
from agents.schemas import MedicalSummary

# 注意:本轮 system prompt 不再要求 Markdown 输出,
# 而是要求按字段填,所以这里覆盖一下。
_SYSTEM = """
你是一名严谨的医疗记录整理助手。用户会贴给你一段原始医疗信息,
可能是体检报告、就诊记录、用药记录或症状描述。

请按 schema 填写每个字段:
- summary: 1-3 句话整体摘要
- key_findings: 关键发现,每条简短
- abnormal_indicators: 仅在原文出现明确异常指标时填,否则留空数组
- risk_level: 综合判断 low / medium / high
- urgent_warning: 是否存在需要紧急就医的红色信号
- should_consult_doctor: 多数情况下应为 true
- disclaimer: 保留默认即可

重要边界:
- 不做最终诊断,不开处方,不建议停药/换药。
- 对紧急高风险症状,把 urgent_warning 置为 true,并在 key_findings 明确说明。
- 输出必须严格符合 schema,不要附加 schema 之外的字段或文字。
""".strip()


def build_medical_summary_chain():
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", _SYSTEM),
            ("user", MEDICAL_SUMMARY_USER_TEMPLATE),
        ]
    )
    llm = get_chat_model().with_structured_output(MedicalSummary)
    return prompt | llm


def run_medical_summary(
    record_type: str, title: str, original_text: str
) -> MedicalSummary:
    """返回结构化的 MedicalSummary 对象。

    结构化输出为空时抛 StructuredOutputEmptyError。
    """
    chain = build_medical_summary_chain()
    return invoke_structured(
        chain,
        {
            "record_type": record_type,
            "title": title,
            "original_text": original_text,
        },
        output_name="医疗摘要",
    )
