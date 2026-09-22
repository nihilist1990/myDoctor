"""store.py:JSONL/manifest/raw 的状态机、去重、原子写、并发与目录隔离。"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from tools.knowledge_curation import config, store
from tools.knowledge_curation.models import (
    CHANNEL_MANUAL,
    DuplicateItemError,
    INDEX_INDEXED,
    INDEX_NOT_INDEXED,
    INDEX_STALE,
    InvalidStateError,
    REVIEW_APPROVED,
    REVIEW_PENDING,
    REVIEW_REJECTED,
)


def _make_item(content: bytes = b"x", *, source_id="src_a", channel="http",
               defaults=None) -> dict:
    item = store.build_pending_item(
        source_id=source_id,
        channel=channel,
        snapshot={"final_url": "https://example.com/a", "filename": "a.html"},
        raw_rel_path="raw/http/a.html",
        sha=store.sha256_hex(content),
        size_bytes=len(content),
        extract={"kind": "html", "title": "T", "text_preview": "P"},
        review_defaults=defaults,
        submitted_by="tester",
    )
    return item


class TestEmptyStore:
    def test_reads_without_creating_anything(self, isolated_root: Path):
        assert store.load_items() == []
        assert store.load_manifest()["sources"] == {}
        assert store.list_sources() == []
        # 空库读取不允许在磁盘上建目录(UI/未来后台加载时零副作用)
        assert not isolated_root.exists()

    def test_get_missing_item(self, isolated_root: Path):
        assert store.get_item("item_nope") is None
        with pytest.raises(store.ItemNotFoundError):
            store.require_item("item_nope")


class TestItemLifecycle:
    def test_insert_and_query(self, isolated_root: Path):
        item = _make_item(b"hello")
        store.insert_item(item)
        loaded = store.require_item(item["item_id"])
        assert loaded["source_id"] == "src_a"
        assert loaded["review"]["review_status"] == REVIEW_PENDING
        assert loaded["index_status"] == INDEX_NOT_INDEXED
        assert store.query_items(review_status=REVIEW_PENDING) == [loaded]
        assert store.query_items(review_status=REVIEW_APPROVED) == []
        assert store.find_by_sha256(store.sha256_hex(b"hello")) == [loaded]

    def test_duplicate_sha_rejected(self, isolated_root: Path):
        store.insert_item(_make_item(b"same"))
        with pytest.raises(DuplicateItemError) as exc:
            store.insert_item(_make_item(b"same"))
        assert exc.value.review_status == REVIEW_PENDING

    def test_approve_reject_flow(self, isolated_root: Path):
        item = _make_item(b"a")
        store.insert_item(item)
        approved = store.approve_item(
            item["item_id"], reviewer="boss",
            fields={"summary": "s" * 20, "domain": "nutrition",
                    "authority_tier": "A", "license": "public_domain",
                    "attribution": "USDA", "chunk_type": "guideline_section"},
        )
        assert approved["review"]["review_status"] == REVIEW_APPROVED
        assert approved["review"]["reviewed_by"] == "boss"
        assert approved["index_status"] == INDEX_NOT_INDEXED
        with pytest.raises(InvalidStateError):
            store.approve_item(item["item_id"], reviewer="x", fields={})

    def test_reject_requires_pending(self, isolated_root: Path):
        item = _make_item(b"b")
        store.insert_item(item)
        rejected = store.reject_item(item["item_id"], reviewer="boss", reason="非权威")
        assert rejected["review"]["review_status"] == REVIEW_REJECTED
        assert rejected["review"]["reject_reason"] == "非权威"
        with pytest.raises(InvalidStateError):
            store.reject_item(item["item_id"], reviewer="x", reason="再拒一次")

    def test_reopen_indexed_becomes_stale(self, isolated_root: Path):
        item = _make_item(b"c")
        store.insert_item(item)
        store.approve_item(item["item_id"], reviewer="boss",
                           fields={"summary": "s" * 20, "domain": "general",
                                   "authority_tier": "A", "license": "public_domain",
                                   "attribution": "X", "chunk_type": "markdown_section"})
        store.mark_indexed(item["item_id"])
        assert store.require_item(item["item_id"])["index_status"] == INDEX_INDEXED
        reopened = store.reopen_item(item["item_id"])
        assert reopened["review"]["review_status"] == REVIEW_PENDING
        assert reopened["index_status"] == INDEX_STALE

    def test_reopen_rejected_then_approve(self, isolated_root: Path):
        item = _make_item(b"d")
        store.insert_item(item)
        store.reject_item(item["item_id"], reviewer="boss", reason="r")
        store.reopen_item(item["item_id"])
        assert store.require_item(item["item_id"])["review"]["review_status"] == REVIEW_PENDING

    def test_iter_indexable_filters(self, isolated_root: Path):
        fresh = _make_item(b"f")
        rejected = _make_item(b"g")
        indexed = _make_item(b"h")
        store.insert_item(fresh)
        store.insert_item(rejected)
        store.insert_item(indexed)
        fields = {"summary": "s" * 20, "domain": "general", "authority_tier": "A",
                  "license": "public_domain", "attribution": "X",
                  "chunk_type": "markdown_section"}
        store.approve_item(fresh["item_id"], reviewer="b", fields=fields)
        store.reject_item(rejected["item_id"], reviewer="b", reason="x")
        store.approve_item(indexed["item_id"], reviewer="b", fields=fields)
        store.mark_indexed(indexed["item_id"])

        indexable_ids = {it["item_id"] for it in store.iter_indexable_items()}
        assert fresh["item_id"] in indexable_ids
        assert indexed["item_id"] not in indexable_ids
        assert rejected["item_id"] not in indexable_ids


class TestRawFiles:
    def test_save_and_read_roundtrip(self, isolated_root: Path):
        item = _make_item(b"raw-bytes")
        rel = store.save_raw(CHANNEL_MANUAL, "guide.pdf", b"raw-bytes", item["item_id"])
        assert rel.startswith("raw/manual/")
        assert item["item_id"] in rel
        assert rel.endswith(".pdf")
        item["raw"]["path"] = rel
        assert store.read_raw(item) == b"raw-bytes"
        assert (config.root_dir() / rel).exists()

    @pytest.mark.parametrize("evil", [
        "../../../etc/passwd",
        "..\\..\\Windows\\system32\\x.pdf",
        "/absolute/path/x.pdf",
        "a/b/c.txt",
    ])
    def test_filename_traversal_sanitized(self, isolated_root: Path, evil):
        rel = store.save_raw(CHANNEL_MANUAL, evil, b"x", "item_123")
        abs_path = (config.root_dir() / rel).resolve()
        assert (config.root_dir()).resolve() in abs_path.parents
        assert ".." not in Path(rel).parts

    def test_garbage_filename_fallback(self, isolated_root: Path):
        rel = store.save_raw(CHANNEL_MANUAL, "///", b"x", "item_1")
        assert rel.endswith("artifact.bin")


class TestManifest:
    def test_register_and_remember_defaults(self, isolated_root: Path):
        store.register_or_touch_source(
            "src_a", channel="http", url="https://example.com", actor="tester",
            defaults={"domain": "nutrition", "tier_junk": "ignored",
                      "authority_tier": "B"},
        )
        src = store.get_source("src_a")
        assert src["defaults"] == {"domain": "nutrition", "authority_tier": "B"}
        assert src["fetch_count"] == 1

        # 空值不能覆盖旧记忆
        store.remember_source_defaults("src_a", domain="", license="government_public_cite")
        src = store.get_source("src_a")
        assert src["defaults"]["domain"] == "nutrition"
        assert src["defaults"]["license"] == "government_public_cite"

        # 再次出现:计数 +1,last_seen 更新
        store.register_or_touch_source("src_a", channel="http", actor="tester")
        assert store.get_source("src_a")["fetch_count"] == 2


class TestPersistence:
    def test_jsonl_each_line_valid_json(self, isolated_root: Path):
        store.insert_item(_make_item(b"1"))
        store.insert_item(_make_item(b"2"))
        lines = store.items_path().read_text(encoding="utf-8").strip().splitlines()
        assert len(lines) == 2
        for line in lines:
            assert json.loads(line)["schema_version"] == 1

    def test_corrupt_line_skipped_not_fatal(self, isolated_root: Path):
        good = _make_item(b"ok")
        store.insert_item(good)
        with store.items_path().open("a", encoding="utf-8") as f:
            f.write("{这是坏 JSON\n")
        items = store.load_items()
        assert [it["item_id"] for it in items] == [good["item_id"]]

    def test_no_tmp_left_behind(self, isolated_root: Path):
        store.insert_item(_make_item(b"z"))
        leftovers = list(store._staging_dir().glob("*.tmp"))
        assert leftovers == []

    def test_concurrent_inserts(self, isolated_root: Path):
        def worker(start: int):
            for i in range(start, start + 10):
                content = f"content-{i}".encode()
                store.insert_item(_make_item(content))

        threads = [threading.Thread(target=worker, args=(i * 10,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(store.load_items()) == 100
