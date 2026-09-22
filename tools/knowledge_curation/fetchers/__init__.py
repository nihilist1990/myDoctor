"""抓取通道工厂。

- http:标准库 urllib 直连(默认)
- browser:进程内不实现——浏览器下载由 CUA 沙箱(真 Edge)在进程外完成,
  下载后用 `import --channel browser` 登记;fetch 只给操作指引
- manual:不走网络,由 curation 直接接收本地文件字节,不经此工厂
"""

from __future__ import annotations

from tools.knowledge_curation.models import CHANNEL_BROWSER, CHANNEL_HTTP, FetchRequest, FetchResult


class Fetcher:
    """Fetcher 协议(鸭子类型,不强制继承):实现 ``fetch(FetchRequest) -> FetchResult``。"""

    channel: str

    def fetch(self, request: FetchRequest) -> FetchResult:  # pragma: no cover - 协议
        raise NotImplementedError


def get_fetcher(channel: str) -> Fetcher:
    if channel == CHANNEL_HTTP:
        from tools.knowledge_curation.fetchers.http_direct import HttpDirectFetcher
        return HttpDirectFetcher()
    if channel == CHANNEL_BROWSER:
        from tools.knowledge_curation.fetchers.browser import BrowserFetcher
        return BrowserFetcher()
    raise ValueError(
        f"未知或不可用的网络抓取通道:{channel!r}(manual 通道请用 import 子命令)"
    )
