"""curation 编排层:入队/去重/手工通道/审批合规校验/浏览器占位。"""

from __future__ import annotations

from pathlib import Path

import pytest

from tools.knowledge_curation import config, curation, store
from tools.knowledge_curation.models import (
    REVIEW_APPROVED,
    REVIEW_PENDING,
    REVIEW_REJECTED,
    ReviewValidationError,
)

APPROVE_FIELDS = {
    "summary": "这是一份关于健康饮食的权威指南正文,覆盖膳食结构建议。",
    "domain": "nutrition",
    "authority_tier": "A",
    "license": "public_domain",
    "attribution": "WHO",
    "chunk_type": "guideline_section",
}


class TestSourceId:
    def test_derive(self):
        assert curation.derive_source_id("https://www.who.int/x/y?a=1") == "who_int"
        assert curation.derive_source_id("https://nhc.gov.cn/a") == "nhc_gov_cn"
        assert curation.derive_source_id("not-a-url") == "manual_imports"


class TestIngestUrl:
    def test_happy_path(self, isolated_root: Path, make_server):
        base_url, _ = make_server("allow")
        result = curation.ingest_url(
            f"{base_url}/page.html", actor="tester",
            source_defaults={"domain": "nutrition"},
        )
        assert result["ok"] is True
        item = result["item"]
        assert item["review"]["review_status"] == REVIEW_PENDING
        assert item["channel"] == "http"
        assert item["source_snapshot"]["final_url"].endswith("/page.html")
        assert item["extract"]["kind"] == "html"
        assert item["extract"]["title"] == "测试页面 Healthy Diet"
        # raw 原件真实落盘且内容一致
        assert store.read_raw(item)
        assert (config.root_dir() / item["raw"]["path"]).exists()
        # 源已注册,默认值带入
        src = store.get_source(item["source_id"])
        assert src is not None
        assert src["defaults"]["domain"] == "nutrition"

    def test_blocked_leaves_no_trace(self, isolated_root: Path, make_server):
        base_url, _ = make_server("allow")
        result = curation.ingest_url(f"{base_url}/waf", actor="tester")
        assert result["ok"] is False
        assert result["status"] == "blocked"
        assert store.load_items() == []
        # raw 目录都不该被创建
        assert not (config.root_dir() / "raw").exists()

    def test_robots_disallowed(self, isolated_root: Path, make_server):
        base_url, _ = make_server("deny_private")
        result = curation.ingest_url(f"{base_url}/private/x.html", actor="tester")
        assert result["ok"] is False
        assert result["status"] == "robots_disallowed"
        assert store.load_items() == []

    def test_duplicate_content(self, isolated_root: Path, make_server):
        base_url, _ = make_server("allow")
        first = curation.ingest_url(f"{base_url}/page.html", actor="tester")
        assert first["ok"]
        second = curation.ingest_url(f"{base_url}/page.html", actor="tester")
        assert second["ok"] is False
        assert second["status"] == "duplicate"
        assert second["existing_item_id"] == first["item"]["item_id"]
        assert len(store.load_items()) == 1

    def test_browser_channel_is_cua_guidance(self, isolated_root: Path):
        """fetch --browser 不走进程内抓取,只返回 CUA 沙箱操作指引。"""
        result = curation.ingest_url(
            "https://example.com/a", actor="tester", channel="browser",
        )
        assert result["ok"] is False
        assert result["status"] == "error"
        assert "--channel browser" in result["message"]
        assert "CUA" in result["message"]
        assert "playwright" not in result["message"].lower()
        assert store.load_items() == []


