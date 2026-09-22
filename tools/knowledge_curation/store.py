"""采集队列的文件存储:items.jsonl + sources.manifest.json + raw 原件。

布局(根目录默认 ``data/knowledge_sources``,与主应用约定一致)::

    <root>/
      raw/<channel>/<YYYY>/<MM>/<item_id>__<safe_filename>   # 原始件,不入 git
      staging/items.jsonl                                     # 所有 item 的最新态
      staging/sources.manifest.json                          # 源注册表 + 默认值记忆

设计要点
--------
1. **只依赖标准库**,不 import 主应用任何模块;主应用未来只通过读 approved
   JSONL 消费(接缝: :func:`iter_indexable_items`)。
2. **读路径不建目录、不建文件**(空库就是文件不存在),只有写路径才 ensure dirs。
3. **原子写**:临时文件 → fsync → ``os.replace``,读者永远看不到半个 JSON。
   所有 JSONL 变更走"全量读入 → 改 → 整体替换"(原型条目量级 <1 万,O(n) 可接受)。
4. **进程内线程安全**:按解析后的根目录路径加锁;**跨进程不保护**(未来采集后台
   独立进程时需加锁文件),但原子 replace 保证最坏只是后写覆盖先写,不会写坏文件。
5. 根目录可 monkeypatch(测试隔离):``monkeypatch.setattr(config, "STORE_ROOT", tmp)``,
   与主应用 ``storage.db.DB_PATH`` 同款约定——每次调用都读模块属性,禁止缓存。

Java 开发者注意:JSONL = 每行一个 JSON 对象的文本文件,append-only 日志的近亲;
这里为了状态流转简单,采用整体重写而非 append/compaction。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from tools.knowledge_curation import config
from tools.knowledge_curation.models import (
    CHANNELS,
    DuplicateItemError,
    INDEX_INDEXED,
    INDEX_NOT_INDEXED,
    INDEX_STALE,
    InvalidStateError,
    ItemNotFoundError,
    REVIEW_APPROVED,
    REVIEW_PENDING,
    REVIEW_REJECTED,
    SCHEMA_VERSION,
)

logger = logging.getLogger(__name__)

# 进程内锁:str(解析后的根目录) -> Lock,支持测试同时使用多个隔离目录
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


# ============================================================
# 路径与时间
# ============================================================

def _root() -> Path:
    """每次调用实时读配置中的根目录(测试 monkeypatch 后立即生效)。"""
    return Path(config.root_dir())


def _staging_dir() -> Path:
    return _root() / "staging"


def items_path() -> Path:
    return _staging_dir() / "items.jsonl"


def manifest_path() -> Path:
    return _staging_dir() / "sources.manifest.json"


def _lock_for_root() -> threading.Lock:
    key = str(_root().resolve())
    lock = _LOCKS.get(key)
    if lock is None:
        with _LOCKS_GUARD:  # double-checked locking
            lock = _LOCKS.setdefault(key, threading.Lock())
    return lock


def _ensure_dirs() -> None:
    _staging_dir().mkdir(parents=True, exist_ok=True)


def now_iso() -> str:
    """本地时区 ISO 时间戳(如 2026-09-17T21:03:11+08:00)。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def new_item_id() -> str:
    """item_id 一次性生成即稳定(随机,与内容无关——同内容跨源去重另走 sha256)。"""
    return f"item_{uuid.uuid4().hex[:12]}"


# ============================================================
# 原子写
# ============================================================

