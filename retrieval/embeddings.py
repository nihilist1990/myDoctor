"""Embedding 模型工厂。

设计重点
--------
1. 与 ChatModel 一样,所有调用方不直接 import 具体 provider,统一从这里拿 embeddings。
2. embedding provider 与 LLM provider 解耦:chat 走方舟、embedding 走本地是完全可行的。
3. lru_cache 单例,避免重复构造,也让 Chroma 等下游能稳定持有同一个 embedding 实例。

Java 开发者注意
---------------
- 等价于 Spring `@Bean Embeddings embeddings()` 工厂。
- Embeddings 在 LangChain 里是个抽象基类,只要求 embed_query / embed_documents 两个方法,
  各 provider 实现自己的。
- 本地模型走 HuggingFace Hub,首次启动会下载模型文件(默认到 ~/.cache/huggingface/),
  类似 Maven 第一次 build 时拉依赖到 ~/.m2。
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from config.settings import (
    get_ark_api_key,
    get_ark_base_url,
    get_ark_embedding_model,
    get_embedding_provider,
    get_local_embedding_model_name,
    get_ollama_base_url,
    get_ollama_embedding_model,
    is_embedding_available,
)


@lru_cache(maxsize=1)
def get_embeddings() -> Any:
    """返回 LangChain Embeddings 实例(单例)。

    未配置时抛 RuntimeError;调用方应先用 is_embedding_available() 守卫。
    """
    if not is_embedding_available():
        raise RuntimeError(
            "Embedding 未配置。请在 .env 中设置 EMBEDDING_PROVIDER + 相应参数。"
        )

    provider = get_embedding_provider()

    # ============================================================
    # 火山方舟(走 OpenAI 兼容 /v1/embeddings)
    # ============================================================
    if provider == "ark":
        from langchain_openai import OpenAIEmbeddings

        return OpenAIEmbeddings(
            model=get_ark_embedding_model(),
            api_key=get_ark_api_key(),
            base_url=get_ark_base_url(),
            chunk_size=16,
            # ⚠️ 关掉 tiktoken 客户端预编码,国内"OpenAI 兼容"embedding API
            # 只接受字符串输入,不接受 token id 数组。
            check_embedding_ctx_length=False,
        )

    # ============================================================
    # 本地 Ollama 服务(默认 bge-m3)
    # ============================================================
    if provider == "ollama":
        # 延迟 import:没装 langchain-ollama 的人不受影响
        from langchain_ollama import OllamaEmbeddings

        # Ollama 是独立常驻进程(ollama serve),模型需先 `ollama pull bge-m3`。
        # 和 local(HuggingFace 进程内推理)的区别类似:
        #   local  = 应用内嵌推理库(像把 SQLite 驱动打进应用)
        #   ollama = 独立模型服务,应用只发 HTTP(像连一个本地的 Redis)
        return OllamaEmbeddings(
            model=get_ollama_embedding_model(),
            base_url=get_ollama_base_url(),
        )

    # ============================================================
    # 本地 HuggingFace 模型(默认 bge-small-zh-v1.5)
    # ============================================================
    if provider == "local":
        # 延迟 import,避免没装 sentence-transformers 时整个应用启动失败
        from langchain_huggingface import HuggingFaceEmbeddings

        model_name = get_local_embedding_model_name()

        # BGE 系列推荐配置:
        # - normalize_embeddings=True 让向量归一化,余弦相似度可以直接用内积
        # - encode_kwargs 控制每次 encode 调用的参数
        return HuggingFaceEmbeddings(
            model_name=model_name,
            model_kwargs={"device": "cpu"},  # 学习项目默认 CPU,有 GPU 改 "cuda"
            encode_kwargs={"normalize_embeddings": True},
        )

    raise RuntimeError(f"Embedding 暂不支持 provider: {provider}")