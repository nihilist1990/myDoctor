"""浏览器抓取通道 —— 由 **CUA 沙箱在进程外**承担,本进程不放浏览器自动化依赖。

背景与决策(2026-09-19 更新,替代原 Playwright 方案):

卫健委 nhc.gov.cn 对非浏览器请求一律 412(JS/反爬挑战)。原计划用 Playwright
驱动本机 Chrome 过 WAF;实测环境已具备一次性 Windows Sandbox + cua-driver
(真实 Edge + GUI 操作,见 memory: sandbox-cua-environment),浏览器下载
改由 CUA 操作员(AI agent)在沙箱内完成:

    沙箱 Edge 打开页面/站内搜索 → 下载到读写交换目录
      → 宿主机执行 `import --channel browser --origin <页面URL> <文件>` 登记

这样做的理由:
1. **隔离**:反爬站点的自动化痕迹留在一次性沙箱里,关窗即销毁,不污染主力桌面;
2. **可审计**:下载动作仍产出原始件 + 出处 URL,走同一道人工审批闸门;
3. **零依赖**:采集工具保持纯标准库,不需要 playwright/chromium(近 200MB)。

因此本模块不再尝试进程内浏览器(Playwright 方案搁置),``fetch --browser``
只打印操作指引;真正的登记入口是 ``import --channel browser``。
接口形状与 :class:`HttpDirectFetcher` 保持一致(进 FetchRequest,出 FetchResult),
若未来要做进程内浏览器自动化,调用方(curation)无需改动。
"""

from __future__ import annotations

from tools.knowledge_curation.models import (
    CHANNEL_BROWSER,
    FETCH_ERROR,
    BrowserUnavailableError,
    FetchRequest,
    FetchResult,
)

CUA_GUIDANCE = (
    "浏览器通道由 CUA 沙箱在进程外完成,走任务清单批处理(本进程不跑浏览器自动化):\n"
    "  Phase 1  写 discover 任务清单(JSON),一次跑完'搜索 → 通知页 → PDF 附件':\n"
    "     python -m tools.knowledge_curation browser <discover.json> --start\n"
    "  → 读候选矩阵,在生成的 *.download-template.json 里勾 selected:true\n"
    "  Phase 2  批量下载并直接登记(也可只下载后手动 import):\n"
    "     python -m tools.knowledge_curation browser <template.json>"
    " --import-after-download\n"
    "  之后 approve / index 流程不变。默认零截图;模板与任务 JSON 见"
    " skill knowledge-curation。\n"
    "  (旧的逐步手工排障仍可用:import --channel browser --origin <下载页URL> <文件>)"
)


def is_available() -> bool:
    """进程内浏览器通道始终不可用(CUA 是进程外操作员模式)。"""
    return False


class BrowserFetcher:
    channel = CHANNEL_BROWSER

    def fetch(self, request: FetchRequest) -> FetchResult:
        raise BrowserUnavailableError(CUA_GUIDANCE)

    def fetch_safe(self, request: FetchRequest) -> FetchResult:
        """不抛异常的包装,给 CLI 一个稳定的 FetchResult 出口。"""
        try:
            return self.fetch(request)
        except BrowserUnavailableError as exc:
            return FetchResult(
                status=FETCH_ERROR,
                requested_url=request.url,
                error_code="browser_uses_cua_sandbox",
                error_message=str(exc),
                channel=self.channel,
            )
