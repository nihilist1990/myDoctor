"""PR#1 · Schema 层断言。

只在空库上跑 ``init_db()``,验证多用户 schema 结构。
**不测数据迁移逻辑**(memory Q15 决议)。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest


BUSINESS_TABLES_NOT_NULL_USER = [
    "user_profiles",
    "medical_records",
    "fitness_plans",
    "diet_plans",
    "rehab_plans",
    "posture_plans",
    "pending_proposals",
    "rehab_plan_feedback",
]


@pytest.fixture
def fresh_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """在临时目录建库并跑 init_db(),返回文件路径。"""
    from storage import db

    db_path = tmp_path / "schema.db"
    monkeypatch.setattr(db, "DB_PATH", db_path)
    db.init_db()
    return db_path


def _pragma_table_info(conn: sqlite3.Connection, table: str) -> list[sqlite3.Row]:
    conn.row_factory = sqlite3.Row
    return list(conn.execute(f"PRAGMA table_info({table})"))


def _index_list(conn: sqlite3.Connection, table: str) -> list[sqlite3.Row]:
    conn.row_factory = sqlite3.Row
    return list(conn.execute(f"PRAGMA index_list({table})"))


def _index_info(conn: sqlite3.Connection, name: str) -> list[sqlite3.Row]:
    conn.row_factory = sqlite3.Row
    return list(conn.execute(f"PRAGMA index_info({name})"))


def _foreign_key_list(conn: sqlite3.Connection, table: str) -> list[sqlite3.Row]:
    conn.row_factory = sqlite3.Row
    return list(conn.execute(f"PRAGMA foreign_key_list({table})"))


def test_users_table_shape(fresh_db: Path) -> None:
    conn = sqlite3.connect(fresh_db)
    try:
        cols = {r["name"]: r for r in _pragma_table_info(conn, "users")}
        assert {"id", "username", "password_hash", "created_at"} <= set(cols)
        assert cols["username"]["notnull"] == 1
        assert cols["password_hash"]["notnull"] == 1

        # UNIQUE(username):PRAGMA index_list 会出现一个 unique=1 的索引
        unique_indexes = [
            idx for idx in _index_list(conn, "users") if idx["unique"] == 1
        ]
        assert unique_indexes, "users.username 必须有 UNIQUE 约束"
        indexed_cols = {
            info["name"]
            for idx in unique_indexes
            for info in _index_info(conn, idx["name"])
        }
        assert "username" in indexed_cols
    finally:
        conn.close()


@pytest.mark.parametrize("table", BUSINESS_TABLES_NOT_NULL_USER)
def test_business_tables_have_notnull_user_id(fresh_db: Path, table: str) -> None:
    """所有业务表都必须有 user_id INTEGER NOT NULL REFERENCES users(id)。"""
    conn = sqlite3.connect(fresh_db)
    try:
        cols = {r["name"]: r for r in _pragma_table_info(conn, table)}
        assert "user_id" in cols, f"{table} 缺少 user_id 列"
        assert cols["user_id"]["notnull"] == 1, f"{table}.user_id 必须 NOT NULL"

        fks = _foreign_key_list(conn, table)
        assert any(
            fk["from"] == "user_id" and fk["table"] == "users" for fk in fks
        ), f"{table}.user_id 必须外键到 users(id)"
    finally:
        conn.close()


def test_user_profiles_uses_unique_user_id_not_check_id_one(fresh_db: Path) -> None:
    """user_profiles 是 UNIQUE(user_id),不是老 schema 的 CHECK(id=1)。"""
    conn = sqlite3.connect(fresh_db)
    try:
        # 应该能有多行(每用户一行);老 schema 的 CHECK(id=1) 会阻止这一点
        conn.execute(
            "INSERT INTO users (username, password_hash) VALUES ('u1', 'h')"
        )
        conn.execute(
            "INSERT INTO users (username, password_hash) VALUES ('u2', 'h')"
        )
        conn.execute("INSERT INTO user_profiles (user_id, name) VALUES (1, 'A')")
        conn.execute("INSERT INTO user_profiles (user_id, name) VALUES (2, 'B')")

        # 但同一 user_id 不能有两行(UNIQUE)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO user_profiles (user_id, name) VALUES (1, 'dup')"
            )
    finally:
        conn.close()


def test_operation_logs_user_id_is_nullable(fresh_db: Path) -> None:
    """operation_logs.user_id 允许 NULL(未认证事件用)。"""
    conn = sqlite3.connect(fresh_db)
    try:
        cols = {r["name"]: r for r in _pragma_table_info(conn, "operation_logs")}
        assert "user_id" in cols
        assert cols["user_id"]["notnull"] == 0, (
            "operation_logs.user_id 必须允许 NULL(login_fail 等未认证事件)"
        )

        # 实际能插 NULL
        conn.execute(
            """
            INSERT INTO operation_logs (log_type, source, status, user_id)
            VALUES ('auth', 'login', 'success', NULL)
            """
        )
    finally:
        conn.close()


def test_no_admin_row_inserted_on_fresh_init(fresh_db: Path) -> None:
    """新装库不再自动插 user_profiles(id=1) —— profile 由 register 时创建。"""
    conn = sqlite3.connect(fresh_db)
    try:
        rows = conn.execute("SELECT COUNT(*) FROM user_profiles").fetchone()
        assert rows[0] == 0, "init_db 不应自动插入任何 user_profiles 行"
        rows = conn.execute("SELECT COUNT(*) FROM users").fetchone()
        assert rows[0] == 0, "init_db 不应自动创建任何 users 行"
    finally:
        conn.close()
