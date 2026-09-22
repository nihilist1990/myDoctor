"""采集编排层(独立工具的"service"):抓取 → 标识 → 入队 / 审批状态机调用。

这一层不管打印/交互(那是 cli.py 的事),负责:
- 抓取结果分支(fetched 才入队;blocked/robots/超限/重复一律不入队)
- sha256 去重、raw 落盘、source 注册与默认值记忆
- 审批字段的**合规校验**(A 署名 / B 必须有出处链接 / C 只能手工摘录)
"""

from __future__ import annotations

import mimetypes
import logging
from pathlib import Path
from urllib.parse import urlsplit

from tools.knowledge_curation import config, store
from tools.knowledge_curation.extract import summarize_content
from tools.knowledge_curation.fetchers import get_fetcher
from tools.knowledge_curation.models import (
    CHANNEL_BROWSER,
    CHANNEL_HTTP,
    CHANNEL_MANUAL,
    FetchRequest,
    FetchResult,
    ReviewValidationError as ValError,
)

logger = logging.getLogger(__name__)

SUMMARY_MAX = 2000
ATT_DESC = {
    "A": "开放数据/开放许可,需按许可证署名",
    "B": "政府公开,须注明出处并保留链接",
    "C": "版权出版物,仅限本地个人学习手工摘录,不分发",
}


# ============================================================
# 源 id 推导
# ============================================================

def derive_source_id(url: str) -> str:
    """由 URL 自动派生稳定 source_id(如 https://www.who.int/x → ``who_int``)。

    规则:netloc 去掉前导 ``www.``,点变下划线,只留字母数字下划线。
    # Java 开发者注意:这相当于一段静态工具方法,无副作用。
    """
    try:
        netloc = urlsplit(url).netloc.split(":")[0].lower()
    except ValueError:
        return "manual_imports"
    if not netloc:
        return "manual_imports"
    host = netloc[4:] if netloc.startswith("www.") else netloc
    clean = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in host.replace(".", "_"))
    clean = "_".join(filter(None, clean.split("_")))
    return clean or "manual_imports"


# ============================================================
# 入队(网络)
# ============================================================

def ingest_url(
    url: str,
    *,
    actor: str,
    source_id: str | None = None,
    channel: str = CHANNEL_HTTP,
    source_defaults: dict | None = None,
) -> dict:
    """从 URL 采集并入队。返回 ``{"ok": bool, ...}``;失败时绝不在队列/磁盘留痕。"""
    try:
        fetcher = get_fetcher(channel)
    except ValueError as exc:
        return _fail("error", str(exc))

    if channel == CHANNEL_BROWSER:
        result: FetchResult = fetcher.fetch_safe(FetchRequest(url))  # type: ignore[attr-defined]
    else:
        result = fetcher.fetch(FetchRequest(url))

    if not result.ok:
        return {
            "ok": False,
            "status": result.status,
            "message": result.error_message or result.status,
            "http_status": result.http_status,
        }

    content = result.content or b""
    filename = _filename_of(result)
    return _admit(
        content=content,
        filename=filename,
        content_type=result.content_type,
        channel=channel,
        actor=actor,
        snapshot=dict(
            requested_url=result.requested_url,
            final_url=result.final_url,
            origin_url="",
            content_type=result.content_type,
            size_bytes=result.size_bytes,
            http_status=result.http_status,
            etag=result.etag,
            last_modified=result.last_modified,
            robots_note=result.robots_note,
            fetched_at=store.now_iso(),
            fetched_by=actor,
            filename=filename,
        ),
        source_id=source_id,
        origin_url="",
        source_defaults=source_defaults,
    )


