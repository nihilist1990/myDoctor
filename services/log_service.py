"""操作日志服务。

记录所有 LLM 调用和关键操作，包括：
- AI 助手对话和工具调用
- 康复/饮食/体态/健身计划生成
- 医疗记录 AI 解析

多用户约定
----------
- ``log()`` / ``LogContext``:``user_id`` 可选,业务事件必须显式传值,
  未认证事件(如 login_fail)传 None(参见 Q11 / Q17.2)。
- ``list_logs`` / ``count_logs`` / ``get_log``:``user_id`` **必选**,
  SQL 里 ``WHERE user_id = ?`` 过滤;NULL 的系统事件不会出现在普通用户
  查询里(SQL 语义:``NULL = ?`` 永远是 unknown → 自动排除)。
  想看 NULL 系统日志走 sqlite CLI(Q11)。
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from storage.db import get_connection, row_to_dict

logger = logging.getLogger(__name__)


def log(
    log_type: str,
    source: str,
    summary: str,
    input_json: Any = None,
    output_json: Any = None,
    duration_ms: int | None = None,
    status: str = "success",
    error_message: str | None = None,
    parent_id: int | None = None,
    user_id: int | None = None,
) -> int:
    """写入一条操作日志。

    参数:
    - log_type: agent_tool_call / plan_rehab_generate / plan_diet_generate / plan_posture_generate / plan_fitness_generate / record_summarize / agent_chat / auth
    - source: 调用的来源页面或模块
    - summary: 一句话描述
    - input_json: 关键输入参数
    - output_json: 关键输出（摘要）
    - duration_ms: 耗时毫秒
    - status: success / failed / running
    - error_message: 失败原因
    - parent_id: 父日志 ID，用于串联工具调用链
    - user_id: 事件所属用户 ID;未认证事件(如 login_fail)传 None,业务调用必须显式传值(E5)
    """
    try:
        with get_connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO operation_logs
                    (user_id, log_type, source, status, summary, input_json,
                     output_json, duration_ms, error_message, parent_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    log_type,
                    source,
                    status,
                    summary,
                    _to_json(input_json),
                    _to_json(output_json),
                    duration_ms,
                    error_message,
                    parent_id,
                ),
            )
            return int(cursor.lastrowid)
    except Exception as exc:  # noqa: BLE001
        # 建表在 init_db() 中,测试环境可能未调用,这里静默失败
        logger.debug("log write failed (table may not exist): %s", exc)
        return 0


def log_sync(
    log_type: str,
    source: str,
    status: str,
    summary: str,
    input_json: Any = None,
    output_json: Any = None,
    duration_ms: int | None = None,
    error_message: str | None = None,
    parent_id: int | None = None,
    user_id: int | None = None,
) -> int:
    return log(
        log_type=log_type,
        source=source,
        status=status,
        summary=summary,
        input_json=input_json,
        output_json=output_json,
        duration_ms=duration_ms,
        error_message=error_message,
        parent_id=parent_id,
        user_id=user_id,
    )


def list_logs(
    user_id: int,
    limit: int = 50,
    offset: int = 0,
    log_type: str | None = None,
    source: str | None = None,
) -> list[dict[str, Any]]:
    """列出属于给定用户的日志(倒序、分页)。

    - ``user_id`` 必选,SQL 里 ``WHERE user_id = ?`` 过滤;
      未认证事件的 NULL 日志不会命中普通用户查询(Q11)。
    """
    with get_connection() as conn:
        conditions: list[str] = ["user_id = ?"]
        params: list[Any] = [user_id]
        if log_type:
            conditions.append("log_type = ?")
            params.append(log_type)
        if source:
            conditions.append("source = ?")
            params.append(source)
        where = " AND ".join(conditions)
        rows = conn.execute(
            f"SELECT * FROM operation_logs WHERE {where} "
            f"ORDER BY created_at DESC, id DESC "
            f"LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
    return [row_to_dict(row) for row in rows if row]


def get_log(user_id: int, log_id: int) -> dict[str, Any] | None:
    """按 id 拿一条日志;不属于当前用户或未认证事件 → 返回 None(IDOR 防护)。"""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM operation_logs WHERE id = ? AND user_id = ?",
            (log_id, user_id),
        ).fetchone()
    return row_to_dict(row)


def count_logs(
    user_id: int,
    log_type: str | None = None,
    source: str | None = None,
) -> int:
    """统计属于给定用户的日志条数(同 list_logs 的过滤规则)。"""
    with get_connection() as conn:
        conditions: list[str] = ["user_id = ?"]
        params: list[Any] = [user_id]
        if log_type:
            conditions.append("log_type = ?")
            params.append(log_type)
        if source:
            conditions.append("source = ?")
            params.append(source)
        where = " AND ".join(conditions)
        row = conn.execute(
            f"SELECT COUNT(*) AS cnt FROM operation_logs WHERE {where}", params
        ).fetchone()
    return int(row["cnt"]) if row else 0


def _to_json(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:2000]
    except (TypeError, ValueError):
        return str(value)[:2000]


# ============================================================
# 上下文管理器：自动计时 + 落库
# ============================================================

class LogContext:
    """用于包裹 LLM 调用的上下文管理器，自动记录耗时和状态。

    用法:
        with LogContext(log_type="plan_rehab_generate", source="康复页面", summary="生成康复计划") as ctx:
            result = do_something()
            ctx.set_output(result)
    """

    def __init__(
        self,
        log_type: str,
        source: str,
        summary: str,
        input_json: Any = None,
        parent_id: int | None = None,
        user_id: int | None = None,
    ):
        self.log_type = log_type
        self.source = source
        self.summary = summary
        self.input_json = input_json
        self.parent_id = parent_id
        self.user_id = user_id
        self.log_id: int | None = None
        self._start: float | None = None
        self._output: Any = None
        self._error: str | None = None

    def set_output(self, output: Any) -> None:
        self._output = output

    def set_error(self, error: str) -> None:
        self._error = error

    def __enter__(self):
        self._start = time.perf_counter()
        self.log_id = log(
            log_type=self.log_type,
            source=self.source,
            status="running",
            summary=self.summary,
            input_json=self.input_json,
            parent_id=self.parent_id,
            user_id=self.user_id,
        )
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        duration = int((time.perf_counter() - self._start) * 1000)
        status = "failed" if (exc_type or self._error) else "success"
        error = self._error or (str(exc_val) if exc_val else None)
        try:
            with get_connection() as conn:
                conn.execute(
                    """
                    UPDATE operation_logs
                    SET status=?, output_json=?, duration_ms=?, error_message=?
                    WHERE id=?
                    """,
                    (status, _to_json(self._output), duration, error, self.log_id),
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug("log update failed (table may not exist): %s", exc)