"""采集工具的值对象、状态常量与异常(无第三方依赖)。

Java 开发者注意:
- ``@dataclass`` 约等于 Lombok ``@Data`` 生成的不可变值对象;
- ``frozen=True`` 类似 Java ``record``,构造后不能改字段。
"""

from __future__ import annotations

from dataclasses import dataclass

# ============================================================
# 抓取通道
# ============================================================
CHANNEL_HTTP = "http"
CHANNEL_MANUAL = "manual"
CHANNEL_BROWSER = "browser"
CHANNELS = (CHANNEL_HTTP, CHANNEL_MANUAL, CHANNEL_BROWSER)

# ============================================================
# 抓取结果状态(blocked 是"正常结果"不是异常,调用方按状态分支)
# ============================================================
FETCHED = "fetched"                    # 成功
BLOCKED = "blocked"                    # 403/412:WAF/反爬,引导人工下载
ROBOTS_DISALLOWED = "robots_disallowed"  # robots.txt 禁止
TOO_LARGE = "too_large"                # 超过大小上限,已主动断流
NOT_MODIFIED = "not_modified"          # 预留给未来 ETag 增量,本期不产生
FETCH_ERROR = "error"                  # URL 非法/网络错/超时/其他 4xx5xx

# ============================================================
# 审批状态 / 索引状态(字符串闭集)
# ============================================================
REVIEW_PENDING = "pending"
REVIEW_APPROVED = "approved"
REVIEW_REJECTED = "rejected"

INDEX_NOT_INDEXED = "not_indexed"  # 已批准,尚未向量化
INDEX_INDEXED = "indexed"          # 未来第 6 段:已进向量库
INDEX_STALE = "stale"              # 未来第 6 段:内容更新,旧向量待下架重建

# item JSONL / manifest 的 schema 版本,未来不兼容演进时判断
SCHEMA_VERSION = 1


@dataclass(frozen=True)
class FetchRequest:
    """一次抓取请求。etag/last_modified 预留给未来条件请求(增量)。"""

    url: str
    etag: str | None = None
    last_modified: str | None = None


@dataclass
class FetchResult:
    """抓取结果。成功时 ``status=FETCHED`` 且带 content;其余状态均不产生队列条目。"""

    status: str
    requested_url: str
    final_url: str | None = None
    http_status: int | None = None
    content_type: str | None = None
    content: bytes | None = None
    size_bytes: int | None = None
    etag: str | None = None
    last_modified: str | None = None
    error_code: str | None = None       # timeout / network / unsupported_scheme / http_4xx ...
    error_message: str | None = None
    robots_note: str | None = None
    channel: str = CHANNEL_HTTP

    @property
    def ok(self) -> bool:
        return self.status == FETCHED


class BrowserUnavailableError(RuntimeError):
    """进程内浏览器通道不可用:浏览器下载由 CUA 沙箱在进程外完成。文案自带操作指引。"""


class DuplicateItemError(Exception):
    """同 sha256 内容已在队列中,拒绝重复入队。"""

    def __init__(self, sha256: str, existing_item_id: str, review_status: str):
        self.sha256 = sha256
        self.existing_item_id = existing_item_id
        self.review_status = review_status
        super().__init__(
            f"内容已存在(sha256={sha256[:12]}…):{existing_item_id}({review_status})"
        )


class ReviewValidationError(ValueError):
    """审批表单不满足合规校验,message 直接展示给操作者。"""


class ItemNotFoundError(KeyError):
    def __init__(self, item_id: str):
        self.item_id = item_id
        super().__init__(f"条目不存在:{item_id}")


class InvalidStateError(RuntimeError):
    """状态流转非法(如批准一个已处理的条目)。"""