def ingest_file(
    path: str | Path,
    *,
    actor: str,
    origin_url: str = "",
    source_id: str | None = None,
    source_defaults: dict | None = None,
    channel: str = CHANNEL_MANUAL,
) -> dict:
    """登记一个本地已下载文件进同一队列。

    两种文件通道:
    - ``manual``(默认):人工在自己浏览器里下载后登记;
    - ``browser``:由 CUA 沙箱里的真实 Edge 自动下载(进程外操作)后登记,
      必须带 ``origin_url``(B 级审批也要出处链接)。
    """
    if channel not in (CHANNEL_MANUAL, CHANNEL_BROWSER):
        return _fail(
            "error",
            f"文件登记只支持 manual/browser 通道,收到 {channel!r}",
        )
    file_path = Path(path)
    if not file_path.is_file():
        return _fail("error", f"本地文件不存在或不是文件:{file_path}")
    if channel == CHANNEL_BROWSER and not origin_url.strip():
        return _fail(
            "error",
            "browser 通道(CUA 沙箱自动下载)必须用 --origin 提供下载页 URL,保证可审计。",
        )

    content = file_path.read_bytes()
    max_bytes = config.fetch_max_bytes()
    if len(content) > max_bytes:
        return _fail(
            "too_large",
            f"文件 {len(content)} 字节超过上限 {max_bytes},拒绝入队"
            "(可调高 KNOWLEDGE_FETCH_MAX_BYTES)。",
        )

    content_type, _ = mimetypes.guess_type(file_path.name)
    filename = file_path.name
    return _admit(
        content=content,
        filename=filename,
        content_type=content_type,
        channel=channel,
        actor=actor,
        snapshot=dict(
            requested_url="",
            final_url="",
            origin_url=origin_url.strip(),
            content_type=content_type,
            size_bytes=len(content),
            http_status=None,
            etag=None,
            last_modified=None,
            robots_note=None,
            fetched_at=store.now_iso(),
            fetched_by=actor,
            filename=filename,
        ),
        source_id=source_id,
        origin_url=origin_url,
        source_defaults=source_defaults,
    )


def _admit(
    *,
    content: bytes,
    filename: str,
    content_type: str | None,
    channel: str,
    actor: str,
    snapshot: dict,
    source_id: str | None,
    origin_url: str,
    source_defaults: dict | None,
) -> dict:
    """fetched 之后的公共入队流程:去重 → 提取 → 注册源 → raw 落盘 → 写 JSONL。"""
    sha = store.sha256_hex(content)
    existing = store.find_by_sha256(sha)
    if existing:
        first = existing[0]
        status = first.get("review", {}).get("review_status", "?")
        hint = {
            "pending": "该内容已在待审批队列中",
            "approved": "该内容此前已批准",
            "rejected": "该内容此前已拒绝;如确需重审,请先 reopen 旧条目",
        }.get(status, "该内容已存在")
        return _fail("duplicate", f"{hint}:{first['item_id']}({status})",
                     existing_item_id=first["item_id"], existing_status=status)

    extracted = summarize_content(content, content_type, filename)

    if source_id:
        sid = source_id
    elif origin_url:
        sid = derive_source_id(origin_url)
    elif snapshot.get("final_url"):
        sid = derive_source_id(snapshot["final_url"])
    else:
        sid = "manual_imports"

    known_defaults = (store.get_source(sid) or {}).get("defaults", {})
    merged_defaults = {**known_defaults, **(source_defaults or {})}

    # 先构造 item 拿到 item_id(raw 路径需要它),再一次性注册源 + 落 raw + 写队列
    item = store.build_pending_item(
        source_id=sid,
        channel=channel,
        snapshot=snapshot,
        raw_rel_path="",
        sha=sha,
        size_bytes=len(content),
        extract=extracted,
        review_defaults=merged_defaults,
        submitted_by=actor,
    )
    raw_rel = store.save_raw(channel, filename, content, item["item_id"])
    item["raw"]["path"] = raw_rel
    store.insert_item(item)

    entry = store.register_or_touch_source(
        sid,
        channel=channel,
        url=snapshot.get("final_url") or "",
        origin_url=origin_url,
        actor=actor,
        defaults=merged_defaults,
        last_item_id=item["item_id"],
        last_sha256=sha,
    )
    logger.info("知识入队:%s (%s, %d 字节)", item["item_id"], sid, len(content))
    return {"ok": True, "item": item, "source": entry, "filename": filename}


def _fail(status: str, message: str, **extra) -> dict:
    return {"ok": False, "status": status, "message": message, **extra}


def _filename_of(result: FetchResult) -> str:
    from tools.knowledge_curation.fetchers.http_direct import filename_from_headers

    # FetchResult 未携带 Content-Disposition,这里按 final_url + Content-Type 派生;
    # fetcher 里的工具函数已支持 Content-Disposition,供未来需要时透传。
    return filename_from_headers(
        None, result.final_url or result.requested_url, result.content_type
    )


