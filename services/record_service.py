"""医疗记录服务层。

多用户约定
----------
- 每个函数第一个参数都是 ``user_id: int``。
- 所有 SQL 带 ``AND user_id = ?`` 或 INSERT 时写 user_id(防漏约定 3)。
- 吃 id 的接口(``get_record`` / ``delete_record``)统一带 uid,
  IDOR 场景返回 None / 空更新,不区分"不存在"和"无权访问"(Q12)。
"""

from __future__ import annotations

import logging
from typing import Any

from config.settings import is_embedding_available, is_llm_available
from storage.db import get_connection, row_to_dict, to_json

logger = logging.getLogger(__name__)


def _try_index_record(user_id: int, record_id: int) -> None:
    """写入/更新医疗记录后,同步建向量索引(失败不影响主流程)。"""
    if not is_embedding_available():
        return
    try:
        from agents.retrieval.medical_record_indexer import index_record

        record = get_record(user_id, record_id)
        if record:
            index_record(user_id, record)
    except Exception as exc:  # noqa: BLE001
        logger.exception("index_record failed for %s: %s", record_id, exc)


def _try_remove_index(user_id: int, record_id: int) -> None:
    """删除医疗记录后,同步清掉向量索引(失败不影响主流程,但必须留痕)。

    注意:这里**不能**用 is_embedding_available() 守卫——删除走 chromadb
    原生 client,不需要 embedding;否则"先配 key 建索引、后清空 key 再删记录"
    会让隐私文本永久残留在向量库里。
    """
    try:
        from agents.retrieval.medical_record_indexer import remove_record

        remove_record(user_id, record_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception("remove_record index failed for %s: %s", record_id, exc)


def list_records(
    user_id: int, record_type: str | None = None
) -> list[dict[str, Any]]:
    with get_connection() as conn:
        if record_type and record_type != "全部":
            rows = conn.execute(
                """
                SELECT * FROM medical_records
                WHERE user_id = ? AND record_type = ?
                ORDER BY COALESCE(record_date, created_at) DESC, id DESC
                """,
                (user_id, record_type),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM medical_records
                WHERE user_id = ?
                ORDER BY COALESCE(record_date, created_at) DESC, id DESC
                """,
                (user_id,),
            ).fetchall()
    return [row_to_dict(row) for row in rows if row]


def get_record(user_id: int, record_id: int) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM medical_records WHERE id = ? AND user_id = ?",
            (record_id, user_id),
        ).fetchone()
    return row_to_dict(row)


def create_record(user_id: int, record: dict[str, Any]) -> int:
    """创建医疗记录,现在包含结构化字段。"""
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO medical_records (
                user_id,
                record_type,
                title,
                record_date,
                original_text,
                ai_summary,
                structured_data_json,
                risk_notes,
                risk_level,
                urgent_warning,
                should_consult_doctor
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                record["record_type"],
                record["title"],
                record.get("record_date"),
                record.get("original_text"),
                record.get("ai_summary"),
                to_json(record.get("structured_data", {})),
                record.get("risk_notes"),
                record.get("risk_level"),
                1 if record.get("urgent_warning") else 0,
                1 if record.get("should_consult_doctor", True) else 0,
            ),
        )
        record_id = int(cursor.lastrowid)

    # 写入成功后异步建索引(此处同步实现,失败也不抛)
    _try_index_record(user_id, record_id)
    return record_id


def delete_record(user_id: int, record_id: int) -> None:
    """删除:只删属于本 user_id 的行;IDOR 尝试静默 no-op。"""
    with get_connection() as conn:
        conn.execute(
            "DELETE FROM medical_records WHERE id = ? AND user_id = ?",
            (record_id, user_id),
        )
    _try_remove_index(user_id, int(record_id))


def _safe_fallback_summary(text: str) -> dict[str, Any]:
    """LLM 不可用/调用失败时的占位回退。"""
    short = text[:180] + ("..." if len(text) > 180 else "")
    return {
        "ai_summary": short or "暂无可解析内容。",
        "structured_data": {
            "extracted_by": "local_rule_placeholder",
            "note": "未启用 LLM 或调用失败,这里是本地占位摘要。",
        },
        "risk_notes": "若记录中包含明显异常指标、持续疼痛、胸痛、呼吸困难等情况,请及时咨询医生或就医。",
        "risk_level": "unknown",
        "urgent_warning": False,
        "should_consult_doctor": True,
    }


def draft_summary(
    user_id: int,
    original_text: str,
    record_type: str = "其他",
    title: str = "",
) -> dict[str, Any]:
    """根据原始医疗文本生成结构化摘要。

    参数
    ----
    user_id
        当前操作用户。仅用于日志归属,不进入 LLM 上下文本身。
    """
    text = original_text.strip()
    if not text:
        return _safe_fallback_summary(text)

    if is_llm_available():
        from services.log_service import LogContext

        try:
            with LogContext(
                log_type="record_summarize",
                source="医疗记录页面",
                summary=f"医疗记录解析: {title[:50] if title else '(无标题)'}",
                input_json={"record_type": record_type, "title": title, "original_text": text[:200]},
                user_id=user_id,
            ) as ctx:
                from agents.chains.medical_summary_chain import run_medical_summary

                result = run_medical_summary(
                    record_type=record_type, title=title, original_text=text
                )

            structured = result.model_dump()
            risk_level = structured.get("risk_level", "unknown")
            urgent = structured.get("urgent_warning", False)
            consult = structured.get("should_consult_doctor", True)
            findings = structured.get("key_findings", [])
            indicators = structured.get("abnormal_indicators", [])

            risk_notes_parts = []
            if risk_level == "high":
                risk_notes_parts.append("⚠️ 风险等级:高")
            elif risk_level == "medium":
                risk_notes_parts.append("⚡ 风险等级:中")
            else:
                risk_notes_parts.append("✅ 风险等级:低")

            if urgent:
                risk_notes_parts.append("❗ 存在需要紧急就医的信号,请立即咨询医生或拨打急救电话。")
            if consult:
                risk_notes_parts.append("建议咨询医生或复查确认。")
            if indicators:
                abnormal_summary = "; ".join(
                    f"{i.get('name','')} ({i.get('status','')})"
                    for i in indicators
                )
                risk_notes_parts.append(f"异常指标: {abnormal_summary}")

            risk_notes = "\n\n".join(risk_notes_parts)

            output = {
                "ai_summary": structured.get("summary", ""),
                "structured_data": structured,
                "risk_notes": risk_notes,
                "risk_level": risk_level,
                "urgent_warning": urgent,
                "should_consult_doctor": consult,
            }
            ctx.set_output({"risk_level": risk_level, "urgent_warning": urgent, "ai_summary": structured.get("summary", "")[:200]})
            return output
        except Exception as exc:  # noqa: BLE001
            logger.exception("medical_summary_chain failed, fallback to local: %s", exc)

    return _safe_fallback_summary(text)
