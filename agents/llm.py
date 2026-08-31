"""LLM provider 工厂。

设计重点
--------
1. 所有 chain/agent 不直接 import 具体 provider,只调用 `get_chat_model()`。
2. 切换 provider 只需要改这一处 + .env。
3. 默认 provider 为 ark(火山方舟),走 OpenAI 兼容协议,
   因此使用 `langchain_openai.ChatOpenAI` 即可接入。
4. 任何 OpenAI 协议兼容的服务(智谱、Moonshot、阿里通义兼容模式等)
   都可以照此模式扩展。

Java 开发者注意
---------------
- 这里相当于 Spring 中的 `@Bean ChatModel chatModel()` 工厂。
- `@lru_cache` 等价于让这个工厂返回单例。
- 不同 provider 的 SDK 用延迟 import,避免没装某个包就整个应用启动失败。
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from config.settings import (
    get_ark_api_key,
    get_ark_base_url,
    get_ark_max_tokens,
    get_ark_model,
    get_ark_timeout,
    get_ark_vision_model,
    get_deepseek_api_key,
    get_deepseek_base_url,
    get_deepseek_model,
    get_llm_provider,
    get_ollama_base_url,
    get_ollama_model,
)


class StructuredOutputEmptyError(RuntimeError):
    """LLM 结构化输出为空(with_structured_output 返回 None)。

    LangChain 的 with_structured_output 在 LLM 输出无法解析为目标 schema 时,
    不抛异常,而是返回 None。常见触发条件:
    - max_tokens 截断导致 JSON 不完整
    - 模型拒答或输出了纯自然语言
    - JSON 字段和 schema 不匹配

    直接 result.model_dump() 会得到令人费解的 AttributeError:
    'NoneType' object has no attribute 'model_dump'。
    统一在 invoke_structured() 里转成这个异常,让调用方一眼看出原因。
    """


def invoke_structured(chain: Any, context: Any, *, output_name: str) -> Any:
    """调用一个通过 with_structured_output 构建的 chain,并保证返回值非 None。

    参数
    ----
    chain: 已通过 `prompt | llm.with_structured_output(Schema)` 构建的 Runnable。
    context: 传给 chain.invoke 的输入(dict 或 messages)。
    output_name: 用于错误消息的中文名,例如 "康复计划" "医疗摘要"。

    返回
    ----
    Pydantic 模型实例(chain 声明的 schema 类型)。

    异常
    ----
    StructuredOutputEmptyError: LLM 未返回可解析为目标 schema 的结构化结果。
    其他任何底层异常(超时、鉴权失败、网络错误等)会原样抛出,由调用方处理。
    """
    result = chain.invoke(context)
    if result is None:
        raise StructuredOutputEmptyError(
            f"AI 未按结构化格式返回{output_name},可能是输出被截断或模型拒答"
        )
    return result


@lru_cache(maxsize=1)
def get_chat_model() -> Any:
    """根据配置返回一个 LangChain ChatModel 实例(单例)。

    返回类型用 Any 是为了避免在未安装某个 provider 包时触发 import 失败。
    实际类型是 `BaseChatModel` 的子类,实现了 LangChain 的 Runnable 接口。
    """
    provider = get_llm_provider()

    # ============================================================
    # 火山方舟(默认):OpenAI 兼容协议,用 ChatOpenAI 接入
    # ============================================================
    if provider == "ark":
        from langchain_openai import ChatOpenAI

        api_key = get_ark_api_key()
        model = get_ark_model()
        if not api_key:
            raise RuntimeError(
                "未配置 ARK_API_KEY,请在项目根目录创建 .env 并参考 .env.example。"
            )
        if not model:
            raise RuntimeError(
                "未配置 ARK_MODEL(方舟的 inference endpoint id,形如 ep-xxxxx)。"
            )

        return ChatOpenAI(
            model=model,
            api_key=api_key,
            base_url=get_ark_base_url(),
            temperature=0.3,
            # timeout / max_tokens 从 .env 读取:
            # - 非推理模型 + 大结构化输出: 默认 180s / 8192 tokens 通常够用
            # - 推理模型(如 deepseek-v4): 建议提到 300s / 16384 tokens,
            #   因为 reasoning tokens 会大量占用输出预算
            timeout=get_ark_timeout(),
            # max_retries 只对 429/5xx 起作用,不重试 timeout
            max_retries=1,
            max_tokens=get_ark_max_tokens(),
        )

    # ============================================================
    # DeepSeek 官方
    # ============================================================
    if provider == "deepseek":
        from langchain_deepseek import ChatDeepSeek

        api_key = get_deepseek_api_key()
        if not api_key:
            raise RuntimeError(
                "未配置 DEEPSEEK_API_KEY,请在项目根目录创建 .env 并参考 .env.example。"
            )

        return ChatDeepSeek(
            model=get_deepseek_model(),
            api_key=api_key,
            api_base=get_deepseek_base_url(),
            temperature=0.3,
            timeout=120,
            max_retries=2,
            max_tokens=8192,
        )

    # ============================================================
    # Ollama 本地模型
    # ============================================================
    if provider == "ollama":
        from langchain_ollama import ChatOllama

        return ChatOllama(
            model=get_ollama_model(),
            base_url=get_ollama_base_url(),
            temperature=0.3,
        )

    raise RuntimeError(f"未知的 LLM_PROVIDER: {provider}")


@lru_cache(maxsize=1)
def get_vision_model() -> Any:
    """根据配置返回一个用于多模态(图片)理解的 ChatModel 实例(单例)。

    与文本模型解耦:
    - 视觉模型有独立的 endpoint id(ARK_VISION_MODEL),不能复用 ARK_MODEL;
    - 复用同一个 ARK_API_KEY / ARK_BASE_URL(方舟视觉模型走同一套 OpenAI 兼容接口);
    - 温度设低(0.2),因为体态评估要求客观、稳定的描述,不希望发散。

    调用前应先用 config.settings.is_vision_available() 判断,未配置时
    此函数会抛错,让上层不要静默用文本模型顶替。
    """
    provider = get_llm_provider()
    if provider != "ark":
        raise RuntimeError(
            f"视觉模型当前仅支持 ark provider,当前 LLM_PROVIDER={provider}。"
        )

    from langchain_openai import ChatOpenAI

    api_key = get_ark_api_key()
    model = get_ark_vision_model()
    if not api_key:
        raise RuntimeError("未配置 ARK_API_KEY,无法初始化视觉模型。")
    if not model:
        raise RuntimeError(
            "未配置 ARK_VISION_MODEL(方舟的视觉理解 endpoint id,形如 ep-xxxxx)。"
        )

    return ChatOpenAI(
        model=model,
        api_key=api_key,
        base_url=get_ark_base_url(),
        temperature=0.2,
        timeout=get_ark_timeout(),
        max_retries=1,
        # 视觉描述输出量适中,4096 足够;刻意比文本模型低,避免图片+长输出双重成本
        max_tokens=4096,
    )