class TestIngestFile:
    def test_manual_pdf(self, isolated_root: Path, tmp_path: Path):
        pdf = tmp_path / "guide.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        result = curation.ingest_file(
            pdf, actor="tester", origin_url="https://www.nhc.gov.cn/x.shtml",
        )
        assert result["ok"]
        item = result["item"]
        assert item["channel"] == "manual"
        assert item["source_snapshot"]["origin_url"] == "https://www.nhc.gov.cn/x.shtml"
        assert item["extract"]["kind"] == "pdf"
        assert item["raw"]["path"].startswith("raw/manual/")

    def test_browser_channel_pdf(self, isolated_root: Path, tmp_path: Path):
        """CUA 沙箱下载的 PDF 用 import --channel browser 登记,落到 raw/browser/。"""
        pdf = tmp_path / "guide.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        result = curation.ingest_file(
            pdf,
            actor="cua",
            origin_url="https://www.nhc.gov.cn/x.shtml",
            channel="browser",
        )
        assert result["ok"], result
        item = result["item"]
        assert item["channel"] == "browser"
        assert item["raw"]["path"].startswith("raw/browser/")
        assert item["source_snapshot"]["origin_url"] == "https://www.nhc.gov.cn/x.shtml"

    def test_browser_channel_requires_origin(self, isolated_root: Path, tmp_path: Path):
        pdf = tmp_path / "guide.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        result = curation.ingest_file(pdf, actor="cua", channel="browser")
        assert result["ok"] is False
        assert result["status"] == "error"
        assert "--origin" in result["message"]
        assert store.load_items() == []

    def test_unknown_channel_rejected(self, isolated_root: Path, tmp_path: Path):
        pdf = tmp_path / "guide.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        result = curation.ingest_file(
            pdf, actor="t", origin_url="https://x.gov", channel="http",
        )
        assert result["ok"] is False
        assert store.load_items() == []

    def test_missing_file(self, isolated_root: Path):
        result = curation.ingest_file("nope.bin", actor="tester")
        assert result["ok"] is False
        assert result["status"] == "error"

    def test_oversize_rejected(self, isolated_root: Path, tmp_path: Path, monkeypatch):
        monkeypatch.setattr(config, "fetch_max_bytes", lambda: 10)
        big = tmp_path / "big.bin"
        big.write_bytes(b"x" * 100)
        result = curation.ingest_file(big, actor="tester")
        assert result["ok"] is False
        assert result["status"] == "too_large"
        assert store.load_items() == []


class TestApproval:
    def test_approve_happy_and_remember_defaults(self, isolated_root: Path, make_server):
        base_url, _ = make_server("allow")
        item = curation.ingest_url(f"{base_url}/page.html", actor="tester")["item"]
        updated = curation.approve(item["item_id"], actor="boss", fields=APPROVE_FIELDS)
        assert updated["review"]["review_status"] == REVIEW_APPROVED
        assert updated["review"]["reviewed_by"] == "boss"
        assert updated["index_status"] == "not_indexed"
        # 默认值回写 manifest,同源下一条自动带出
        assert store.get_source(item["source_id"])["defaults"]["domain"] == "nutrition"
        assert {it["item_id"] for it in curation.iter_indexable_items()} == {item["item_id"]}

    def test_summary_too_short(self, isolated_root: Path, make_server):
        base_url, _ = make_server("allow")
        item = curation.ingest_url(f"{base_url}/page.html", actor="tester")["item"]
        with pytest.raises(ReviewValidationError, match="摘要"):
            curation.approve(item["item_id"], actor="boss",
                             fields={**APPROVE_FIELDS, "summary": "太短"})

    def test_b_tier_requires_url(self, isolated_root: Path, tmp_path: Path):
        pdf = tmp_path / "guide.pdf"
        pdf.write_bytes(b"%PDF-")
        item = curation.ingest_file(pdf, actor="tester")["item"]  # 无 origin
        with pytest.raises(ReviewValidationError, match="出处链接"):
            curation.approve(item["item_id"], actor="boss", fields={
                **APPROVE_FIELDS, "authority_tier": "B",
                "license": "government_public_cite",
            })

    def test_c_tier_only_manual_excerpt(self, isolated_root: Path, make_server, tmp_path):
        # C 级走 http 通道 → 拒
        base_url, _ = make_server("allow")
        item = curation.ingest_url(f"{base_url}/page.html", actor="tester")["item"]
        with pytest.raises(ReviewValidationError, match="手工摘录"):
            curation.approve(item["item_id"], actor="boss", fields={
                **APPROVE_FIELDS, "authority_tier": "C",
                "license": "copyright_manual_excerpt",
            })

        # C 级 + 手工通道 + 正确许可 → 通过,且必须带 origin 之外的署名
        pdf = tmp_path / "book_excerpt.txt"
        pdf.write_text("摘录正文", encoding="utf-8")
        manual = curation.ingest_file(pdf, actor="tester")["item"]
        updated = curation.approve(manual["item_id"], actor="boss", fields={
            **APPROVE_FIELDS, "authority_tier": "C",
            "license": "copyright_manual_excerpt",
            "attribution": "《某书》第2版,页码12,个人学习摘录",
        })
        assert updated["review"]["review_status"] == REVIEW_APPROVED

    def test_reject_and_reopen(self, isolated_root: Path, make_server):
        base_url, _ = make_server("allow")
        item = curation.ingest_url(f"{base_url}/page.html", actor="tester")["item"]
        with pytest.raises(ReviewValidationError):
            curation.reject(item["item_id"], actor="boss", reason="   ")
        curation.reject(item["item_id"], actor="boss", reason="非权威来源")
        assert store.require_item(item["item_id"])["review"]["review_status"] == REVIEW_REJECTED
        curation.reopen(item["item_id"])
        assert store.require_item(item["item_id"])["review"]["review_status"] == REVIEW_PENDING