def _atomic_write(path: Path, data: str | bytes) -> None:
    """同目录临时文件 + os.replace 原子落盘(Windows/Linux 均保证替换原子性)。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "wb" if isinstance(data, bytes) else "w"
    tmp_name = f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    tmp_path = path.parent / tmp_name
    kwargs = {} if isinstance(data, bytes) else {"encoding": "utf-8"}
    try:
        with open(tmp_path, mode, **kwargs) as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


# ============================================================
# items.jsonl 读
# ============================================================

def load_items() -> list[dict[str, Any]]:
    """读全部 item(按写入顺序)。坏行跳过并 warning,不让单行损坏拖垮队列。"""
    path = items_path()
    if not path.exists():
        return []
    items: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for lineno, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError:
                logger.warning("items.jsonl 第 %d 行 JSON 损坏,已跳过", lineno)
    return items


def get_item(item_id: str) -> dict[str, Any] | None:
    for item in load_items():
        if item.get("item_id") == item_id:
            return item
    return None


def require_item(item_id: str) -> dict[str, Any]:
    item = get_item(item_id)
    if item is None:
        raise ItemNotFoundError(item_id)
    return item


def query_items(
    review_status: str | None = None,
    source_id: str | None = None,
    channel: str | None = None,
) -> list[dict[str, Any]]:
    """按状态/源/通道过滤,created_at 倒序(最新抓的排最前)。"""
    items = load_items()
    result = [
        it for it in items
        if (review_status is None or it.get("review", {}).get("review_status") == review_status)
        and (source_id is None or it.get("source_id") == source_id)
        and (channel is None or it.get("channel") == channel)
    ]
    return sorted(result, key=lambda it: it.get("created_at", ""), reverse=True)


def find_by_sha256(sha: str) -> list[dict[str, Any]]:
    return [it for it in load_items() if it.get("raw", {}).get("sha256") == sha]


def iter_indexable_items() -> list[dict[str, Any]]:
    """未来第 6 段(向量化)的**唯一消费入口**:已批准且未入索引/标记过期。"""
    return [
        it for it in query_items(review_status=REVIEW_APPROVED)
        if it.get("index_status") in (INDEX_NOT_INDEXED, INDEX_STALE)
    ]


# ============================================================
# items.jsonl 写
# ============================================================

def _rewrite_items(items: list[dict[str, Any]]) -> None:
    payload = "".join(
        json.dumps(it, ensure_ascii=False) + "\n" for it in items
    )
    _atomic_write(items_path(), payload)


def build_pending_item(
    *,
    source_id: str,
    channel: str,
    snapshot: dict[str, Any],
    raw_rel_path: str,
    sha: str,
    size_bytes: int,
    extract: dict[str, Any],
    review_defaults: dict[str, Any] | None,
    submitted_by: str,
) -> dict[str, Any]:
    """构造一条 pending item 的完整记录(schema 见 README / 规划文档 §5)。"""
    if channel not in CHANNELS:
        raise ValueError(f"未知采集通道:{channel}")
    defaults = review_defaults or {}
    ts = now_iso()
    return {
        "schema_version": SCHEMA_VERSION,
        "item_id": new_item_id(),
        "source_id": source_id,
        "channel": channel,
        "created_at": ts,
        "updated_at": ts,
        "source_snapshot": snapshot,
        "raw": {
            "path": raw_rel_path,
            "size_bytes": size_bytes,
            "sha256": sha,
        },
        "extract": {
            "kind": extract.get("kind", "other"),
            "title": extract.get("title", ""),
            "text_preview": extract.get("text_preview", ""),
        },
        "review": {
            "review_status": REVIEW_PENDING,
            "submitted_at": ts,
            "reviewed_by": None,
            "reviewed_at": None,
            "summary": "",
            "domain": defaults.get("domain"),
            "authority_tier": defaults.get("authority_tier"),
            "license": defaults.get("license"),
            "attribution": defaults.get("attribution", ""),
            "language": defaults.get("language", "zh"),
            "condition": defaults.get("condition", ""),
            "edition": defaults.get("edition", ""),
            "chunk_type": defaults.get("chunk_type", "guideline_section"),
            "reject_reason": None,
            "note": "",
        },
        "index_status": INDEX_NOT_INDEXED,
        "indexed_at": None,
        "submitted_by": submitted_by,
    }


def insert_item(item: dict[str, Any]) -> dict[str, Any]:
    """插入新 item;同 sha256 已存在则抛 :class:`DuplicateItemError`(先查后写持锁)。"""
    with _lock_for_root():
        items = load_items()
        sha = item.get("raw", {}).get("sha256")
        existing = next((it for it in items if it.get("raw", {}).get("sha256") == sha), None)
        if existing is not None:
            raise DuplicateItemError(
                sha256=sha,
                existing_item_id=existing["item_id"],
                review_status=existing.get("review", {}).get("review_status", "?"),
            )
        _ensure_dirs()
        items.append(item)
        _rewrite_items(items)
    return item


def _update_item(item_id: str, mutator) -> dict[str, Any]:
    """持锁读-改-写一条 item;``mutator(item)`` 原地修改并返回即可。"""
    with _lock_for_root():
        items = load_items()
        target = next((it for it in items if it.get("item_id") == item_id), None)
        if target is None:
            raise ItemNotFoundError(item_id)
        mutator(target)
        target["updated_at"] = now_iso()
        _ensure_dirs()
        _rewrite_items(items)
        return target


def approve_item(item_id: str, *, reviewer: str, fields: dict[str, Any]) -> dict[str, Any]:
    """pending → approved。字段闭集/必填等**业务校验在 curation 层做完**再传进来。

    从未入索引的新条目批准后固定为 not_indexed;若历史上入过索引(重新批准),
    则进入 stale,由第 6 段重建。
    """

    def _apply(it: dict[str, Any]) -> None:
        review = it["review"]
        if review["review_status"] != REVIEW_PENDING:
            raise InvalidStateError(
                f"条目当前状态为 {review['review_status']},只有 pending 可以批准"
            )
        review.update({
            "review_status": REVIEW_APPROVED,
            "reviewed_by": reviewer,
            "reviewed_at": now_iso(),
            "reject_reason": None,
            **fields,
        })
        # 曾经入过索引(indexed_at 有值,含"已索引→reopen→再批准"路径)就置
        # stale:旧向量需在下次 index 时先删后建;从未入过索引的才是 not_indexed。
        it["index_status"] = (
            INDEX_STALE
            if it.get("index_status") == INDEX_INDEXED or it.get("indexed_at")
            else INDEX_NOT_INDEXED
        )

    return _update_item(item_id, _apply)


def reject_item(item_id: str, *, reviewer: str, reason: str) -> dict[str, Any]:
    """pending → rejected,理由必填。"""

    def _apply(it: dict[str, Any]) -> None:
        review = it["review"]
        if review["review_status"] != REVIEW_PENDING:
            raise InvalidStateError(
                f"条目当前状态为 {review['review_status']},只有 pending 可以拒绝"
            )
        review.update({
            "review_status": REVIEW_REJECTED,
            "reviewed_by": reviewer,
            "reviewed_at": now_iso(),
            "reject_reason": reason,
        })

    return _update_item(item_id, _apply)


def reopen_item(item_id: str) -> dict[str, Any]:
    """approved/rejected → pending(误批/误拒纠正)。

    若该条目已入过向量索引,回退时置 stale(第 6 段据此下架旧向量)。
    """

    def _apply(it: dict[str, Any]) -> None:
        review = it["review"]
        if review["review_status"] == REVIEW_PENDING:
            raise InvalidStateError("条目已经是 pending,无需还原")
        review.update({
            "review_status": REVIEW_PENDING,
            "reviewed_by": None,
            "reviewed_at": None,
            "reject_reason": None,
        })
        if it.get("index_status") == INDEX_INDEXED:
            it["index_status"] = INDEX_STALE

    return _update_item(item_id, _apply)


def mark_indexed(item_id: str, indexed_at: str | None = None) -> dict[str, Any]:
    """供未来第 6 段调用:approved → indexed。"""

    def _apply(it: dict[str, Any]) -> None:
        if it["review"]["review_status"] != REVIEW_APPROVED:
            raise InvalidStateError("只有 approved 条目可以标记 indexed")
        it["index_status"] = INDEX_INDEXED
        it["indexed_at"] = indexed_at or now_iso()

    return _update_item(item_id, _apply)


def mark_stale_for_source(source_id: str, *, exclude_item_id: str | None = None) -> int:
    """预留:同源新版本批准后,把该源已入索引的旧条目批量置 stale。返回受影响条数。"""
    with _lock_for_root():
        items = load_items()
        affected = 0
        for it in items:
            if (
                it.get("source_id") == source_id
                and it.get("item_id") != exclude_item_id
                and it.get("index_status") == INDEX_INDEXED
            ):
                it["index_status"] = INDEX_STALE
                it["updated_at"] = now_iso()
                affected += 1
        if affected:
            _ensure_dirs()
            _rewrite_items(items)
    return affected


# ============================================================
# raw 原件
# ============================================================

# 文件名白名单:字母数字/下划线/点/连字符/中文;其余字符一律抹掉
_UNSAFE_FILENAME = re.compile(r"[^\w.\-一-龥]", re.UNICODE)


def _safe_filename(filename: str) -> str:
    """防目录穿越:只取 basename → 白名单字符 → 空则 artifact.bin。"""
    name = Path(str(filename).replace("\\", "/")).name  # 先剥掉任何路径部分
    name = _UNSAFE_FILENAME.sub("_", name).strip("._")
    if not name or name in {".", ".."}:
        name = "artifact.bin"
    return name[:120]


def save_raw(channel: str, filename: str, content: bytes, item_id: str) -> str:
    """落盘原始件,返回相对根目录的 posix 路径(存进 item.raw.path)。"""
    if channel not in CHANNELS:
        raise ValueError(f"未知采集通道:{channel}")
    now = datetime.now().astimezone()
    safe = _safe_filename(filename)
    prefixed = f"{item_id}__{safe}"
    rel = Path("raw") / channel / f"{now.year:04d}" / f"{now.month:02d}" / prefixed
    abs_path = _root() / rel
    _atomic_write(abs_path, content)
    return rel.as_posix()


def raw_abs_path(item: dict[str, Any]) -> Path:
    return _root() / item["raw"]["path"]


def read_raw(item: dict[str, Any]) -> bytes:
    return raw_abs_path(item).read_bytes()


# ============================================================
# sources.manifest.json(源注册表 + 默认值记忆)
# ============================================================

def _empty_manifest() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "updated_at": None, "sources": {}}


def load_manifest() -> dict[str, Any]:
    """读 manifest;文件不存在返回空骨架(**不创建文件**),损坏也回退空骨架。"""
    path = manifest_path()
    if not path.exists():
        return _empty_manifest()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        logger.warning("sources.manifest.json 损坏,按空清单处理")
        return _empty_manifest()
    data.setdefault("sources", {})
    return data


def list_sources(active_only: bool = True) -> list[dict[str, Any]]:
    sources = list(load_manifest()["sources"].values())
    if active_only:
        sources = [s for s in sources if s.get("status", "active") == "active"]
    return sorted(sources, key=lambda s: s.get("last_seen_at", ""), reverse=True)


def get_source(source_id: str) -> dict[str, Any] | None:
    return load_manifest()["sources"].get(source_id)


_SOURCE_DEFAULT_KEYS = {
    "domain", "authority_tier", "license", "attribution",
    "language", "condition", "edition", "chunk_type",
}


def _save_manifest(manifest: dict[str, Any]) -> None:
    manifest["updated_at"] = now_iso()
    _atomic_write(
        manifest_path(),
        json.dumps(manifest, ensure_ascii=False, indent=2),
    )


def register_or_touch_source(
    source_id: str,
    *,
    channel: str,
    url: str | None = None,
    origin_url: str | None = None,
    actor: str,
    defaults: dict[str, Any] | None = None,
    last_item_id: str | None = None,
    last_sha256: str | None = None,
) -> dict[str, Any]:
    """注册新源或刷新已有源的"最近出现"信息;defaults 只合并非空值,不覆盖旧记忆。"""
    with _lock_for_root():
        manifest = load_manifest()
        sources = manifest["sources"]
        ts = now_iso()
        entry = sources.get(source_id)
        if entry is None:
            entry = {
                "source_id": source_id,
                "channel": channel,
                "url": url or "",
                "origin_url": origin_url or "",
                "registered_by": actor,
                "first_registered_at": ts,
                "last_seen_at": ts,
                "defaults": {},
                "last_item_id": None,
                "last_sha256": None,
                "fetch_count": 0,
                "status": "active",
                "revoked_at": None,
                "revoke_reason": None,
            }
            sources[source_id] = entry
        entry["last_seen_at"] = ts
        entry["fetch_count"] = int(entry.get("fetch_count", 0)) + 1
        if url:
            entry["url"] = url
        if origin_url:
            entry["origin_url"] = origin_url
        if last_item_id:
            entry["last_item_id"] = last_item_id
        if last_sha256:
            entry["last_sha256"] = last_sha256
        if defaults:
            entry.setdefault("defaults", {})
            _merge_defaults(entry["defaults"], defaults)
        _ensure_dirs()
        _save_manifest(manifest)
        return entry


def remember_source_defaults(source_id: str, **defaults: Any) -> None:
    """批准时回写该源的默认值(下次同源新条目的审批表单自动带出)。"""
    clean = {k: v for k, v in defaults.items() if k in _SOURCE_DEFAULT_KEYS}
    if not clean:
        return
    with _lock_for_root():
        manifest = load_manifest()
        entry = manifest["sources"].get(source_id)
        if entry is None:
            logger.warning("remember_defaults: 源未注册:%s", source_id)
            return
        _merge_defaults(entry.setdefault("defaults", {}), clean)
        _ensure_dirs()
        _save_manifest(manifest)


def _merge_defaults(old: dict[str, Any], new: dict[str, Any]) -> None:
    """只更新显式传入且"非空"的值,不用空值覆盖历史记忆。"""
    for key, value in new.items():
        if key not in _SOURCE_DEFAULT_KEYS:
            continue
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        old[key] = value
