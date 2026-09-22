"""CLI 端到端:import → pending → approve → list,全部走 argparse main()。"""

from __future__ import annotations

from pathlib import Path

from tools.knowledge_curation import store
from tools.knowledge_curation.cli import main


def _run(*argv: str) -> int:
    return main(["--actor", "tester", *argv])


def test_empty_pending(capsys, isolated_root: Path):
    assert _run("pending") == 0
    assert "队列为空" in capsys.readouterr().out


def test_import_approve_list_flow(capsys, isolated_root: Path, tmp_path: Path):
    html_file = tmp_path / "guide.html"
    html_file.write_text(
        "<html><head><title>膳食指南</title></head><body>正文内容</body></html>",
        encoding="utf-8",
    )

    code = _run("import", str(html_file), "--origin", "https://example.gov/g/1")
    out = capsys.readouterr().out
    assert code == 0
    assert "pending" in out

    items = store.query_items(review_status="pending")
    assert len(items) == 1
    item_id = items[0]["item_id"]

    code = _run(
        "approve", item_id, "--yes",
        "--summary", "这是一份测试用的膳食指南正文内容",
        "--domain", "nutrition",
        "--tier", "B",
        "--license", "government_public_cite",
        "--attribution", "某政府部门. 膳食指南",
    )
    assert code == 0
    assert "已批准" in capsys.readouterr().out
    approved = store.require_item(item_id)
    assert approved["review"]["review_status"] == "approved"
    assert approved["index_status"] == "not_indexed"

    assert _run("list", "--status", "approved") == 0
    out = capsys.readouterr().out
    assert item_id in out
    assert "膳食指南" in out

    # show 能给出 raw 绝对路径
    assert _run("show", item_id) == 0
    assert "raw_abs_path" in capsys.readouterr().out


def test_approve_validation_error_exit_code(capsys, isolated_root: Path, tmp_path: Path):
    f = tmp_path / "x.html"
    f.write_text("<html>x</html>", encoding="utf-8")
    _run("import", str(f))
    item_id = store.query_items(review_status="pending")[0]["item_id"]

    # B 级但没有 origin URL → 校验失败,退出码 1
    code = _run(
        "approve", item_id, "--yes",
        "--summary", "这是一份测试用的正文内容长度足够",
        "--domain", "general", "--tier", "B",
        "--license", "government_public_cite", "--attribution", "X",
    )
    assert code == 1
    assert "出处链接" in capsys.readouterr().out


def test_reject_missing_item_exit_code(capsys, isolated_root: Path):
    assert _run("reject", "item_nope", "--reason", "x") == 1


def test_fetch_blocked_exit_code_2(capsys, isolated_root: Path, make_server):
    base_url, _ = make_server("allow")
    code = _run("fetch", f"{base_url}/forbidden")
    out = capsys.readouterr().out
    assert code == 2
    assert "import" in out


def test_fetch_happy_then_duplicate(capsys, isolated_root: Path, make_server):
    base_url, _ = make_server("allow")
    assert _run("fetch", f"{base_url}/page.html") == 0
    item_id = store.query_items()[0]["item_id"]

    code = _run("fetch", f"{base_url}/page.html")
    out = capsys.readouterr().out
    assert code == 2
    assert "重复" in out
    assert item_id in out


def _import_pending(tmp_path: Path) -> str:
    f = tmp_path / "x.html"
    f.write_text("<html><body>x</body></html>", encoding="utf-8")
    assert _run("import", str(f)) == 0
    return store.query_items(review_status="pending")[0]["item_id"]


def test_reject_deletes_vectors_immediately(
    capsys, isolated_root: Path, tmp_path: Path, monkeypatch
):
    from tools.knowledge_curation import indexing

    deleted: list[str] = []
    monkeypatch.setattr(
        indexing, "delete_item_vectors", lambda iid: deleted.append(iid) or 0
    )
    item_id = _import_pending(tmp_path)

    assert _run("reject", item_id, "--reason", "内容不合格") == 0
    assert deleted == [item_id]  # 状态变更后立即删,不等 run_index


def test_reject_vector_delete_failure_exit_1(
    capsys, isolated_root: Path, tmp_path: Path, monkeypatch
):
    from tools.knowledge_curation import indexing

    def _boom(iid: str) -> int:
        raise RuntimeError("chroma down")

    monkeypatch.setattr(indexing, "delete_item_vectors", _boom)
    item_id = _import_pending(tmp_path)

    code = _run("reject", item_id, "--reason", "内容不合格")
    out = capsys.readouterr().out
    assert code == 1
    assert "向量删除失败" in out


def test_reopen_deletes_vectors_immediately(
    capsys, isolated_root: Path, tmp_path: Path, monkeypatch
):
    from tools.knowledge_curation import indexing

    deleted: list[str] = []
    monkeypatch.setattr(
        indexing, "delete_item_vectors", lambda iid: deleted.append(iid) or 0
    )
    item_id = _import_pending(tmp_path)
    assert _run("reject", item_id, "--reason", "误操作前先拒绝") == 0

    # 重新入队(rejected → pending),向量同步下架
    code = _run("reopen", item_id)
    assert code == 0
    assert deleted == [item_id, item_id]


def test_reap_command(
    capsys, isolated_root: Path, monkeypatch
):
    from tools.knowledge_curation import indexing

    monkeypatch.setattr(
        indexing, "reap_orphans",
        lambda: {"reaped": ["item_a", "item_b"], "errors": []},
    )
    code = _run("reap")
    out = capsys.readouterr().out
    assert code == 0
    assert "item_a" in out and "item_b" in out


def test_reap_command_error_exit_1(
    capsys, isolated_root: Path, monkeypatch
):
    from tools.knowledge_curation import indexing

    monkeypatch.setattr(
        indexing, "reap_orphans",
        lambda: {"reaped": [], "errors": [
            {"item_id": "item_z", "code": "reap_failed", "message": "boom"}
        ]},
    )
    code = _run("reap")
    assert code == 1
    assert "boom" in capsys.readouterr().out


def test_reap_command_empty(
    capsys, isolated_root: Path, monkeypatch
):
    from tools.knowledge_curation import indexing

    monkeypatch.setattr(
        indexing, "reap_orphans", lambda: {"reaped": [], "errors": []}
    )
    code = _run("reap")
    assert code == 0
    assert "没有孤儿向量" in capsys.readouterr().out
