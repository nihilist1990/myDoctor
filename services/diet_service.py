"""饮食计划服务层。

设计重点
--------
1. 这一层是"领域装配":负责从档案 / 医疗记录里拼出 chain 需要的 context,
   chain 本身不知道这些数据来自哪。
2. 同时承担 chain 的 fallback:LLM 不可用 / 调用失败时返回一个明确的安全降级内容。
3. 把结构化 DietPlan 转成 markdown 文本入库一份,plan_json 入库另一份,
   UI 默认展示 markdown,后续要做日历视图等扩展直接读 plan_json。

Java 开发者注意
---------------
- 这相当于 Spring 的 `DietPlanService`:Controller(UI/工具)只调 service,
  service 负责所有 read-side 装配 + write-side 持久化。
- _summarize_records_for_diet 是"裁剪上下文"的典型操作,LLM 上下文窗口有限,
  原文太长会浪费 token,我们只取摘要 + 风险等级 + 异常指标。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from config.settings import is_embedding_available, is_llm_available
from services.profile_service import get_profile
from services.record_service import list_records
from storage.db import get_connection, row_to_dict

logger = logging.getLogger(__name__)


# 喂给 LLM 的医疗记录上限,避免 token 爆炸
_MAX_RECORDS_FOR_CONTEXT = 6


def list_plans(user_id: int) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM diet_plans WHERE user_id = ? "
            "ORDER BY created_at DESC, id DESC",
            (user_id,),
        ).fetchall()
    return [row_to_dict(row) for row in rows if row]


def get_plan(user_id: int, plan_id: int) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM diet_plans WHERE id = ? AND user_id = ?",
            (plan_id, user_id),
        ).fetchone()
    return row_to_dict(row)


def save_plan(
    user_id: int,
    header_summary: str,
    plan_text: str,
    safety_notes: str,
    plan_json: dict[str, Any] | None = None,
) -> int:
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO diet_plans (user_id, header_summary, plan_text, safety_notes, plan_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                user_id,
                header_summary,
                plan_text,
                safety_notes,
                json.dumps(plan_json, ensure_ascii=False) if plan_json else None,
            ),
        )
        return int(cursor.lastrowid)


def delete_plan(user_id: int, plan_id: int) -> None:
    with get_connection() as conn:
        conn.execute(
            "DELETE FROM diet_plans WHERE id = ? AND user_id = ?",
            (plan_id, user_id),
        )


# ============================================================
# 上下文组装
# ============================================================

def _summarize_records_for_diet(records: list[dict[str, Any]]) -> str:
    """把医疗记录列表缩减成 LLM 友好的纯文本摘要。

    保留:风险等级、标题、日期、AI 摘要、风险提示。
    丢弃:原文(过长)、结构化 JSON(对饮食建议价值不大)。
    """
    if not records:
        return "(尚无医疗记录)"

    bullets: list[str] = []
    for r in records[:_MAX_RECORDS_FOR_CONTEXT]:
        line_parts = []
        if r.get("risk_level"):
            badge = {
                "high": "[高风险]",
                "medium": "[中风险]",
                "low": "[低风险]",
            }.get(r["risk_level"], "")
            if badge:
                line_parts.append(badge)
        line_parts.append(f"#{r['id']}")
        if r.get("record_type"):
            line_parts.append(r["record_type"])
        if r.get("record_date"):
            line_parts.append(r["record_date"])
        line_parts.append(r.get("title", ""))
        head = " ".join(line_parts).strip()

        body_bits = []
        if r.get("ai_summary"):
            body_bits.append(r["ai_summary"])
        if r.get("risk_notes"):
            body_bits.append(f"风险提示: {r['risk_notes']}")
        body = "\n  ".join(body_bits) if body_bits else "(无摘要)"

        bullets.append(f"- {head}\n  {body}")

    if len(records) > _MAX_RECORDS_FOR_CONTEXT:
        bullets.append(
            f"(还有 {len(records) - _MAX_RECORDS_FOR_CONTEXT} 条记录未列出)"
        )

    return "\n".join(bullets)


def _build_knowledge_query(profile: dict[str, Any], user_intent: str) -> str:
    """根据档案和用户诉求拼一个适合知识库检索的 query。"""
    parts = [user_intent.strip()]
    for field in (
        "chronic_conditions", "allergies", "current_medications",
        "contraindications", "diet_preferences", "fitness_goal",
    ):
        value = profile.get(field)
        if value not in (None, "", 0):
            parts.append(str(value))
    # 固定补充一些饮食检索关键词,帮助向量召回食物成分表
    parts.append("饮食 食物 营养 成分 推荐 避免")
    return " ".join(p for p in parts if p).strip()


def _build_knowledge_context(profile: dict[str, Any], user_intent: str) -> tuple[str, list[dict[str, Any]]]:
    """从权威知识库检索与本次饮食计划相关的条目。

    返回 (knowledge_context_text, raw_items)。raw_items 会放进 plan_json,供 UI 展示。
    """
    if not is_embedding_available():
        return "(未启用权威知识库检索)", []

    try:
        from agents.retrieval.knowledge_indexer import search_knowledge

        query = _build_knowledge_query(profile, user_intent)
        if not query:
            return "(没有足够信息用于知识库检索)", []
        items = search_knowledge(query, k=6, domain="nutrition")
        if not items:
            return "(知识库未检索到相关条目)", []

        lines = ["[来自权威知识库/食物成分表示例数据]"]
        for item in items:
            lines.append(
                f"- {item.get('food_name','')}({item.get('category','')}): "
                f"每100g 能量{item.get('energy_kcal')}kcal, "
                f"蛋白质{item.get('protein_g')}g, 脂肪{item.get('fat_g')}g, "
                f"碳水{item.get('carb_g')}g, 膳食纤维{item.get('fiber_g')}g, "
                f"钠{item.get('sodium_mg')}mg。来源:{item.get('source')}。"
            )
        return "\n".join(lines), items
    except Exception as exc:  # noqa: BLE001
        logger.exception("knowledge search for diet failed: %s", exc)
        return f"(权威知识库检索失败:{exc})", []


def build_diet_context(user_id: int, user_intent: str = "") -> dict[str, Any]:
    """从档案 + 医疗记录 + 权威知识库组装饮食 chain 需要的 context。

    user_intent: UI 上用户额外补充的诉求,例如 "我想低脂"、"我在备孕"。
    """
    profile = get_profile(user_id)

    def _val(field: str, default: str = "未填写") -> str:
        v = profile.get(field)
        return str(v) if v not in (None, "", 0) else default

    medical_summaries = _summarize_records_for_diet(list_records(user_id))
    knowledge_context, knowledge_items = _build_knowledge_context(profile, user_intent)

    return {
        "name": _val("name"),
        "age": _val("age"),
        "gender": _val("gender"),
        "height_cm": _val("height_cm"),
        "weight_kg": _val("weight_kg"),
        "chronic_conditions": _val("chronic_conditions", "无"),
        "allergies": _val("allergies", "无"),
        "current_medications": _val("current_medications", "无"),
        "family_history": _val("family_history", "无"),
        "contraindications": _val("contraindications", "无"),
        "diet_preferences": _val("diet_preferences", "无特别偏好"),
        "fitness_goal": _val("fitness_goal", "未设定"),
        "lifestyle_notes": _val("lifestyle_notes", "无"),
        "medical_summaries": medical_summaries,
        "knowledge_context": knowledge_context,
        "knowledge_items": knowledge_items,
        "user_intent": user_intent.strip() or "(无补充)",
    }


# ============================================================
# 渲染
# ============================================================

def render_plan_to_markdown(plan: dict[str, Any]) -> str:
    """把结构化 DietPlan dict 渲染成可读 Markdown。"""
    lines: list[str] = []

    if plan.get("header_summary"):
        lines.append(f"## 总体方向\n{plan['header_summary']}")

    pattern = plan.get("daily_pattern") or {}
    if pattern:
        lines.append("\n## 每日饮食结构")
        if pattern.get("breakfast"):
            lines.append(f"- **早餐**:{pattern['breakfast']}")
        if pattern.get("lunch"):
            lines.append(f"- **午餐**:{pattern['lunch']}")
        if pattern.get("dinner"):
            lines.append(f"- **晚餐**:{pattern['dinner']}")
        if pattern.get("snacks"):
            lines.append(f"- **加餐**:{pattern['snacks']}")

    rec = plan.get("recommended_foods") or []
    if rec:
        lines.append("\n## 推荐食物")
        for f in rec:
            lines.append(f"- **{f.get('food','')}** — {f.get('reason','')}")

    avoid = plan.get("avoid_foods") or []
    if avoid:
        lines.append("\n## 需要避免/限量的食物")
        for f in avoid:
            severity = f.get("severity", "low")
            badge = {
                "high": "🔴",
                "medium": "🟡",
                "low": "🟢",
            }.get(severity, "")
            lines.append(f"- {badge} **{f.get('food','')}** — {f.get('reason','')}")

    nutrients = plan.get("key_nutrients") or []
    if nutrients:
        lines.append("\n## 重点营养素 / 饮食模式")
        for n in nutrients:
            lines.append(f"- {n}")

    if plan.get("portion_guidance"):
        lines.append(f"\n## 分量建议\n{plan['portion_guidance']}")

    evidence = plan.get("evidence_basis") or []
    if evidence:
        lines.append("\n## 本计划依据")
        for e in evidence:
            lines.append(f"- {e}")

    return "\n".join(lines).strip()


# ============================================================
# 占位降级:LLM 不可用时给一个安全的兜底
# ============================================================

def _placeholder_plan(user_intent: str) -> dict[str, Any]:
    plan = {
        "header_summary": (
            "未启用 LLM,这里是通用饮食方向占位。请配置 ARK_API_KEY 后获得个性化建议。"
        ),
        "daily_pattern": {
            "breakfast": "全谷物 + 优质蛋白(鸡蛋/豆浆)+ 一份蔬果",
            "lunch": "杂粮饭 + 一份瘦肉/鱼/豆制品 + 两种蔬菜",
            "dinner": "份量略小,以蔬菜 + 优质蛋白为主,少油少盐",
            "snacks": "需要时选择无糖酸奶、原味坚果或新鲜水果",
        },
        "recommended_foods": [],
        "avoid_foods": [],
        "key_nutrients": ["蛋白质", "膳食纤维", "控油控盐"],
        "portion_guidance": "晚餐七分饱,日常多喝水,少含糖饮料。",
        "safety_notes": (
            "本占位内容不替代专业意见。慢性病、孕期、哺乳期、儿童、老年人群"
            "请遵医嘱并咨询注册营养师。"
        ),
        "evidence_basis": [
            "信息不足:LLM 未启用,以下仅基于一般健康原则,未结合个人档案。",
        ],
    }
    plan_text = render_plan_to_markdown(plan)
    return {
        "header_summary": plan["header_summary"],
        "plan_text": plan_text,
        "safety_notes": plan["safety_notes"],
        "plan_json": plan,
    }


# ============================================================
# 对外:生成饮食计划(分步进度)
# ============================================================

# 顺序 + 完成后的进度值 + 展示文案
_STEPS: list[tuple[str, int, str]] = [
    ("assemble", 20, "读取档案与医疗记录"),
    ("knowledge", 45, "权威知识库检索"),
    ("generate", 95, "AI 生成结构化饮食计划(可能需要 30-90 秒)"),
]


def _step(key: str) -> tuple[str, int, str]:
    for k, pct, msg in _STEPS:
        if k == key:
            return k, pct, msg
    return key, 0, key


def generate_plan(user_id: int, user_intent: str = "") -> dict[str, Any]:
    """生成一份饮食计划(同步版,内部走 generate_plan_stream)。

    返回 dict:
    - header_summary: str
    - plan_text:      str  (Markdown,UI 直接展示)
    - safety_notes:   str
    - plan_json:      dict (结构化原数据,可保存)

    UI 需要进度条时,直接迭代 generate_plan_stream()。
    """
    final: dict[str, Any] | None = None
    for event in generate_plan_stream(user_id, user_intent=user_intent):
        if event[0] == "done":
            final = event[1]
    return final or _placeholder_plan(user_intent)


def generate_plan_stream(user_id: int, user_intent: str = ""):
    """流式生成饮食计划,yield 进度事件。

    事件类型与 rehab/posture 一致:
    - ("step_start", key, pct, message)
    - ("step_done",  key, pct, message, duration_sec)
    - ("step_error", key, pct, message, reason)
    - ("done",       result_dict)
    """
    import time

    from services.log_service import LogContext

    log_ctx = LogContext(
        log_type="plan_diet_generate",
        source="饮食页面",
        summary=f"饮食计划生成: {user_intent[:60] if user_intent else '(无额外诉求)'}",
        input_json={"user_intent": user_intent},
        user_id=user_id,
    )
    log_ctx.__enter__()
    _log_ctx_exited = False

    def _finalize(result_dict: dict, ok: bool = True, error: str | None = None) -> None:
        """关闭 LogContext,写出 output / status / duration_ms。

        必须在每一条 yield "done" 之前调用,否则日志会永远停留在 running。
        重复调用是安全的(_log_ctx_exited 拦截)。
        """
        nonlocal _log_ctx_exited
        if _log_ctx_exited:
            return
        log_ctx.set_output({
            "header_summary": (result_dict.get("header_summary") or "")[:200],
            "ok": ok,
        })
        if error:
            log_ctx.set_error(error)
        log_ctx.__exit__(None, None, None)
        _log_ctx_exited = True

    if not is_llm_available():
        # 未启用 LLM,一次性走占位方案,并给个"跳过"提示事件
        key, pct, msg = _step("generate")
        yield ("step_start", key, pct, "LLM 未启用,使用占位方案")
        result = _placeholder_plan(user_intent)
        yield ("step_done", key, 100, "已生成占位方案", 0.0)
        _finalize(result, ok=False, error="LLM 不可用,使用占位方案")
        yield ("done", result)
        return

    # Step 1: 组装档案 + 医疗记录摘要
    key, pct, msg = _step("assemble")
    yield ("step_start", key, pct, msg)
    t0 = time.perf_counter()
    profile = get_profile(user_id)

    def _val(field: str, default: str = "未填写") -> str:
        v = profile.get(field)
        return str(v) if v not in (None, "", 0) else default

    medical_summaries = _summarize_records_for_diet(list_records(user_id))
    yield ("step_done", key, pct, msg, time.perf_counter() - t0)

    # Step 2: 知识库检索
    key, pct, msg = _step("knowledge")
    yield ("step_start", key, pct, msg)
    t0 = time.perf_counter()
    try:
        knowledge_context, knowledge_items = _build_knowledge_context(profile, user_intent)
    except Exception as exc:  # noqa: BLE001
        logger.exception("_build_knowledge_context failed: %s", exc)
        knowledge_context = f"(权威知识库检索失败:{exc})"
        knowledge_items = []
    yield ("step_done", key, pct, msg, time.perf_counter() - t0)

    context: dict[str, Any] = {
        "name": _val("name"),
        "age": _val("age"),
        "gender": _val("gender"),
        "height_cm": _val("height_cm"),
        "weight_kg": _val("weight_kg"),
        "chronic_conditions": _val("chronic_conditions", "无"),
        "allergies": _val("allergies", "无"),
        "current_medications": _val("current_medications", "无"),
        "family_history": _val("family_history", "无"),
        "contraindications": _val("contraindications", "无"),
        "diet_preferences": _val("diet_preferences", "无特别偏好"),
        "fitness_goal": _val("fitness_goal", "未设定"),
        "lifestyle_notes": _val("lifestyle_notes", "无"),
        "medical_summaries": medical_summaries,
        "knowledge_context": knowledge_context,
        "knowledge_items": knowledge_items,
        "user_intent": user_intent.strip() or "(无补充)",
    }

    # Step 3: LLM 生成
    key, pct, msg = _step("generate")
    yield ("step_start", key, pct, msg)
    t0 = time.perf_counter()
    try:
        from agents.chains.diet_plan_chain import run_diet_plan

        result_obj = run_diet_plan(context)
        structured = result_obj.model_dump()
        structured["knowledge_items"] = context.get("knowledge_items", [])
        plan_text = render_plan_to_markdown(structured)
    except Exception as exc:  # noqa: BLE001
        # 覆盖 StructuredOutputEmptyError、超时、网络等所有错误
        logger.exception("diet_plan_chain failed, fallback to placeholder: %s", exc)
        yield ("step_error", key, pct, msg, str(exc))
        fallback = _placeholder_plan(user_intent)
        _finalize(fallback, ok=False, error=str(exc))
        yield ("done", fallback)
        return
    yield ("step_done", key, pct, msg, time.perf_counter() - t0)

    result = {
        "header_summary": structured.get("header_summary", ""),
        "plan_text": plan_text,
        "safety_notes": structured.get("safety_notes", ""),
        "plan_json": structured,
    }
    _finalize(result, ok=True)
    yield ("done", result)

