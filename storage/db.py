"""SQLite 存储层。

设计重点
--------
1. 这里集中负责连接、初始化、轻量迁移,避免业务层管 schema。
2. `init_db()` 用 `CREATE TABLE IF NOT EXISTS`,启动时安全。
3. 多用户切换后,新装库直接建带 `user_id` 的最终 schema;老库通过
   `scripts/migrate_multiuser.py` 一次性迁移。

多用户约定(与 `docs/v1-multiuser-implementation-plan.md` 一致)
------------------------------------------------------------
- 所有业务表都带 `user_id INTEGER NOT NULL REFERENCES users(id)`。
- `user_profiles` 每个用户唯一一行(`UNIQUE(user_id)`),不再是全局单行。
- `operation_logs.user_id` 允许 NULL(系统/未认证事件,如 login_fail)。
- admin 只是 `users` 里最先注册的普通账号,不做任何硬编码判断。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

DB_PATH = Path("data/mydoctor.db")


def get_connection() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    # 开启外键约束,保证 user_id 级联和引用完整性(SQLite 默认关闭)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# 历史遗留:早期版本给已上线的表补新列用。多用户切换后,一切新列走
# `scripts/migrate_multiuser.py`;此处仅为兼容极老的本地开发库,不再扩充。
_MEDICAL_RECORDS_NEW_COLUMNS = {
    "risk_level": "TEXT",
    "urgent_warning": "INTEGER DEFAULT 0",
    "should_consult_doctor": "INTEGER DEFAULT 1",
}

_FITNESS_PLANS_NEW_COLUMNS = {
    "plan_json": "TEXT",
}

_REHAB_PLANS_NEW_COLUMNS = {
    "status": "TEXT DEFAULT 'active'",   # active / stopped
    "status_reason": "TEXT",
    "status_updated_at": "TEXT",
}


def _ensure_columns(
    conn: sqlite3.Connection, table: str, columns: dict[str, str]
) -> None:
    """幂等地为已有表添加缺失的列。

    仅为迁移前老库补历史列;多用户切换后,一切新列走 `scripts/migrate_multiuser.py`。
    """
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    for column, ddl in columns.items():
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def init_db() -> None:
    """初始化数据库 schema。

    - 新装库:直接建带 `user_id` 的最终 schema。
    - 老库(已跑过 migrate_multiuser.py):`CREATE TABLE IF NOT EXISTS` 全部跳过。
    - 尚未迁移的老库:`_ensure_columns` 补齐历史新列,但 `user_id` 列必须由
      迁移脚本处理;此处不会自动加 `user_id`,老库启动前必须先跑迁移脚本。
    """
    with get_connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS user_profiles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL UNIQUE REFERENCES users(id),
                name TEXT,
                age INTEGER,
                gender TEXT,
                height_cm REAL,
                weight_kg REAL,
                occupation TEXT,
                lifestyle_notes TEXT,
                chronic_conditions TEXT,
                allergies TEXT,
                current_medications TEXT,
                surgery_history TEXT,
                family_history TEXT,
                contraindications TEXT,
                fitness_goal TEXT,
                training_level TEXT,
                weekly_available_days INTEGER,
                session_duration_minutes INTEGER,
                available_equipment TEXT,
                preferred_exercises TEXT,
                disliked_exercises TEXT,
                injuries TEXT,
                diet_preferences TEXT,
                response_preference TEXT,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS medical_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                record_type TEXT NOT NULL,
                title TEXT NOT NULL,
                record_date TEXT,
                original_text TEXT,
                ai_summary TEXT,
                structured_data_json TEXT,
                risk_notes TEXT,
                risk_level TEXT,
                urgent_warning INTEGER DEFAULT 0,
                should_consult_doctor INTEGER DEFAULT 1,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS fitness_plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                goal TEXT NOT NULL,
                plan_text TEXT NOT NULL,
                safety_notes TEXT,
                plan_json TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS diet_plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                header_summary TEXT,
                plan_text TEXT NOT NULL,
                safety_notes TEXT,
                plan_json TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS rehab_plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                target_condition TEXT,
                phase TEXT,
                plan_text TEXT NOT NULL,
                safety_notes TEXT,
                plan_json TEXT,
                status TEXT DEFAULT 'active',
                status_reason TEXT,
                status_updated_at TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS posture_plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                target_condition TEXT,
                training_level TEXT,
                plan_text TEXT NOT NULL,
                safety_notes TEXT,
                plan_json TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            -- AI 提议表:Agent 提议的档案更新,需用户在 UI 上确认才会落库
            -- status: pending / accepted / rejected
            CREATE TABLE IF NOT EXISTS pending_proposals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                proposal_type TEXT NOT NULL,
                target_field TEXT NOT NULL,
                current_value TEXT,
                proposed_value TEXT NOT NULL,
                reason TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                resolved_at TEXT
            );

            -- 康复计划执行反馈:按 plan+day+exercise 记录用户完成情况
            CREATE TABLE IF NOT EXISTS rehab_plan_feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                rehab_plan_id INTEGER NOT NULL,
                day TEXT NOT NULL,
                exercise_id TEXT,
                exercise_name TEXT,
                completed INTEGER NOT NULL DEFAULT 0,
                pain_score INTEGER,
                swelling INTEGER NOT NULL DEFAULT 0,
                difficulty TEXT,
                notes TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            -- 操作日志:记录所有 LLM 调用和关键操作,用于审计和调试
            -- user_id 允许 NULL:未认证事件(如 login_fail)不带用户,
            -- 未认证输入只进 input_json.attempted_username。
            CREATE TABLE IF NOT EXISTS operation_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER REFERENCES users(id),
                log_type TEXT NOT NULL,
                source TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'running',
                summary TEXT,
                input_json TEXT,
                output_json TEXT,
                duration_ms INTEGER,
                error_message TEXT,
                parent_id INTEGER,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        _ensure_columns(conn, "medical_records", _MEDICAL_RECORDS_NEW_COLUMNS)
        _ensure_columns(conn, "fitness_plans", _FITNESS_PLANS_NEW_COLUMNS)
        _ensure_columns(conn, "rehab_plans", _REHAB_PLANS_NEW_COLUMNS)


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


def to_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)
