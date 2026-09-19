"""一次性把单用户库迁移到多用户 schema。

对应 `docs/v1-multiuser-implementation-plan.md` PR#1 · Schema 层。

用法::

    python scripts/migrate_multiuser.py

行为
----
- **幂等**:通过 `schema_migrations` 单行标记表检测;第二次跑打印
  ``already migrated`` 并 exit 0(E4)。
- **admin 归属**:创建 admin 用户(用户名 ``admin``、随机 16 字符 base64
  密码),把所有存量数据的 ``user_id`` 设为 admin.id。脚本打印
  用户名和明文密码 —— **执行者必须立刻记到密码管理器**。
- **Chroma**:老 collection ``medical_records_chunks`` 里所有 chunk
  重灌到 ``u{admin_id}_medical_records``;老 collection 改名为
  ``medical_records_chunks_legacy_pre_multiuser`` 保留不删(E9)。
  Chroma 不存在或为空时静默 no-op。
- **回滚**:见 PR#8 checklist,依赖 `.bak-` 备份。

安全约束
--------
- 全程放在单个事务里(SQLite 12 步重建表也在事务内),失败自动回滚。
- 迁移前用户必须自己备份 ``data/mydoctor.db`` 与 ``data/chroma/``。
"""

from __future__ import annotations

import argparse
import secrets
import sqlite3
import sys
from pathlib import Path

# 允许脚本直接从项目根跑:``python scripts/migrate_multiuser.py``
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from storage import db as db_module  # noqa: E402

ADMIN_USERNAME = "admin"
LEGACY_MEDICAL_COLLECTION = "medical_records_chunks"
LEGACY_COLLECTION_RENAMED = "medical_records_chunks_legacy_pre_multiuser"
MIGRATION_KEY = "multiuser_v1"


# --- schema DDL(要与 storage/db.py init_db() 保持一致)-------------------

# 每张业务表的最终定义(重建时用),字段顺序 = init_db() 里的顺序。
_FINAL_TABLES: dict[str, str] = {
    "user_profiles": """
        CREATE TABLE user_profiles (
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
        )
    """,
    "medical_records": """
        CREATE TABLE medical_records (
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
        )
    """,
    "fitness_plans": """
        CREATE TABLE fitness_plans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            goal TEXT NOT NULL,
            plan_text TEXT NOT NULL,
            safety_notes TEXT,
            plan_json TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """,
    "diet_plans": """
        CREATE TABLE diet_plans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            header_summary TEXT,
            plan_text TEXT NOT NULL,
            safety_notes TEXT,
            plan_json TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """,
    "rehab_plans": """
        CREATE TABLE rehab_plans (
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
        )
    """,
    "posture_plans": """
        CREATE TABLE posture_plans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            target_condition TEXT,
            training_level TEXT,
            plan_text TEXT NOT NULL,
            safety_notes TEXT,
            plan_json TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """,
    "pending_proposals": """
        CREATE TABLE pending_proposals (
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
        )
    """,
    "rehab_plan_feedback": """
        CREATE TABLE rehab_plan_feedback (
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
        )
    """,
}

# 每张表的业务列(不含 id / user_id)—— 12 步重建时按此列表拷贝
_TABLE_COLUMNS: dict[str, list[str]] = {
    "medical_records": [
        "record_type", "title", "record_date", "original_text", "ai_summary",
        "structured_data_json", "risk_notes", "risk_level", "urgent_warning",
        "should_consult_doctor", "created_at", "updated_at",
    ],
    "fitness_plans": [
        "goal", "plan_text", "safety_notes", "plan_json", "created_at",
    ],
    "diet_plans": [
        "header_summary", "plan_text", "safety_notes", "plan_json", "created_at",
    ],
    "rehab_plans": [
        "target_condition", "phase", "plan_text", "safety_notes", "plan_json",
        "status", "status_reason", "status_updated_at", "created_at",
    ],
    "posture_plans": [
        "target_condition", "training_level", "plan_text", "safety_notes",
        "plan_json", "created_at",
    ],
    "pending_proposals": [
        "proposal_type", "target_field", "current_value", "proposed_value",
        "reason", "status", "created_at", "resolved_at",
    ],
    "rehab_plan_feedback": [
        "rehab_plan_id", "day", "exercise_id", "exercise_name", "completed",
        "pain_score", "swelling", "difficulty", "notes", "created_at",
    ],
}


# ---- 步骤实现 -------------------------------------------------------------


def _ensure_migrations_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            key TEXT PRIMARY KEY,
            applied_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )


