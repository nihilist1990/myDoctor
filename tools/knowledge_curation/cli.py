"""知识采集后台的命令行入口。

用法(项目根目录)::

    python -m tools.knowledge_curation browser <task.json> [--start] [--stop]
                                       [--keep] [--import-after-download]
                                       [--origin-map map.json] [--dry-run]
    python -m tools.knowledge_curation fetch <url> [--browser] [--source ID]
    python -m tools.knowledge_curation import <本地文件> [--origin 原URL] [--source ID]
    python -m tools.knowledge_curation pending
    python -m tools.knowledge_curation list [--status pending|approved|rejected] [--source ID]
    python -m tools.knowledge_curation show <item_id>
    python -m tools.knowledge_curation approve <item_id>      # 交互式,回车接受默认值
    python -m tools.knowledge_curation reject <item_id> [--reason 理由]
    python -m tools.knowledge_curation reopen <item_id>
    python -m tools.knowledge_curation index [--dry-run] [--source ID] [--limit N]
    python -m tools.knowledge_curation reap
    python -m tools.knowledge_curation sources

退出码:0 成功;1 用法/校验/状态错误;2 抓取失败但流程正常(blocked/robots/超限/重复)。
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
import unicodedata
from pathlib import Path

from tools.knowledge_curation import config, curation, store
from tools.knowledge_curation.models import (
    CHANNEL_BROWSER,
    CHANNEL_HTTP,
    DuplicateItemError,
    InvalidStateError,
    ItemNotFoundError,
    REVIEW_APPROVED,
    REVIEW_PENDING,
    REVIEW_REJECTED,
    ReviewValidationError,
)

# 状态 -> 中文展示
_STATUS_CN = {
    REVIEW_PENDING: "待审批",
    REVIEW_APPROVED: "已批准",
    REVIEW_REJECTED: "已拒绝",
}
_KIND_CN = {"html": "网页", "pdf": "PDF", "text": "文本", "other": "其他"}


# ============================================================
# 输出小工具
# ============================================================

def _w(s: str) -> int:
    """按 East Asian Width 计算终端显示宽度(中文算 2 列)。"""
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in s)


def _pad(s: str, width: int) -> str:
    return s + " " * max(0, width - _w(s))


def _clip(s: str, width: int) -> str:
    if _w(s) <= width:
        return s
    out = ""
    for ch in s:
        if _w(out + ch) > width - 1:
            return out + "…"
        out += ch
    return out


def _human_size(n: int | None) -> str:
    if n is None:
        return "-"
    if n >= 1024 * 1024:
        return f"{n / 1024 / 1024:.1f}MB"
    if n >= 1024:
        return f"{n / 1024:.1f}KB"
    return f"{n}B"


def _item_row(item: dict) -> str:
    review = item.get("review", {})
    extract = item.get("extract", {})
    snapshot = item.get("source_snapshot", {})
    title = extract.get("title") or snapshot.get("filename") or "(无标题)"
    status = _STATUS_CN.get(review.get("review_status"), review.get("review_status", "?"))
    kind = _KIND_CN.get(extract.get("kind"), extract.get("kind", "?"))
    return "  ".join([
        _pad(item.get("item_id", ""), 18),
        _pad(status, 6),
        _pad(item.get("source_id", ""), 26),
        _pad(item.get("channel", ""), 6),
        _pad(kind, 4),
        _clip(title, 40),
    ])


def _print_item_list(items: list[dict], empty_hint: str) -> None:
    if not items:
        print(empty_hint)
        return
    print(_pad("ID", 18), _pad("状态", 6), _pad("来源", 26),
          _pad("通道", 6), _pad("类型", 4), "标题")
    for item in items:
        print(_item_row(item))
    print(f"\n共 {len(items)} 条。用 show <id> 看详情。")


# ============================================================
# 子命令实现
# ============================================================

def cmd_browser(args: argparse.Namespace) -> int:
    """浏览器任务清单:discover 出候选矩阵 / 勾选模板后批量下载。"""
    # 延迟 import:不用 browser 时不需要这套模块
    from tools.knowledge_curation import browser_pipeline

    origin_map = None
    if args.origin_map:
        try:
            origin_map = json.loads(Path(args.origin_map).read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as e:
            print(f"❌ --origin-map 读取失败:{e}")
            return 1
        if not isinstance(origin_map, dict):
            print("❌ --origin-map 根节点必须是 JSON 对象(下载项 url/name → origin URL)")
            return 1

    return browser_pipeline.run_browser_task(
        args.task,
        actor=args.actor,
        start=args.start,
        stop=args.stop,
        keep=args.keep,
        import_after_download=args.import_after_download,
        origin_map=origin_map,
        clean_profile=args.clean_profile,
        timeout=args.timeout,
        dry_run=args.dry_run,
    )


def cmd_fetch(args: argparse.Namespace) -> int:
    if args.browser:
        # 浏览器下载是 CUA 沙箱里的进程外操作员动作,不在本进程跑浏览器自动化
        from tools.knowledge_curation.fetchers.browser import CUA_GUIDANCE

        print("ℹ️ 浏览器通道不走进程内抓取。操作方式:")
        print(CUA_GUIDANCE)
        return 2
    channel = CHANNEL_HTTP
    result = curation.ingest_url(
        args.url,
        actor=args.actor,
        source_id=args.source,
        channel=channel,
    )
    if not result["ok"]:
        status = result["status"]
        if status == "blocked":
            print("⛔ 被反爬/WAF 拦截,未入队:")
        elif status == "robots_disallowed":
            print("🤖 robots.txt 禁止抓取,未入队:")
        elif status == "too_large":
            print("📦 文件过大,未入队:")
        elif status == "duplicate":
            print("♻️  内容重复,未入队:")
        else:
            print("❌ 抓取失败,未入队:")
        print(f"  {result['message']}")
        return 2

    item = result["item"]
    extract = item["extract"]
    raw_path = (config.root_dir() / item["raw"]["path"]).resolve()
    print("✓ 已抓取并入待审批队列")
    print(f"  id:       {item['item_id']}")
    print(f"  source:   {item['source_id']}")
    print(f"  原始件:   {raw_path}")
    print(f"  大小:     {_human_size(item['raw']['size_bytes'])}")
    if extract.get("title"):
        print(f"  标题:     {extract['title']}")
    print(f"  状态:     pending(用 approve {item['item_id']} 审批)")
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    result = curation.ingest_file(
        args.path,
        actor=args.actor,
        origin_url=args.origin or "",
        source_id=args.source,
        channel=args.channel,
    )
    if not result["ok"]:
        if result["status"] == "duplicate":
            print("♻️  内容重复,未入队:")
        else:
            print("❌ 导入失败:")
        print(f"  {result['message']}")
        return 2

    item = result["item"]
    raw_path = (config.root_dir() / item["raw"]["path"]).resolve()
    channel_cn = "browser(CUA 沙箱下载)" if item["channel"] == CHANNEL_BROWSER else "manual(人工下载)"
    print(f"✓ 本地文件已登记入待审批队列({channel_cn})")
    print(f"  id:       {item['item_id']}")
    print(f"  source:   {item['source_id']}")
    print(f"  原始件:   {raw_path}")
    print(f"  大小:     {_human_size(item['raw']['size_bytes'])}")
    print(f"  状态:     pending(用 approve {item['item_id']} 审批)")
    return 0


def cmd_pending(args: argparse.Namespace) -> int:
    _print_item_list(curation.list_items(review_status=REVIEW_PENDING),
                     "队列为空:没有待审批条目。")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    items = curation.list_items(
        review_status=args.status,
        source_id=args.source,
        channel=args.channel,
    )
    _print_item_list(items, "没有符合条件的条目。")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    item = curation.get_item(args.item_id)
    if item is None:
        print(f"条目不存在:{args.item_id}")
        return 1
    printable = dict(item)
    printable["raw_abs_path"] = str(curation.raw_abs_path(item).resolve())
    print(json.dumps(printable, ensure_ascii=False, indent=2))
    return 0


def cmd_sources(args: argparse.Namespace) -> int:
    sources = curation.list_sources(active_only=False)
    if not sources:
        print("还没有注册任何知识源(fetch/import 成功后自动注册)。")
        return 0
    print(_pad("SOURCE_ID", 30), _pad("通道", 8), _pad("次数", 4),
          _pad("状态", 8), "默认分级/领域/许可")
    for s in sources:
        d = s.get("defaults", {})
        defaults = f"{d.get('authority_tier', '-')}/{d.get('domain', '-')}/{d.get('license', '-')}"
        print("  ".join([
            _pad(s.get("source_id", ""), 30),
            _pad(s.get("channel", ""), 8),
            _pad(str(s.get("fetch_count", 0)), 4),
            _pad(s.get("status", "active"), 8),
            defaults,
        ]))
    return 0


def _ask(label: str, default: str | None = None, choices: tuple | None = None,
         help_text: str = "") -> str:
    """交互式提问;回车采用默认值;choices 非空时循环到合法为止。"""
    opts = f" [{'/'.join(choices)}]" if choices else ""
    default_part = f" [{default}]" if default else ""
    while True:
        raw = input(f"{label}{opts}{default_part}{': ' if not (opts or default_part) else ' '}").strip()
        value = raw or (default or "")
        if choices and value and value not in choices:
            print(f"  请输入 {choices} 之一,或回车采用默认值。")
            continue
        return value


def cmd_approve(args: argparse.Namespace) -> int:
    item = curation.get_item(args.item_id)
    if item is None:
        print(f"条目不存在:{args.item_id}")
        return 1
    review = item.get("review", {})
    snapshot = item.get("source_snapshot", {})
    extract = item.get("extract", {})

    # 先打印条目信息,方便操作者判断
    print("=" * 70)
    print(f"条目 {item['item_id']}  来源 {item['source_id']}  通道 {item['channel']}")
    url = snapshot.get("final_url") or snapshot.get("origin_url") or snapshot.get("requested_url")
    if url:
        print(f"URL: {url}")
    print(f"文件: {snapshot.get('filename')}  ({_human_size(snapshot.get('size_bytes'))})")
    raw_path = curation.raw_abs_path(item).resolve()
    print(f"原始件(可打开人工审阅): {raw_path}")
    if extract.get("title"):
        print(f"网页标题: {extract['title']}")
    if extract.get("text_preview"):
        print(f"内容预览: {_clip(extract['text_preview'], 200)}")
    print("=" * 70)

    # 命令行 flag 优先;缺字段且未加 --yes 时交互式补
    fields = {
        "summary": args.summary or review.get("summary", ""),
        "domain": args.domain or review.get("domain") or "",
        "authority_tier": args.tier or review.get("authority_tier") or "",
        "license": args.license or review.get("license") or "",
        "attribution": args.attribution or review.get("attribution", ""),
        "language": args.language or review.get("language", "zh"),
        "condition": args.condition or review.get("condition", ""),
        "edition": args.edition or review.get("edition", ""),
        "chunk_type": args.chunk_type or review.get("chunk_type") or "guideline_section",
        "note": args.note or review.get("note", ""),
    }
    if not args.yes:
        print("填写审批信息(直接回车采用 [默认值]):")
        if not fields["summary"]:
            fields["summary"] = _ask("摘要(至少10字,这是什么知识)")
        fields["domain"] = _ask("领域", fields["domain"], config.DOMAINS)
        fields["authority_tier"] = _ask(
            "权威分级 A/B/C(A开放数据 B政府公开 C版权摘录)",
            fields["authority_tier"], config.AUTHORITY_TIERS,
        )
        tier_help = {"A": "署名许可", "B": "government_public_cite",
                     "C": "copyright_manual_excerpt"}.get(fields["authority_tier"], "")
        fields["license"] = _ask(
            f"许可(分级 {fields['authority_tier']} 常用 {tier_help})",
            fields["license"], config.LICENSES,
        )
        fields["attribution"] = _ask("署名/出处", fields["attribution"])
        fields["language"] = _ask("语言", fields["language"]) or "zh"
        fields["condition"] = _ask("相关疾病/场景(可空)", fields["condition"])
        fields["edition"] = _ask("版本/版次(可空)", fields["edition"])
        fields["chunk_type"] = _ask(
            "未来切分类型", fields["chunk_type"], config.CHUNK_TYPES,
        )
        fields["note"] = _ask("备注(可空)", fields["note"])

    try:
        updated = curation.approve(args.item_id, actor=args.actor, fields=fields)
    except ReviewValidationError as exc:
        print(f"❌ 审批未通过校验:\n  {exc}")
        return 1
    print(f"✓ 已批准:{updated['item_id']}")
    print("  index_status=not_indexed(用 index 子命令向量化进 medical_knowledge_chunks)")
    return 0


def cmd_reject(args: argparse.Namespace) -> int:
    reason = args.reason
    if not reason:
        reason = input("拒绝理由(必填): ").strip()
    try:
        curation.reject(args.item_id, actor=args.actor, reason=reason)
    except ReviewValidationError as exc:
        print(f"❌ {exc}")
        return 1

    # 状态已变更,向量必须同步下架(可能是"批准并索引过 → reopen → 再 reject"
    # 的条目,此时库里确实有向量)。原生 client 删除,不要 embedding。
    from tools.knowledge_curation import indexing

    try:
        deleted = indexing.delete_item_vectors(args.item_id)
    except Exception as exc:  # noqa: BLE001 — 不吞:用户须知道隐私数据可能残留
        print(f"❌ 条目已拒绝,但向量删除失败(请随后跑 reap 或排查):{exc}")
        return 1
    print(f"✗ 已拒绝:{args.item_id}")
    if deleted:
        print(f"  🧹 已同步下架 {deleted} 个向量 chunk")
    return 0


def cmd_reopen(args: argparse.Namespace) -> int:
    try:
        curation.reopen(args.item_id)
    except InvalidStateError as exc:
        print(f"❌ {exc}")
        return 1

    # reopen 已把"曾入索引"的条目置 stale;旧向量在此立即下架,不等下次 index。
    from tools.knowledge_curation import indexing

    try:
        deleted = indexing.delete_item_vectors(args.item_id)
    except Exception as exc:  # noqa: BLE001
        print(f"❌ 已还原为待审批,但向量删除失败(请随后跑 reap 或排查):{exc}")
        return 1
    print(f"↩️  已还原为待审批:{args.item_id}")
    if deleted:
        print(f"  🧹 已同步下架 {deleted} 个向量 chunk")
    return 0


def cmd_reap(args: argparse.Namespace) -> int:
    """孤儿回收:向量库里有、但已不在 approved 集合的条目,纯原生 client 删除。"""
    # 延迟 import:reap 需要 chromadb 但不需要 embedding/backend
    from tools.knowledge_curation import indexing

    try:
        result = indexing.reap_orphans()
    except Exception as exc:  # noqa: BLE001
        print(f"❌ 孤儿回收启动失败:{exc}")
        return 1

    if not result["reaped"] and not result["errors"]:
        print("✓ 没有孤儿向量:库内采集条目与已批准集合一致。")
    for item_id in result["reaped"]:
        print(f"🧹 已下架孤儿向量:{item_id}")
    for err in result["errors"]:
        print(f"❌ [{err['code']}] {err['item_id']} {err['message']}")
    return 1 if result["errors"] else 0


def cmd_index(args: argparse.Namespace) -> int:
    """第 6 段:已批准条目向量化进 medical_knowledge_chunks。"""
    # 延迟 import:不跑 index 时不需要 chromadb/langchain 这些重依赖
    from tools.knowledge_curation import indexing

    if args.dry_run:
        print("→ dry-run:只计算将写入的 chunk,不连向量库、不写状态。")
    try:
        report = indexing.run_index(
            source_id=args.source, limit=args.limit, dry_run=args.dry_run
        )
    except Exception as exc:  # noqa: BLE001 — embedding/chroma 整体不可用时给人话
        print(f"❌ 向量化启动失败:{exc}")
        return 1

    entries = report["planned"] if args.dry_run else report["indexed"]
    if report["processed"] == 0:
        print("没有待索引的已批准条目(approve 后才会出现在这里)。")
    else:
        label = "计划写入" if args.dry_run else "已索引"
        print(_pad("ITEM_ID", 18), _pad("来源", 26), f"{label} chunk 数")
        for e in entries:
            print("  ".join([
                _pad(e["item_id"], 18),
                _pad(e.get("source_id", ""), 26),
                str(e["chunks"]),
            ]))

    if report["errors"]:
        print(f"\n⚠️  {len(report['errors'])} 条失败(仍保持 not_indexed/stale,可修复后重跑):")
        for err in report["errors"]:
            print(f"  [{err['code']}] {err['item_id']} {err.get('source_id', '')}")
            print(f"      {_clip(err['message'], 160)}")

    if report["reaped"]:
        print(f"\n🧹 孤儿向量已下架(条目已不在已批准集合):{', '.join(report['reaped'])}")

    if not args.dry_run:
        print(
            f"\n本次写入 {report['chunks_added']} 个 chunk,"
            f"成功 {len(report['indexed'])} 条,失败 {len(report['errors'])} 条。"
        )
    return 1 if report["errors"] else 0


# ============================================================
# argparse 装配
# ============================================================

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.knowledge_curation",
        description="知识采集、人工审批与向量化后台(独立工具)",
    )
    parser.add_argument(
        "--actor", default=getpass.getuser(),
        help="操作者名(记录进审计字段),默认取系统登录用户名",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_browser = sub.add_parser(
        "browser",
        help="任务清单批量浏览器任务:discover 候选矩阵 → 勾选 → 批量下载(沙箱内执行)",
    )
    p_browser.add_argument("task", type=Path, help="任务清单 JSON(discover 或勾选后的 download 模板)")
    p_browser.add_argument("--start", action="store_true", help="沙箱没起就自动启动(本次会话结束默认关掉)")
    p_browser.add_argument("--stop", action="store_true", help="任务结束后关闭沙箱(即使是复用的)")
    p_browser.add_argument("--keep", action="store_true", help="与 --start 同用:结束后保留沙箱")
    p_browser.add_argument(
        "--import-after-download",
        action="store_true",
        help="下载成功后直接登记 browser 通道条目(需可解析 origin;进入 pending)",
    )
    p_browser.add_argument(
        "--origin-map",
        help="JSON 文件:下载项 url/name → origin URL(清单自身解析不出出处时用)",
    )
    p_browser.add_argument("--clean-profile", action="store_true",
                           help="启动 Edge 前清理 CDP profile(WAF cookie 残留;敏感任务后用)")
    p_browser.add_argument("--timeout", type=int, help="执行硬超时秒数(默认 900,可改 KNOWLEDGE_CUA_TIMEOUT_SEC)")
    p_browser.add_argument("--dry-run", action="store_true", help="只校验任务,不执行")
    p_browser.set_defaults(func=cmd_browser)

    p_fetch = sub.add_parser("fetch", help="直连抓取 URL 并入待审批队列(浏览器下载走 CUA 沙箱)")
    p_fetch.add_argument("url")
    p_fetch.add_argument(
        "--browser",
        action="store_true",
        help="打印 CUA 沙箱浏览器下载操作指引(进程内不跑浏览器自动化)",
    )
    p_fetch.add_argument("--source", help="指定 source_id,默认按域名派生")
    p_fetch.set_defaults(func=cmd_fetch)

    p_import = sub.add_parser("import", help="登记本地已下载文件(人工/CUA 浏览器通道)")
    p_import.add_argument("path", type=Path)
    p_import.add_argument("--origin", help="原始出处 URL(B 级审批必填;browser 通道强制)")
    p_import.add_argument(
        "--channel",
        choices=("manual", CHANNEL_BROWSER),
        default="manual",
        help="manual=人工下载(默认);browser=CUA 沙箱真实 Edge 自动下载,强制带 --origin",
    )
    p_import.add_argument("--source", help="指定 source_id,默认按 origin 域名/manual_imports")
    p_import.set_defaults(func=cmd_import)

    sub.add_parser("pending", help="列出待审批条目").set_defaults(func=cmd_pending)

    p_list = sub.add_parser("list", help="按状态/源/通道列出条目")
    p_list.add_argument("--status", choices=(REVIEW_PENDING, REVIEW_APPROVED, REVIEW_REJECTED))
    p_list.add_argument("--source")
    p_list.add_argument("--channel", choices=("http", "manual", "browser"))
    p_list.set_defaults(func=cmd_list)

    p_show = sub.add_parser("show", help="看单条 JSON 详情(含 raw 绝对路径)")
    p_show.add_argument("item_id")
    p_show.set_defaults(func=cmd_show)

    sub.add_parser("sources", help="列出已注册知识源与默认值记忆").set_defaults(func=cmd_sources)

    p_approve = sub.add_parser("approve", help="审批通过(默认交互式)")
    p_approve.add_argument("item_id")
    p_approve.add_argument("--yes", action="store_true", help="不交互,全部用 flag/默认值")
    p_approve.add_argument("--summary")
    p_approve.add_argument("--domain", choices=config.DOMAINS)
    p_approve.add_argument("--tier", choices=config.AUTHORITY_TIERS)
    p_approve.add_argument("--license", dest="license", choices=config.LICENSES)
    p_approve.add_argument("--attribution")
    p_approve.add_argument("--language")
    p_approve.add_argument("--condition")
    p_approve.add_argument("--edition")
    p_approve.add_argument("--chunk-type", dest="chunk_type", choices=config.CHUNK_TYPES)
    p_approve.add_argument("--note")
    p_approve.set_defaults(func=cmd_approve)

    p_reject = sub.add_parser("reject", help="拒绝(需理由)")
    p_reject.add_argument("item_id")
    p_reject.add_argument("--reason", help="拒绝理由(不给则交互输入)")
    p_reject.set_defaults(func=cmd_reject)

    p_reopen = sub.add_parser("reopen", help="把已批准/已拒绝条目还原为待审批")
    p_reopen.add_argument("item_id")
    p_reopen.set_defaults(func=cmd_reopen)

    p_reap = sub.add_parser(
        "reap",
        help="回收孤儿采集向量(不需要 embedding,embedding 不可用时也可跑)",
    )
    p_reap.set_defaults(func=cmd_reap)

    p_index = sub.add_parser(
        "index",
        help="第 6 段:把已批准条目向量化写入 medical_knowledge_chunks",
    )
    p_index.add_argument("--dry-run", action="store_true", help="只计算将写入的 chunk,不连库不写状态")
    p_index.add_argument("--source", help="只索引指定 source_id")
    p_index.add_argument("--limit", type=int, help="最多处理多少条(调试用)")
    p_index.set_defaults(func=cmd_index)
    return parser


def main(argv: list[str] | None = None) -> int:
    # Windows 控制台历史上默认 GBK,统一 UTF-8 输出避免生僻字/emoji 炸掉
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ItemNotFoundError as exc:
        print(f"❌ {exc}")
        return 1
    except InvalidStateError as exc:
        print(f"❌ 状态错误:{exc}")
        return 1
    except DuplicateItemError as exc:
        print(f"♻️  {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
