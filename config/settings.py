"""应用全局配置。

设计重点
--------
1. 所有运行时配置都从 `.env` 读取,避免散落在各处。
2. 应用启动时一次性加载并缓存。
3. 配置项做成函数返回,便于后续单元测试时 mock。

Java 开发者注意
---------------
- `python-dotenv` 类似 Spring Boot 的 `application.properties` 加载机制。
- `os.getenv("KEY", default)` 类似 Spring 的 `@Value("${KEY:default}")`。
- Python 没有 `@ConfigurationProperties`,这里直接用普通函数返回。
"""

from __future__ import annotations

import os
from functools import lru_cache

from dotenv import load_dotenv

# 进程启动时加载一次 .env
load_dotenv()


@lru_cache(maxsize=1)
def get_llm_provider() -> str:
    """当前使用的 LLM provider 名称。默认 ark(火山方舟)。"""
    return os.getenv("LLM_PROVIDER", "ark").lower()


@lru_cache(maxsize=1)
def get_agent_mode() -> str:
    """AI 助手底层走的 Agent 模式。

    可选:
    - "react"     :直接用 LangGraph prebuilt React Agent(简单、灵活,默认)
    - "conductor" :自定义 LangGraph 状态图:先做意图分类,紧急/不支持走硬编码,
                    其余走 react agent。安全边界更强,但每轮多一次 LLM 调用。
    """
    return os.getenv("AGENT_MODE", "react").lower()


# ============================================================
# 火山方舟 (Volcengine Ark) - OpenAI 兼容协议
# ============================================================

@lru_cache(maxsize=1)
def get_ark_api_key() -> str | None:
    return os.getenv("ARK_API_KEY")


@lru_cache(maxsize=1)
def get_ark_base_url() -> str:
    return os.getenv("ARK_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3")


@lru_cache(maxsize=1)
def get_ark_model() -> str:
    """方舟的 inference endpoint id,形如 ep-20260604234923-6nzw8。"""
    return os.getenv("ARK_MODEL", "")


@lru_cache(maxsize=1)
def get_ark_timeout() -> float:
    """Ark HTTP 请求超时秒数,默认 180s。

    推理模型(如 deepseek-v4)服务端思考会占用几十秒,
    大结构化输出可能耗时 90-150s,建议留 180-300s 余量。
    """
    try:
        return float(os.getenv("ARK_TIMEOUT", "180"))
    except ValueError:
        return 180.0


@lru_cache(maxsize=1)
def get_ark_max_tokens() -> int:
    """Ark 单次调用的输出 token 上限,默认 8192。

    调优建议:
    - 非推理模型 + 大结构化输出(康复/饮食/体态计划): 8192 通常够用
    - 推理模型: reasoning tokens 会占用大量额度,建议 16384-20000
    - 简单意图分类/摘要: 2048 就够
    """
    try:
        return int(os.getenv("ARK_MAX_TOKENS", "8192"))
    except ValueError:
        return 8192


@lru_cache(maxsize=1)
def get_ark_vision_model() -> str:
    """方舟的视觉理解 endpoint id,形如 ep-xxxxx。

    与文本 ARK_MODEL 独立:需要在方舟控制台单独创建一个"视觉理解"类型的
    endpoint(例如 doubao-vision 系列)。未配置时体态拍照评估安静禁用。
    """
    return os.getenv("ARK_VISION_MODEL", "")


@lru_cache(maxsize=1)
def get_ark_embedding_model() -> str:
    """方舟的 embedding endpoint id,形如 ep-xxxxx。

    需要在方舟控制台单独创建一个 embedding 类型的 endpoint
    (例如基于 doubao-embedding-large-text)。
    """
    return os.getenv("ARK_EMBEDDING_MODEL", "")


# ============================================================
# Chroma 部署模式(嵌入式 / 独立服务)
# ============================================================

@lru_cache(maxsize=1)
def get_chroma_mode() -> str:
    """向量库部署模式。

    - "local"(默认):嵌入式 PersistentClient,直接打开本地 data/chroma 目录,
      单进程独占(Streamlit 自己玩时的零部署模式)。
    - "server":连独立运行的 chroma 服务(``chroma run``),支持多写入方
      (Streamlit + 数据采集后台)并发,embedding 仍由各客户端自己算。
    """
    value = os.getenv("CHROMA_MODE", "local").strip().lower()
    return "server" if value == "server" else "local"


@lru_cache(maxsize=1)
def get_chroma_host() -> str:
    """独立 chroma 服务的主机(server 模式),默认只绑本机。"""
    return os.getenv("CHROMA_HOST", "127.0.0.1")


@lru_cache(maxsize=1)
def get_chroma_port() -> int:
    """独立 chroma 服务的端口(server 模式)。"""
    try:
        return int(os.getenv("CHROMA_PORT", "8000"))
    except ValueError:
        return 8000


