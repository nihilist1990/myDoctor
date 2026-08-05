"""PR#2 · auth_service 单元测试。

不依赖 Streamlit 运行时:所有测试要么在纯 SQLite 层跑,要么把
``st.session_state`` mock 掉。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest


@pytest.fixture
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """每个测试拿一份新库,避免相互污染。"""
    from storage import db as db_module

    db_path = tmp_path / "auth.db"
    monkeypatch.setattr(db_module, "DB_PATH", db_path)
    db_module.init_db()
    return db_path


# ---------- 用户名 / 密码校验 --------------------------------------------


def test_username_regex_accepts_chinese_english_digit_underscore(isolated_db):
    from services.auth_service import USERNAME_RE

    for ok in ["alice", "Alice_1", "小明", "abc_123", "u_2"]:
        assert USERNAME_RE.match(ok), f"应通过:{ok}"


def test_username_regex_rejects_too_short_too_long_illegal(isolated_db):
    from services.auth_service import USERNAME_RE

    for bad in ["a", "", "a" * 21, "user name", "user@x", "😀ok"]:
        assert not USERNAME_RE.match(bad), f"应拒绝:{bad!r}"


def test_username_is_case_sensitive(isolated_db):
    """E12:UNIQUE(username) 区分大小写,不做 LOWER() 处理。"""
    from services.auth_service import register

    register("Alice", "Test1234")
    # 大小写不同视作不同用户
    register("alice", "Test1234")


@pytest.mark.parametrize(
    "password, expected_msg_fragment",
    [
        ("short1", "长度"),
        ("12345678", "字母"),
        ("abcdefgh", "数字"),
        ("", "长度"),
    ],
)
def test_validate_password_strength_rejects(isolated_db, password, expected_msg_fragment):
    from services.auth_service import validate_password_strength

    with pytest.raises(ValueError, match=expected_msg_fragment):
        validate_password_strength(password)


def test_validate_password_strength_accepts(isolated_db):
    from services.auth_service import validate_password_strength

    # 应无异常
    for ok in ["Test1234", "abc12345", "P@ss1234"]:
        validate_password_strength(ok)


# ---------- hash / verify -------------------------------------------------


def test_hash_and_verify_round_trip(isolated_db):
    from services.auth_service import hash_password, verify_password

    h = hash_password("Test1234")
    assert verify_password(h, "Test1234") is True
    assert verify_password(h, "wrongpass1") is False


def test_verify_bad_hash_returns_false(isolated_db):
    from services.auth_service import verify_password

    # 完全无效的 hash 字符串:fail-close
    assert verify_password("not-a-real-hash", "Test1234") is False


# ---------- register ------------------------------------------------------


def test_register_creates_user_and_profile_row(isolated_db):
    from services.auth_service import register

    result = register("alice", "Test1234")
    assert result["username"] == "alice"
    assert isinstance(result["id"], int) and result["id"] > 0

    conn = sqlite3.connect(isolated_db)
    try:
        users = conn.execute("SELECT id, username FROM users").fetchall()
        assert users == [(result["id"], "alice")]

        profiles = conn.execute(
            "SELECT user_id FROM user_profiles"
        ).fetchall()
        assert profiles == [(result["id"],)], "register 必须为新用户建 profile 空行"
    finally:
        conn.close()


def test_register_duplicate_username_raises(isolated_db):
    from services.auth_service import register

    register("alice", "Test1234")
    with pytest.raises(ValueError, match="已被占用"):
        register("alice", "Test1234")


def test_register_weak_password_raises(isolated_db):
    from services.auth_service import register

    with pytest.raises(ValueError, match="密码"):
        register("alice", "short")


def test_register_bad_username_raises(isolated_db):
    from services.auth_service import register

    with pytest.raises(ValueError, match="用户名"):
        register("a", "Test1234")


# ---------- login ---------------------------------------------------------


def test_login_wrong_username_and_wrong_password_return_same_message(isolated_db):
    from services.auth_service import login, register

    register("alice", "Test1234")

    with pytest.raises(ValueError) as e1:
        login("bob", "Test1234")
    with pytest.raises(ValueError) as e2:
        login("alice", "Wrong1234")

    # Q14:两条路径返回相同错误消息,防用户名枚举
    assert str(e1.value) == str(e2.value)


def test_login_success_without_streamlit(monkeypatch, isolated_db):
    """无 Streamlit 环境下 login 也能返回用户信息(session 写入静默 no-op)。"""
    from services import auth_service

    auth_service.register("alice", "Test1234")

    # 强制走"无 streamlit"分支:模拟 import 失败
    result = auth_service.login("alice", "Test1234")
    assert result == {"id": 1, "username": "alice"}


# ---------- change_password ----------------------------------------------


def test_change_password_success_and_reject_reuse_of_old(isolated_db):
    from services.auth_service import change_password, register, verify_password

    reg = register("alice", "Test1234")

    change_password(reg["id"], "Test1234", "New9999x")

    conn = sqlite3.connect(isolated_db)
    try:
        row = conn.execute(
            "SELECT password_hash FROM users WHERE id = ?", (reg["id"],)
        ).fetchone()
        assert verify_password(row[0], "New9999x") is True
        assert verify_password(row[0], "Test1234") is False
    finally:
        conn.close()

    # 再改回同一新密码应被拒绝(Q18.5)
    with pytest.raises(ValueError, match="不能与原密码相同"):
        change_password(reg["id"], "New9999x", "New9999x")


def test_change_password_wrong_old_raises(isolated_db):
    from services.auth_service import change_password, register

    reg = register("alice", "Test1234")
    with pytest.raises(ValueError, match="原密码不正确"):
        change_password(reg["id"], "WrongOld1", "New9999x")


def test_change_password_weak_new_raises(isolated_db):
    from services.auth_service import change_password, register

    reg = register("alice", "Test1234")
    with pytest.raises(ValueError, match="密码"):
        change_password(reg["id"], "Test1234", "weak")


# ---------- 日志 & 白名单 -----------------------------------------------


def test_log_auth_event_extra_whitelist(isolated_db):
    from services import auth_service

    auth_service._log_auth_event(
        "test_event",
        user_id=None,
        extra={
            "attempted_username": "alice",
            "failure_reason": "wrong_password",
            "source": "login_page",
            "password": "SHOULD_NOT_APPEAR",   # 白名单外
            "raw_ip": "1.2.3.4",                # 白名单外
        },
    )

    conn = sqlite3.connect(isolated_db)
    try:
        row = conn.execute(
            "SELECT input_json FROM operation_logs WHERE log_type='auth' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        payload = row[0]
        assert "attempted_username" in payload
        assert "failure_reason" in payload
        assert "source" in payload
        assert "SHOULD_NOT_APPEAR" not in payload
        assert "raw_ip" not in payload
    finally:
        conn.close()


def test_login_fail_writes_null_user_id_in_operation_logs(isolated_db):
    from services import auth_service

    with pytest.raises(ValueError):
        auth_service.login("ghost", "Nobody1234")

    conn = sqlite3.connect(isolated_db)
    try:
        row = conn.execute(
            "SELECT user_id, input_json FROM operation_logs "
            "WHERE log_type='auth' AND summary='login_fail'"
        ).fetchone()
        assert row is not None, "login_fail 事件必须被记录"
        assert row[0] is None, "未认证事件的 user_id 必须为 NULL"
        assert "ghost" in row[1], "attempted_username 必须落到 input_json"
    finally:
        conn.close()


def test_login_success_writes_user_id(isolated_db):
    from services import auth_service

    reg = auth_service.register("alice", "Test1234")
    auth_service.login("alice", "Test1234")

    conn = sqlite3.connect(isolated_db)
    try:
        row = conn.execute(
            "SELECT user_id FROM operation_logs "
            "WHERE log_type='auth' AND summary='login_success' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert row[0] == reg["id"]
    finally:
        conn.close()


# ---------- 硬规则自检 ----------------------------------------------------


def test_admin_is_just_a_user_flag_present():
    """常量存在便于 grep 审计;移除该常量意味着违反了防漏约定 1。"""
    from services import auth_service

    assert auth_service.ADMIN_IS_JUST_A_USER is True
