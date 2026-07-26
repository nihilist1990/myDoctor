"""SQLite 存储层。

设计重点
--------
1. 这里集中负责连接、初始化、轻量迁移,避免业务层管 schema。
2. `init_db()` 用 `CREATE TABLE IF NOT EXISTS`,启动时安全。
3. 对于新增列(本轮加结构化字段),用 `ALTER TABLE` + try/except 做幂等迁移。
   学习项目阶段不引入 Alembic 等迁移框架,保持简单。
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
    return conn


# 本轮新增到 medical_records 的结构化列(轻量迁移用)。
_MEDICAL_RECORDS_NEW_COLUMNS = {
    "risk_level": "TEXT",
    "urgent_warning": "INTEGER DEFAULT 0",
    "should_consult_doctor": "INTEGER DEFAULT 1",
}

# 本轮新增到 fitness_plans 的结构化列。
_FITNESS_PLANS_NEW_COLUMNS = {
    "plan_json": "TEXT",
}

# 康复计划的运行时状态列(反馈闭环用)。
_REHAB_PLANS_NEW_COLUMNS = {
    "status": "TEXT DEFAULT 'active'",   # active / stopped
    "status_reason": "TEXT",
    "status_updated_at": "TEXT",
}


def _ensure_columns(
    conn: sqlite3.Connection, table: str, columns: dict[str, str]
) -> None:
    """幂等地为已有表添加缺失的列。"""
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    for column, ddl in columns.items():
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def init_db() -> None:
    with get_connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS user_profiles (
                id INTEGER PRIMARY KEY CHECK (id = 1),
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
                record_type TEXT NOT NULL,
                title TEXT NOT NULL,
                record_date TEXT,
                original_text TEXT,
                ai_summary TEXT,
                structured_data_json TEXT,
                risk_notes TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS fitness_plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                goal TEXT NOT NULL,
                plan_text TEXT NOT NULL,
                safety_notes TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS diet_plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                header_summary TEXT,
                plan_text TEXT NOT NULL,
                safety_notes TEXT,
                plan_json TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS rehab_plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                target_condition TEXT,
                phase TEXT,
                plan_text TEXT NOT NULL,
                safety_notes TEXT,
                plan_json TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS posture_plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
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
            CREATE TABLE IF NOT EXISTS operation_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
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
        conn.execute("INSERT OR IGNORE INTO user_profiles (id) VALUES (1)")
        _ensure_columns(conn, "medical_records", _MEDICAL_RECORDS_NEW_COLUMNS)
        _ensure_columns(conn, "fitness_plans", _FITNESS_PLANS_NEW_COLUMNS)
        _ensure_columns(conn, "rehab_plans", _REHAB_PLANS_NEW_COLUMNS)


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


def to_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)