@lru_cache(maxsize=1)
def get_chroma_token() -> str:
    """chroma 服务的静态鉴权 token(可选;本地 127.0.0.1 默认不需要)。

    服务端以 ``--auth token`` 方式启动时,客户端配同样的 token。
    """
    return os.getenv("CHROMA_TOKEN", "")


# ============================================================
# Embedding provider (独立于 LLM_PROVIDER)
# ============================================================

@lru_cache(maxsize=1)
def get_embedding_provider() -> str:
    """embedding provider 名称。

    与 LLM_PROVIDER 解耦:你完全可以 chat 用方舟、embedding 用本地。
    可选值:
    - "ark":走方舟文本 embedding(需要 ARK_EMBEDDING_MODEL + ARK_API_KEY)
    - "local":本地 HuggingFace 模型(默认 bge-small-zh-v1.5,进程内推理)
    - "ollama":本地 Ollama 服务(默认 bge-m3,独立常驻进程,见 OLLAMA_EMBEDDING_MODEL)
    - "none" / "off" / "":显式禁用 embedding,RAG 功能会安静降级到关键词搜索
    默认 "local",避免用户忘记设置时误调用方舟 embedding 花钱或报错。
    """
    value = os.getenv("EMBEDDING_PROVIDER", "local").strip().lower()
    # 空字符串或显式关闭一律视为禁用
    if value in ("", "none", "off", "disabled", "no", "false"):
        return "none"
    return value


@lru_cache(maxsize=1)
def get_local_embedding_model_name() -> str:
    """本地 embedding 的 HuggingFace 模型名。

    默认 BAAI/bge-small-zh-v1.5(智源 BGE 中文小模型,~120MB,512 维)。
    其他常见可选:
    - BAAI/bge-large-zh-v1.5(~1.3GB,1024 维,精度更高)
    - moka-ai/m3e-small(~120MB,512 维)
    """
    return os.getenv("LOCAL_EMBEDDING_MODEL", "BAAI/bge-small-zh-v1.5")


# ============================================================
# DeepSeek 官方
# ============================================================

@lru_cache(maxsize=1)
def get_deepseek_api_key() -> str | None:
    return os.getenv("DEEPSEEK_API_KEY")


@lru_cache(maxsize=1)
def get_deepseek_base_url() -> str:
    return os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")


@lru_cache(maxsize=1)
def get_deepseek_model() -> str:
    return os.getenv("DEEPSEEK_MODEL", "deepseek-chat")


# ============================================================
# Ollama 本地模型
# ============================================================

@lru_cache(maxsize=1)
def get_ollama_base_url() -> str:
    return os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")


@lru_cache(maxsize=1)
def get_ollama_model() -> str:
    return os.getenv("OLLAMA_MODEL", "deepseek-r1:7b")


@lru_cache(maxsize=1)
def get_ollama_embedding_model() -> str:
    """Ollama 提供 embedding 时使用的模型名(``ollama pull`` 下来的名字)。

    默认 bge-m3(智源,多语种/中文效果好,1024 维,~1.2GB,CPU 可跑)。
    备选 nomic-embed-text(更轻,~274MB,中文一般)。
    注意与 OLLAMA_MODEL(对话模型)是两个独立的模型,不要混用。
    """
    return os.getenv("OLLAMA_EMBEDDING_MODEL", "bge-m3")


def is_llm_available() -> bool:
    """是否具备调用 LLM 的最低配置。

    用于让 UI 在没有配置 API key 时退回到占位逻辑而不是直接报错。
    """
    provider = get_llm_provider()
    if provider == "ark":
        return bool(get_ark_api_key()) and bool(get_ark_model())
    if provider == "deepseek":
        return bool(get_deepseek_api_key())
    if provider == "ollama":
        # 本地服务,仅判断 URL 是否非空,连通性失败留给运行时处理。
        return bool(get_ollama_base_url())
    return False


def is_vision_available() -> bool:
    """是否具备调用视觉模型(VLM)的最低配置。

    用于让体态拍照评估在未配置视觉 endpoint 时安静禁用,不影响其他功能。
    目前视觉模型只支持 ark(复用 ARK_API_KEY + ARK_BASE_URL + ARK_VISION_MODEL)。
    """
    if get_llm_provider() != "ark":
        return False
    return bool(get_ark_api_key()) and bool(get_ark_vision_model())


def is_embedding_available() -> bool:
    """是否具备调用 embedding 模型的最低配置。

    用于让 RAG 功能在未配置 embedding 时安静地降级到关键词搜索。
    """
    provider = get_embedding_provider()
    if provider == "none":
        return False
    if provider == "ark":
        return bool(get_ark_api_key()) and bool(get_ark_embedding_model())
    if provider == "local":
        # 本地模型只要写了模型名就算可用,首次加载会自动下载
        return bool(get_local_embedding_model_name())
    if provider == "ollama":
        # 本地常驻服务:配置齐全不代表模型已 pull,连通/缺模型留给运行时报错
        return bool(get_ollama_base_url()) and bool(get_ollama_embedding_model())
    return False