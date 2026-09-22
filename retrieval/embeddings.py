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

from dataclasses import dataclass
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


@dataclass(frozen=True)
class EmbeddingIdentity:
    """一个 collection "该用谁来算向量" 的身份卡。

    Java 开发者注意:``@dataclass(frozen=True)`` 基本就是 Java 14+ 的
    ``record``——全字段不可变、自动生成 eq/hash,适合做值对象。

    三个字段全等才视为同一个 embedding:provider(local/ollama/ark)+
    模型名 + 输出维度。模型同维度不同语义也可能发生(两个不同的 1024 维
    模型同库混写),所以光比维度不够。
    """

    provider: str
    model: str
    dimension: int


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


@lru_cache(maxsize=1)
def get_embedding_identity() -> EmbeddingIdentity:
    """返回当前 embedding 的身份卡(provider/模型/实测维度),单例缓存。

    - provider/model 直接从 settings 读;
    - **维度用一次 ``embed_query`` 探针实测**,不维护"模型 → 维度"写死映射:
      ark 填的是 endpoint id,背后挂的模型随时可换,写死必然失真。
      探针只有一次 API 调用,与 get_embeddings 同生命周期缓存。

    未配置 embedding 时抛 RuntimeError——写路径本来就必须有 embedding,
    调用方应先 ``is_embedding_available()`` 守卫。
    """
    if not is_embedding_available():
        raise RuntimeError(
            "Embedding 未配置。请在 .env 中设置 EMBEDDING_PROVIDER + 相应参数。"
        )

    provider = get_embedding_provider()
    model = {
        "ark": get_ark_embedding_model(),
        "ollama": get_ollama_embedding_model(),
        "local": get_local_embedding_model_name(),
    }.get(provider)
    if not model:
        raise RuntimeError(f"Embedding 暂不支持 provider: {provider}")

    # 注意调本模块的 get_embeddings()(模块全局):测试 monkeypatch
    # embeddings.get_embeddings 注入 FakeEmbeddings 时,这里拿到的就是假实例。
    dimension = len(get_embeddings().embed_query("embedding-dimension-probe"))
    return EmbeddingIdentity(provider=provider, model=model, dimension=dimension)