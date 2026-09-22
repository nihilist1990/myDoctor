"""采集工具自己的配置(独立于主应用 ``config/settings.py``)。

所有运行参数从环境变量读,默认值保证零配置可用。为了与项目习惯一致,
启动时会**尝试**加载项目根目录的 ``.env``(python-dotenv 是主应用已有依赖);
没装 python-dotenv 时安静跳过,纯靠环境变量也能跑。

Java 开发者注意:这里故意不用 ``@lru_cache``——配置函数每次读环境变量,
测试里 ``monkeypatch.setenv`` 立即生效,不用清缓存。
"""

from __future__ import annotations

import os
from pathlib import Path

# 本文件: tools/knowledge_curation/config.py → 上溯三级 = 项目根
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _load_dotenv_once() -> None:
    """尝试加载项目根 .env;python-dotenv 缺失或文件不存在都不报错。"""
    try:
        from dotenv import load_dotenv  # 主应用 requirements 已含,但不强制
    except ImportError:
        return
    env_path = PROJECT_ROOT / ".env"
    if env_path.exists():
        load_dotenv(env_path, override=False)


_load_dotenv_once()


def root_dir() -> Path:
    """知识源根目录(与主应用约定一致),默认 ``data/knowledge_sources``。

    返回模块级 :data:`STORE_ROOT`;测试通过 monkeypatch 该变量做目录隔离
    (与主应用 ``storage.db.DB_PATH`` 同款约定)。
    """
    return STORE_ROOT


# 每次运行时读这个模块属性,不要在 import 时缓存到别的变量里。
STORE_ROOT = Path(os.getenv("KNOWLEDGE_CURATION_ROOT", "data/knowledge_sources"))


def fetch_timeout() -> float:
    """单次 HTTP 抓取超时(秒),默认 30。"""
    try:
        return float(os.getenv("KNOWLEDGE_FETCH_TIMEOUT", "30"))
    except ValueError:
        return 30.0


def fetch_max_bytes() -> int:
    """下载文件大小上限(字节),默认 20 MiB;流式读取,超限即断。"""
    try:
        return int(os.getenv("KNOWLEDGE_FETCH_MAX_BYTES", str(20 * 1024 * 1024)))
    except ValueError:
        return 20 * 1024 * 1024


def fetch_min_interval() -> float:
    """同域名两次请求之间的最小间隔(秒),默认 2,合规限速用。"""
    try:
        return float(os.getenv("KNOWLEDGE_FETCH_MIN_INTERVAL", "2"))
    except ValueError:
        return 2.0


def fetch_user_agent() -> str:
    """抓取时发送的 User-Agent,必须可辨识(不伪装浏览器)。"""
    return os.getenv(
        "KNOWLEDGE_FETCH_USER_AGENT",
        "MyDoctorKnowledgeBot/0.1 (+local-personal-prototype)",
    )


# 审批表单的闭集(CLI 交互提示与校验共用)
DOMAINS = ("nutrition", "rehab", "posture", "fitness", "general")
AUTHORITY_TIERS = ("A", "B", "C")
LICENSES = (
    "public_domain",            # 公共领域 / CC0(USDA 等)
    "cc_by_4",                  # CC-BY 4.0
    "cc_by_sa_4",               # CC-BY-SA 4.0(ODbL 精神接近,署名+同许可)
    "ogl_v3",                   # 英国 Open Government Licence
    "odbl",                     # Open Database License(Open Food Facts)
    "government_public_cite",   # 政府公开·注明出处(卫健委/体育总局等,B 级默认)
    "copyright_manual_excerpt", # 版权出版物·个人学习手工摘录(C 级唯一许可)
    "other",
)
CHUNK_TYPES = ("guideline_section", "markdown_section", "structured_food_row")