def _already_migrated(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE key = ?", (MIGRATION_KEY,)
    ).fetchone()
    return row is not None


def _create_admin(conn: sqlite3.Connection) -> tuple[int, str]:
    """创建 admin 用户,返回 (user_id, 明文密码)。"""
    from argon2 import PasswordHasher

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    # 16 字节 → base64 ≈ 22 字符,URL-safe,方便复制到密码管理器
    password = secrets.token_urlsafe(16)
    password_hash = PasswordHasher().hash(password)
    cur = conn.execute(
        "INSERT INTO users (username, password_hash) VALUES (?, ?)",
        (ADMIN_USERNAME, password_hash),
    )
    return int(cur.lastrowid), password


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def _rebuild_table(
    conn: sqlite3.Connection, table: str, admin_id: int
) -> None:
    """SQLite 12 步:新表 → 拷贝(user_id=admin_id)→ 删旧 → 改名。"""
    if not _table_exists(conn, table):
        # 新装库跳过此表:init_db() 已经建过带 user_id 的最终版本
        return

    tmp_name = f"{table}__new"
    conn.executescript(_FINAL_TABLES[table].replace(f"TABLE {table}", f"TABLE {tmp_name}"))

    cols = _TABLE_COLUMNS[table]
    col_list = ", ".join(cols)
    placeholders = ", ".join(["?"] * len(cols))
    # 逐行拷贝,写死 user_id = admin_id
    rows = conn.execute(f"SELECT {col_list} FROM {table}").fetchall()
    for row in rows:
        conn.execute(
            f"INSERT INTO {tmp_name} (user_id, {col_list}) VALUES (?, {placeholders})",
            (admin_id, *tuple(row[c] for c in cols)),
        )
    conn.execute(f"DROP TABLE {table}")
    conn.execute(f"ALTER TABLE {tmp_name} RENAME TO {table}")


def _rebuild_user_profiles(conn: sqlite3.Connection, admin_id: int) -> None:
    """user_profiles 特殊:老表是 CHECK(id=1) 单行,新表带 UNIQUE(user_id)。"""
    if not _table_exists(conn, "user_profiles"):
        return

    # 拉出老单行(如果有),准备复制
    old_row = conn.execute("SELECT * FROM user_profiles").fetchone()

    conn.executescript(
        _FINAL_TABLES["user_profiles"].replace(
            "TABLE user_profiles", "TABLE user_profiles__new"
        )
    )

    if old_row is not None:
        # 老 schema 列名固定,直接列出(排除 id)
        cols = [
            "name", "age", "gender", "height_cm", "weight_kg", "occupation",
            "lifestyle_notes", "chronic_conditions", "allergies",
            "current_medications", "surgery_history", "family_history",
            "contraindications", "fitness_goal", "training_level",
            "weekly_available_days", "session_duration_minutes",
            "available_equipment", "preferred_exercises", "disliked_exercises",
            "injuries", "diet_preferences", "response_preference", "updated_at",
        ]
        col_list = ", ".join(cols)
        placeholders = ", ".join(["?"] * len(cols))
        conn.execute(
            f"INSERT INTO user_profiles__new (user_id, {col_list}) "
            f"VALUES (?, {placeholders})",
            (admin_id, *tuple(old_row[c] for c in cols)),
        )

    conn.execute("DROP TABLE user_profiles")
    conn.execute("ALTER TABLE user_profiles__new RENAME TO user_profiles")


def _migrate_operation_logs(conn: sqlite3.Connection, admin_id: int) -> None:
    """operation_logs 只加一列并回填,不重建表(NULL 语义符合最终 schema)。"""
    if not _table_exists(conn, "operation_logs"):
        return
    existing = {
        row["name"] for row in conn.execute("PRAGMA table_info(operation_logs)")
    }
    if "user_id" not in existing:
        conn.execute("ALTER TABLE operation_logs ADD COLUMN user_id INTEGER")
    conn.execute(
        "UPDATE operation_logs SET user_id = ? WHERE user_id IS NULL",
        (admin_id,),
    )


