"""体态照片评估的两个 LLM/VLM 调用 chain。

- ``run_vlm_observe``: 把三张(经预处理的)JPEG 以多模态消息发给视觉模型,
  返回客观的 ``VLMObservation``。支持 ``focus_instruction`` 做复查(vlm_focus)。
- ``run_llm_decide``: 把 VLM 观察 + 病史 + 问答记录交给文本模型,
  返回下一步 ``LLMDecision``(ask_user / vlm_focus / draft)。

设计
----
多模态图片走 OpenAI 兼容的 ``image_url`` + base64 data URI 形式
(方舟视觉模型与 ChatOpenAI 均支持)。图片字节由调用方在内存里预处理后传入,
本模块不接触磁盘、不缓存图片。

Java 开发者注意
---------------
- ``HumanMessage`` 的 content 可以是一个 list(多段内容),每段是 dict,
  类似一个 JSON 数组;这里由文本段 + 多个 image_url 段拼成。
- base64 编码后用 data URI 内联,等价于把图片直接塞进请求体,不上传到任意图床。
"""

from __future__ import annotations

import base64
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from agents.llm import (
    get_chat_model,
    get_vision_model,
    invoke_structured,
)
from agents.prompts import (
    MEDICAL_SAFETY_DISCLAIMER,
    POSTURE_LLM_REASON_SYSTEM_TEMPLATE,
    POSTURE_LLM_REASON_USER_TEMPLATE,
    POSTURE_VLM_OBSERVE_SYSTEM,
)
from agents.schemas import LLMDecision, VLMObservation

VIEW_LABELS = {"front": "正面", "side": "侧面", "back": "背面"}


def _to_data_uri(jpeg_bytes: bytes) -> str:
    b64 = base64.b64encode(jpeg_bytes).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def run_vlm_observe(
    images: dict[str, bytes],
    *,
    focus_instruction: str = "",
) -> VLMObservation:
    """调用视觉模型对三张照片做客观描述。

    参数
    ----
    images: ``{"front": bytes, "side": bytes, "back": bytes}``,均为预处理后的 JPEG。
    focus_instruction: 非空时表示这是一次 vlm_focus 复查,把该指令附加到用户消息,
        要求模型针对特定部位/对比重点观察。

    返回结构化的 ``VLMObservation``。空结果抛 ``StructuredOutputEmptyError``。
    """
    llm = get_vision_model().with_structured_output(VLMObservation)

    content: list[dict[str, Any]] = []
    instruction = focus_instruction.strip()
    if instruction:
        content.append(
            {
                "type": "text",
                "text": (
                    f"这是一次重点复查。请特别关注:{instruction}\n"
                    "仍然只做客观描述,遵守衣着保守原则。"
                ),
            }
        )
    for view in ("front", "side", "back"):
        if view in images:
            content.append(
                {
                    "type": "text",
                    "text": f"以下是{VIEW_LABELS.get(view, view)}照片:",
                }
            )
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": _to_data_uri(images[view])},
                }
            )

    messages = [
        SystemMessage(content=POSTURE_VLM_OBSERVE_SYSTEM),
        HumanMessage(content=content),
    ]
    return invoke_structured(llm, messages, output_name="体态照片观察")


def run_llm_decide(
    *,
    observations_text: str,
    qa_transcript_text: str,
    focus_observations_text: str,
    medical_context: str,
    knowledge_context: str,
    round_info: str,
) -> LLMDecision:
    """调用文本模型做下一步研判决策。"""
    system = POSTURE_LLM_REASON_SYSTEM_TEMPLATE.format(
        medical_safety_disclaimer=MEDICAL_SAFETY_DISCLAIMER,
        round_info=round_info,
        medical_context=medical_context,
        knowledge_context=knowledge_context,
    )
    focus_block = (
        f"【视觉模型复查追加观察】\n{focus_observations_text}"
        if focus_observations_text.strip()
        else ""
    )
    user = POSTURE_LLM_REASON_USER_TEMPLATE.format(
        observations=observations_text,
        focus_block=focus_block,
        qa_transcript=qa_transcript_text or "(暂无问答)",
    )

    prompt = [
        SystemMessage(content=system),
        HumanMessage(content=user),
    ]
    llm = get_chat_model().with_structured_output(LLMDecision)
    return invoke_structured(llm, prompt, output_name="体态研判决策")
