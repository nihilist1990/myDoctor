"""browser_pipeline 离线测试:校验/信封/生命周期/入库联动/模板(~20 组)。

ps1 不进 pytest;所有进程边界 monkeypatch,browser_pipeline 纯标准库可全离线。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.knowledge_curation import browser_pipeline as bp


# ============================================================
# 任务构造小工具
# ============================================================

def _task(*steps, **kw) -> dict:
    t = {"schema_version": 1, "task": "t", "steps": list(steps)}
    t.update(kw)
    return t


def _discover_step(**kw) -> dict:
    s = {
        "op": "discover",
        "searches": [{"kw": "食养指南"}],
        "candidate_patterns": [r"nhc\.gov\.cn"],
    }
    s.update(kw)
    return s


def _download_item(name="a.pdf", url="https://x.example/files/a.pdf",
                   page="https://x.example/notice.shtml", selected=None) -> dict:
    it = {"url": url, "name": name, "page": page, "via": "blob"}
    if selected is not None:
        it["selected"] = selected
    return it


# ============================================================
# schema 校验
# ============================================================

def test_valid_discover_task():
    errors, warnings = bp.validate_task(_task({"op": "launch"}, _discover_step()))
    assert errors == []


def test_bad_schema_version():
    t = _task({"op": "launch"})
    t["schema_version"] = 2
    errors, _ = bp.validate_task(t)
    assert any("schema_version" in e for e in errors)


def test_unknown_op():
    errors, _ = bp.validate_task(_task({"op": "launch"}, {"op": "hack"}))
    assert any("未知 op" in e for e in errors)


def test_navigate_bad_url():
    errors, _ = bp.validate_task(_task({"op": "launch"}, {"op": "navigate", "url": "ftp://x"}))
    assert any("navigate.url" in e for e in errors)


def test_wait_needs_ms_or_selector():
    errors, _ = bp.validate_task(_task({"op": "launch"}, {"op": "wait"}))
    assert any("wait 至少给" in e for e in errors)


def test_wait_ms_negative():
    errors, _ = bp.validate_task(_task({"op": "launch"}, {"op": "wait", "ms": -1}))
    assert any("wait.ms" in e for e in errors)


def test_eval_missing_expr():
    errors, _ = bp.validate_task(_task({"op": "launch"}, {"op": "eval"}))
    assert any("eval.expr" in e for e in errors)


def test_extract_bad_what():
    errors, _ = bp.validate_task(_task({"op": "launch"}, {"op": "extract", "what": "nope"}))
    assert any("extract.what" in e for e in errors)


def test_download_single_missing_url():
    errors, _ = bp.validate_task(
        _task({"op": "launch"}, {"op": "download", "name": "a.pdf"})
    )
    assert any("url 缺失" in e for e in errors)


def test_download_items_empty():
    errors, _ = bp.validate_task(
        _task({"op": "launch"}, {"op": "download", "items": []})
    )
    assert any("items 必须是非空数组" in e for e in errors)


def test_download_nothing_selected():
    errors, _ = bp.validate_task(_task(
        {"op": "launch"},
        {"op": "download", "items": [_download_item(selected=False)]},
    ))
    assert any("nothing_selected" in e for e in errors)


def test_blob_requires_page():
    errors, _ = bp.validate_task(_task(
        {"op": "launch"},
        {"op": "download", "items": [{
            "selected": True, "url": "https://x.example/a.pdf",
            "name": "a.pdf", "via": "blob",
        }]},
    ))
    assert any("blob 下载必须给同源 page" in e for e in errors)


@pytest.mark.parametrize("bad", ["../evil.pdf", "a/b.pdf", r"a\b.pdf", "CON.pdf"])
def test_validate_name_rejects(bad):
    assert bp.validate_name(bad) is not None


@pytest.mark.parametrize("good", ["普通文件（2024）.pdf", "a-b_c.x.pdf", "文件名.2024.pdf"])
def test_validate_name_allows(good):
    assert bp.validate_name(good) is None


def test_name_traversal_in_items():
    errors, _ = bp.validate_task(_task(
        {"op": "launch"},
        {"op": "download", "items": [{
            "selected": True, "url": "https://x.example/a.pdf",
            "name": "..\\evil.pdf", "page": "https://x.example/n.shtml",
        }]},
    ))
    assert any("不允许路径分隔符" in e for e in errors)


def test_discover_missing_searches():
    errors, _ = bp.validate_task(
        _task({"op": "launch"}, _discover_step(searches=[]))
    )
    assert any("searches 必须是非空数组" in e for e in errors)


def test_discover_bad_regex():
    errors, _ = bp.validate_task(
        _task({"op": "launch"}, _discover_step(candidate_patterns=["[unclosed"]))
    )
    assert any("正则非法" in e for e in errors)


def test_low_delay_warning():
    errors, warnings = bp.validate_task(
        _task({"op": "launch"}, _discover_step(page_delay_ms=500))
    )
    assert errors == []
    assert any("低于 2000" in w for w in warnings)


def test_import_requires_origin():
    # 单件 blob 下载:page 缺失且无顶层 origin → import 联动报错
    errors, _ = bp.validate_task(
        _task({"op": "launch"}, {"op": "download", "items": [{
            "selected": True, "url": "https://x.example/a.pdf",
            "name": "a.pdf", "page": "https://x.example/n.shtml",
            "origin": None,
        }]}),
        import_after_download=True,
    )
    # page 本身可作 origin,先模拟 origin 被剥掉的场景:
    assert errors == []
    errors2, _ = bp.validate_task(
        _task({"op": "launch"}, {"op": "download", "items": [{
            "selected": True, "url": "https://x.example/a.pdf",
            "name": "a.pdf",
        }]}),
        import_after_download=True,
    )
    assert any("需要 origin" in e for e in errors2)


# ============================================================
# 任务加载
# ============================================================

def test_load_task_bom_and_chinese(tmp_path: Path):
    p = tmp_path / "t.json"
    p.write_bytes("﻿".encode("utf-8") + json.dumps(
        _task({"op": "launch"}), ensure_ascii=False
    ).encode("utf-8"))  # 首字符是 U+FEFF
    t = bp.load_task(p)
    assert t["schema_version"] == 1


def test_load_task_bad_json(tmp_path: Path):
    p = tmp_path / "t.json"
    p.write_text("{oops", encoding="utf-8")
    with pytest.raises(ValueError):
        bp.load_task(p)


# ============================================================
# 信封摘要
# ============================================================

def _envelope(*steps, ok=True) -> dict:
    return {"schema_version": 1, "run_id": "r", "ok": ok, "steps": list(steps)}


def test_summarize_fatal_step():
    env = _envelope(
        {"index": 0, "op": "launch", "ok": True},
        {"index": 1, "op": "eval", "ok": False,
         "error": {"code": "js_error", "message": "boom"},
         "screenshot": "errors/r-step1-eval.png"},
        ok=False,
    )
    s = bp.summarize_result(env)
    assert s["failed_steps"][0]["error"] == "js_error"
    assert s["screenshots"] == ["errors/r-step1-eval.png"]


def test_summarize_discover_and_download():
    env = _envelope(
        {"index": 0, "op": "launch", "ok": True},
        {"index": 1, "op": "discover", "ok": True, "data": {"counts": {"attachments": 2}}},
        {"index": 2, "op": "download", "ok": True,
         "data": {"attempted": 2, "succeeded": 2, "failed": 0, "skipped": 0}},
    )
    s = bp.summarize_result(env)
    assert s["discover"]["counts"]["attachments"] == 2
    assert s["download"]["succeeded"] == 2


# ============================================================
# origin 解析 / 模板
# ============================================================

def test_resolve_item_origin_order():
    assert bp.resolve_item_origin(
        {"origin": "https://a"}, {"origin": "https://b"}, {"origin": "https://c"}
    ) == "https://a"
    assert bp.resolve_item_origin(
        {}, {"origin": "https://b"}, {"origin": "https://c"}
    ) == "https://b"
    assert bp.resolve_item_origin(
        {}, {}, {"origin": "https://c"}
    ) == "https://c"


def test_resolve_origin_falls_back_to_page_and_map():
    assert bp.resolve_item_origin(
        {"page": "https://x.example/n.shtml"}, {}, {}
    ) == "https://x.example/n.shtml"
    assert bp.resolve_item_origin(
        {"url": "https://x.example/a.pdf"}, {}, {},
        {"https://x.example/a.pdf": "https://x.example/n.shtml"},
    ) == "https://x.example/n.shtml"


def _discover_result() -> dict:
    return {
        "counts": {"links": 1, "pages": 1, "attachments": 2},
        "candidates": [{
            "page_url": "https://x.example/n1.shtml",
            "title": "通知一",
            "ok": True,
            "attachments": [
                {"url": "https://x.example/a.pdf", "name": "a.pdf",
                 "page_url": "https://x.example/n1.shtml"},
                {"url": "https://x.example/b.pdf", "name": "b.pdf",
                 "page_url": "https://x.example/n1.shtml"},
            ],
        }],
        "page_errors": [],
    }


def test_build_download_template():
    task = _task({"op": "launch"}, _discover_step(), source_id="src_x")
    tpl = bp.build_download_template(task, _discover_result())
    assert tpl["source_id"] == "src_x"
    items = tpl["steps"][1]["items"]
    assert len(items) == 2
    assert all(it["selected"] is False and it["via"] == "blob" for it in items)

    # 勾选一项后必须能通过校验
    items[0]["selected"] = True
    errors, _ = bp.validate_task(tpl)
    assert errors == []


def test_build_template_dedupes_attachments():
    disc = _discover_result()
    # 第二页重复 a.pdf,只新增 c.pdf
    disc["candidates"].append({
        "page_url": "https://x.example/n2.shtml", "title": "通知二", "ok": True,
        "attachments": [
            {"url": "https://x.example/a.pdf", "name": "a.pdf",
             "page_url": "https://x.example/n2.shtml"},
            {"url": "https://x.example/c.pdf", "name": "c.pdf",
             "page_url": "https://x.example/n2.shtml"},
        ],
    })
    tpl = bp.build_download_template(_task({"op": "launch"}), disc)
    names = sorted(it["name"] for it in tpl["steps"][1]["items"])
    assert names == ["a.pdf", "b.pdf", "c.pdf"]


# ============================================================
# 生命周期 / 顶层编排(monkeypatch 所有进程边界)
# ============================================================

@pytest.fixture
def fake_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """data dir 指到临时目录,记录各生命周期调用,默认 ready。"""
    monkeypatch.setenv("KNOWLEDGE_CUA_DATA_DIR", str(tmp_path))
    calls = {"start": 0, "stop": 0, "invoke": 0}
    state = {"state": "ready"}
    envelope_holder: dict = {}

    def _fake_start(*a, **k):
        calls["start"] += 1
        state["state"] = "ready"  # 真实启动完成后即 ready
    monkeypatch.setattr(bp, "start_sandbox", _fake_start)
    monkeypatch.setattr(bp, "stop_sandbox", lambda: (calls.__setitem__("stop", calls["stop"] + 1), "graceful")[1])
    monkeypatch.setattr(bp, "sandbox_state", lambda: state["state"])

    def _fake_invoke(staged, run_id, timeout):
        calls["invoke"] += 1
        env = envelope_holder.get("env")
        if env is not None:
            rdir = bp.data_dir() / "results"
            rdir.mkdir(parents=True, exist_ok=True)
            (rdir / f"{run_id}.json").write_text(
                json.dumps(env, ensure_ascii=False), encoding="utf-8"
            )
            return 0, f"RESULT {rdir}", ""
        return envelope_holder.get("rc", 1), "", envelope_holder.get("err", "boom")

    monkeypatch.setattr(bp, "invoke_cdp_run", _fake_invoke)
    return {"calls": calls, "state": state, "env": envelope_holder}


def _write_task(tmp_path: Path, task: dict) -> Path:
    p = tmp_path / "in.json"
    p.write_text(json.dumps(task, ensure_ascii=False), encoding="utf-8")
    return p


def test_run_stopped_without_start_exits1(tmp_path: Path, fake_env: dict):
    fake_env["state"]["state"] = "stopped"
    p = _write_task(tmp_path, _task({"op": "launch"}, _discover_step()))
    rc = bp.run_browser_task(p, actor="tester")
    assert rc == 1
    assert fake_env["calls"] == {"start": 0, "stop": 0, "invoke": 0}


def test_run_start_lifecycle(tmp_path: Path, fake_env: dict):
    fake_env["state"]["state"] = "stopped"
    fake_env["env"]["env"] = _envelope(
        {"index": 0, "op": "launch", "ok": True},
        {"index": 1, "op": "discover", "ok": True, "data": {
            "counts": {"links": 0, "pages": 0, "attachments": 0},
            "candidates": [], "page_errors": [],
        }},
    )
    p = _write_task(tmp_path, _task({"op": "launch"}, _discover_step()))
    rc = bp.run_browser_task(p, actor="tester", start=True)
    assert rc == 0
    assert fake_env["calls"]["start"] == 1
    # 本次启动且未 --keep → 结束自动关
    assert fake_env["calls"]["stop"] == 1


def test_run_start_keep(tmp_path: Path, fake_env: dict):
    fake_env["state"]["state"] = "stopped"
    fake_env["env"]["env"] = _envelope({"index": 0, "op": "launch", "ok": True})
    p = _write_task(tmp_path, _task({"op": "launch"}, {"op": "wait", "ms": 10}))
    rc = bp.run_browser_task(p, actor="tester", start=True, keep=True)
    assert rc == 0
    assert fake_env["calls"]["stop"] == 0


def test_run_ready_reuses_no_lifecycle(tmp_path: Path, fake_env: dict):
    fake_env["env"]["env"] = _envelope({"index": 0, "op": "launch", "ok": True})
    p = _write_task(tmp_path, _task({"op": "launch"}, {"op": "wait", "ms": 10}))
    rc = bp.run_browser_task(p, actor="tester")
    assert rc == 0
    assert fake_env["calls"] == {"start": 0, "stop": 0, "invoke": 1}


def test_run_stop_even_when_reused(tmp_path: Path, fake_env: dict):
    fake_env["env"]["env"] = _envelope({"index": 0, "op": "launch", "ok": True})
    p = _write_task(tmp_path, _task({"op": "launch"}, {"op": "wait", "ms": 10}))
    rc = bp.run_browser_task(p, actor="tester", stop=True)
    assert rc == 0
    assert fake_env["calls"]["stop"] == 1


def test_run_timeout_keeps_sandbox(tmp_path: Path, fake_env: dict):
    fake_env["env"]["rc"] = 3
    p = _write_task(tmp_path, _task({"op": "launch"}, _discover_step()))
    rc = bp.run_browser_task(p, actor="tester")
    assert rc == 1
    assert fake_env["calls"]["stop"] == 0


def test_run_transport_failure_keeps_sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_env: dict):
    def _boom(*a):
        raise RuntimeError("winrm broken")
    monkeypatch.setattr(bp, "invoke_cdp_run", _boom)
    p = _write_task(tmp_path, _task({"op": "launch"}, _discover_step()))
    rc = bp.run_browser_task(p, actor="tester")
    assert rc == 1
    assert fake_env["calls"]["stop"] == 0


def test_dry_run_zero_calls(tmp_path: Path, fake_env: dict):
    p = _write_task(tmp_path, _task({"op": "launch"}, _discover_step()))
    rc = bp.run_browser_task(p, actor="tester", dry_run=True)
    assert rc == 0
    assert fake_env["calls"] == {"start": 0, "stop": 0, "invoke": 0}


def test_run_fatal_step_exit2(tmp_path: Path, fake_env: dict):
    fake_env["env"]["env"] = _envelope(
        {"index": 0, "op": "launch", "ok": True},
        {"index": 1, "op": "eval", "ok": False,
         "error": {"code": "js_error", "message": "boom"},
         "screenshot": "errors/r-step1-eval.png"},
        ok=False,
    )
    p = _write_task(tmp_path, _task(
        {"op": "launch"}, {"op": "eval", "expr": "throw 1"}
    ))
    rc = bp.run_browser_task(p, actor="tester")
    assert rc == 2


# ============================================================
# 入库联动
# ============================================================

def test_import_after_download(isolated_root, tmp_path: Path, fake_env: dict):
    # isolated_root 改的是 config.STORE_ROOT;fake_env 改了 CUA data dir,两者独立
    downloads = bp.data_dir() / "downloads"
    downloads.mkdir(parents=True)
    for name, content in (("a.pdf", b"%PDF-a-content"), ("b.pdf", b"%PDF-b-content")):
        (downloads / name).write_bytes(content * 300)

    task = _task(
        {"op": "launch"},
        {"op": "download", "items": [
            _download_item(name="a.pdf", selected=True),
            _download_item(name="b.pdf",
                           url="https://x.example/files/b.pdf", selected=True),
        ]},
        source_id="src_x",
    )
    fake_env["env"]["env"] = _envelope(
        {"index": 0, "op": "launch", "ok": True},
        {"index": 1, "op": "download", "ok": True, "data": {
            "attempted": 2, "succeeded": 2, "failed": 0, "skipped": 0,
            "items": [
                {"name": "a.pdf", "ok": True, "bytes": 1800},
                {"name": "b.pdf", "ok": True, "bytes": 1800},
            ],
        }},
    )
    p = _write_task(tmp_path, task)
    rc = bp.run_browser_task(p, actor="tester", import_after_download=True)
    assert rc == 0

    pending = bp.curation.list_items(review_status="pending")
    names = sorted(i["source_snapshot"]["filename"] for i in pending)
    assert names == ["a.pdf", "b.pdf"]
    assert all(i["channel"] == "browser" for i in pending)


def test_import_duplicate_isolated(isolated_root, tmp_path: Path, fake_env: dict):
    downloads = bp.data_dir() / "downloads"
    downloads.mkdir(parents=True)
    (downloads / "a.pdf").write_bytes(b"%PDF-same" * 300)

    item = _download_item(name="a.pdf", selected=True)
    task = _task({"op": "launch"}, {"op": "download", "items": [item]})

    # 先直接登记一次(制造重复)
    first = bp.curation.ingest_file(
        downloads / "a.pdf", actor="tester",
        origin_url="https://x.example/notice.shtml",
        channel="browser",
    )
    assert first["ok"]

    fake_env["env"]["env"] = _envelope(
        {"index": 0, "op": "launch", "ok": True},
        {"index": 1, "op": "download", "ok": False, "data": {
            "attempted": 1, "succeeded": 1, "failed": 0, "skipped": 0,
            "items": [{"name": "a.pdf", "ok": True, "bytes": 1800}],
        }},
    )
    p = _write_task(tmp_path, task)
    rc = bp.run_browser_task(p, actor="tester", import_after_download=True)
    # 下载本身成功,但登记全部重复 → exit 2
    assert rc == 2


def test_import_origin_map(isolated_root, tmp_path: Path, fake_env: dict):
    downloads = bp.data_dir() / "downloads"
    downloads.mkdir(parents=True)
    (downloads / "a.pdf").write_bytes(b"%PDF-map" * 300)

    # 清单不给 page/顶层 origin,靠 origin-map 补(按 name 映射)
    task = _task({"op": "launch"}, {"op": "download", "items": [{
        "selected": True, "url": "https://x.example/files/a.pdf", "name": "a.pdf",
    }]})
    fake_env["env"]["env"] = _envelope(
        {"index": 0, "op": "launch", "ok": True},
        {"index": 1, "op": "download", "ok": True, "data": {
            "attempted": 1, "succeeded": 1, "failed": 0, "skipped": 0,
            "items": [{"name": "a.pdf", "ok": True, "bytes": 1800}],
        }},
    )
    p = _write_task(tmp_path, task)
    omap = {"a.pdf": "https://x.example/notice.shtml"}
    rc = bp.run_browser_task(
        p, actor="tester", import_after_download=True, origin_map=omap,
    )
    assert rc == 0
    pending = bp.curation.list_items(review_status="pending")
    assert pending[0]["source_snapshot"]["origin_url"] == "https://x.example/notice.shtml"


def test_new_run_id_shape():
    rid = bp.new_run_id()
    # 20260922-101010-ab12
    assert len(rid) == 20
    assert rid[8] == "-" and rid[15] == "-"