# ============================================================
# 审批
# ============================================================

def approve(item_id: str, *, actor: str, fields: dict) -> dict:
    """校验并批准。成功返回更新后的 item;失败抛 :class:`ReviewValidationError`。"""
    item = store.require_item(item_id)
    cleaned = _validate_review_fields(item, fields)
    updated = store.approve_item(item_id, reviewer=actor, fields=cleaned)
    store.remember_source_defaults(
        item["source_id"],
        domain=cleaned["domain"],
        authority_tier=cleaned["authority_tier"],
        license=cleaned["license"],
        attribution=cleaned["attribution"],
        language=cleaned["language"],
        chunk_type=cleaned["chunk_type"],
        condition=cleaned.get("condition", ""),
        edition=cleaned.get("edition", ""),
    )
    return updated


def reject(item_id: str, *, actor: str, reason: str) -> dict:
    reason = (reason or "").strip()
    if not reason:
        raise ValError("拒绝理由必填(为什么这条知识不能进权威库)。")
    store.require_item(item_id)
    return store.reject_item(item_id, reviewer=actor, reason=reason)


def reopen(item_id: str) -> dict:
    store.require_item(item_id)
    return store.reopen_item(item_id)


def _validate_review_fields(item: dict, fields: dict) -> dict:
    snapshot = item.get("source_snapshot", {})
    channel = item.get("channel")

    summary = str(fields.get("summary", "")).strip()
    if len(summary) < 10:
        raise ValError("请填写至少 10 个字的人工摘要(这是什么知识、覆盖什么)。")
    if len(summary) > SUMMARY_MAX:
        raise ValError(f"摘要不超过 {SUMMARY_MAX} 字,当前 {len(summary)} 字。")

    domain = str(fields.get("domain", "")).strip()
    if domain not in config.DOMAINS:
        raise ValError(f"领域必须是 {config.DOMAINS} 之一。")

    tier = str(fields.get("authority_tier", "")).strip().upper()
    if tier not in config.AUTHORITY_TIERS:
        raise ValError("权威分级必须是 A/B/C。")

    license_code = str(fields.get("license", "")).strip()
    if license_code not in config.LICENSES:
        raise ValError(f"许可必须取自闭集:{', '.join(config.LICENSES)}。")

    attribution = str(fields.get("attribution", "")).strip()
    if not attribution:
        raise ValError("署名/出处必填(A 级署名、B 级注明出处、C 级写书目)。")

    language = str(fields.get("language", "zh")).strip() or "zh"
    chunk_type = str(fields.get("chunk_type", "")).strip()
    if chunk_type not in config.CHUNK_TYPES:
        raise ValError(f"未来切分类型必须是 {config.CHUNK_TYPES} 之一。")

    has_url = bool(snapshot.get("final_url") or snapshot.get("origin_url"))
    if tier == "B" and not has_url:
        raise ValError("B 级政府公开内容必须保留出处链接(手工通道请用 --origin 补 URL)。")

    if tier == "C":
        if channel != CHANNEL_MANUAL:
            raise ValError("C 级版权内容只允许手工摘录通道(import),禁止自动抓取。")
        if license_code != "copyright_manual_excerpt":
            raise ValError("C 级内容许可必须是 copyright_manual_excerpt。")
    if license_code == "copyright_manual_excerpt" and tier != "C":
        raise ValError("copyright_manual_excerpt 只能配 C 级版权摘录。")

    return {
        "summary": summary,
        "domain": domain,
        "authority_tier": tier,
        "license": license_code,
        "attribution": attribution,
        "language": language,
        "condition": str(fields.get("condition", "")).strip(),
        "edition": str(fields.get("edition", "")).strip(),
        "chunk_type": chunk_type,
        "note": str(fields.get("note", "")).strip(),
    }


# 便捷只读转发,CLI/未来界面只依赖 curation 这一层
list_items = store.query_items
get_item = store.get_item
list_sources = store.list_sources
read_raw = store.read_raw
raw_abs_path = store.raw_abs_path
iter_indexable_items = store.iter_indexable_items