def _migrate_chroma(admin_id: int) -> str:
    """把老 collection 重灌到 u{admin_id}_medical_records。

    返回一行人类可读的结果描述(供最终 print 用)。
    """
    # 注意:这是 2026-08-04 已执行过的一次性历史脚本,直开 data/chroma 目录,
    # 只支持 CHROMA_MODE=local 嵌入式。server 模式下禁止运行——两个进程同时
    # 打开同一个 chroma SQLite 目录没有写锁协调,有损坏风险。需要重跑时先停服务。
    import os

    if os.getenv("CHROMA_MODE", "local").strip().lower() == "server":
        return "Chroma:CHROMA_MODE=server,迁移脚本仅支持 local(先停 chroma server),跳过"

    try:
        import chromadb
    except ImportError:
        return "Chroma:未安装 chromadb,跳过"

    chroma_dir = Path("data/chroma")
    if not chroma_dir.exists():
        return "Chroma:data/chroma 不存在,跳过"

    client = chromadb.PersistentClient(path=str(chroma_dir))
    existing_names = {c.name for c in client.list_collections()}

    if LEGACY_MEDICAL_COLLECTION not in existing_names:
        return "Chroma:未发现老 medical_records_chunks,跳过"

    legacy = client.get_collection(LEGACY_MEDICAL_COLLECTION)
    data = legacy.get(include=["documents", "metadatas", "embeddings"])
    ids = data.get("ids") or []

    def _field(key: str):  # noqa: ANN202
        # chroma 的 embeddings/documents 可能是 numpy ndarray,
        # 不能用 `value or None`(ndarray 真值判断抛 ValueError)。按长度判空。
        value = data.get(key)
        if value is None:
            return None
        try:
            return value if len(value) else None
        except TypeError:
            return value if value else None

    new_name = f"u{admin_id}_medical_records"
    # 幂等:如果目标已存在(重跑),先删除
    if new_name in existing_names:
        client.delete_collection(new_name)
    new_col = client.create_collection(new_name)

    if ids:
        new_col.add(
            ids=ids,
            documents=_field("documents"),
            metadatas=_field("metadatas"),
            embeddings=_field("embeddings"),
        )

    # 老 collection 改名保留(E9)。Chroma 没有原生 rename,用 create + copy + delete。
    if LEGACY_COLLECTION_RENAMED not in existing_names:
        preserved = client.create_collection(LEGACY_COLLECTION_RENAMED)
        if ids:
            preserved.add(
                ids=ids,
                documents=_field("documents"),
                metadatas=_field("metadatas"),
                embeddings=_field("embeddings"),
            )
    client.delete_collection(LEGACY_MEDICAL_COLLECTION)

    return f"Chroma:{len(ids)} 条 chunk 重灌到 {new_name};老 collection 已重命名保留"


# ---- 入口 -----------------------------------------------------------------


def _run(db_path: Path) -> int:
    print(f"[migrate_multiuser] 目标数据库:{db_path}")
    if not db_path.exists():
        print(f"[migrate_multiuser] 数据库不存在:{db_path}")
        print("[migrate_multiuser] 若这是全新环境,直接跑 streamlit 让 init_db() 建库,无需迁移。")
        return 1

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        _ensure_migrations_table(conn)

        if _already_migrated(conn):
            print("[migrate_multiuser] already migrated")
            return 0

        conn.execute("BEGIN")
        try:
            admin_id, plaintext_password = _create_admin(conn)

            # SQLite 12 步重建带 user_id 的业务表
            for table in [
                "medical_records", "fitness_plans", "diet_plans",
                "rehab_plans", "posture_plans", "pending_proposals",
                "rehab_plan_feedback",
            ]:
                _rebuild_table(conn, table, admin_id)

            _rebuild_user_profiles(conn, admin_id)
            _migrate_operation_logs(conn, admin_id)

            conn.execute(
                "INSERT INTO schema_migrations (key) VALUES (?)",
                (MIGRATION_KEY,),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.execute("PRAGMA foreign_keys = ON")

        chroma_msg = _migrate_chroma(admin_id)

        # ---- 打印结果(必须显眼)----
        banner = "=" * 60
        print()
        print(banner)
        print("迁移完成 · admin 账户已创建")
        print(banner)
        print(f"  用户名:{ADMIN_USERNAME}")
        print(f"  初始密码:{plaintext_password}")
        print("  ↑ 请立即记入密码管理器,登录后可在【账户设置】改密。")
        print()
        print(f"  {chroma_msg}")
        print()
        print("  存量数据已归属 admin;若要清除,登录 admin 后在【数据管理】页删除。")
        print(banner)
        return 0
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Migrate MyDoctor single-user DB → multi-user schema (idempotent)."
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=db_module.DB_PATH,
        help=f"SQLite 文件路径(默认:{db_module.DB_PATH})",
    )
    args = parser.parse_args()
    return _run(args.db)


if __name__ == "__main__":
    raise SystemExit(main())
