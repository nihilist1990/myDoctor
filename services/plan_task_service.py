"""计划生成任务服务:后台异步执行 + 待确认落库。

为什么有这个模块
----------------
各领域 service 的 ``generate_plan_stream()`` 是 generator,内部手动管理
``LogContext``(开头 __enter__,跑完才 __exit__)。原来页面内联迭代它,
用户一旦中途离开页面,Streamlit 脚本被 kill,generator 被 GC,
``__exit__`` 永不执行 → operation_logs 永久 running。

本模块把生成动作放到**后台 daemon 线程**里完整耗尽 generator,
LogContext 在线程内必然 finalize,从根上消除 stuck-running。
任务状态写 ``plan_tasks`` 表,页面加载时轮询;生成成功后进入
``succeeded``(待确认),用户点确认才调各领域 ``save_plan`` 落库。

状态机
------
pending → running → succeeded → confirmed / discarded
                  ↘ failed

Java 开发者注意
---------------
- 后台线程用标准库 ``threading.Thread(daemon=True)``,等价于 Java 的
  ``new Thread(...).setDaemon(true)``,但没有线程池——原型阶段每用户每
  plan_type 至多一个活跃任务,够用。
- worker **绝不调用任何 streamlit(``st.*``)API**,否则线程里没有
  ScriptRunContext 会报错;它只读写 SQLite + 调 service。
- SQLite 每次 ``get_connection()`` 新建连接,不跨线程共享,所以线程安全。
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from storage.db import get_connection, row_to_dict

logger = logging.getLogger(__name__)

# plan_type → (中文标签, 对应领域 domain)。comprehensive 是综合任务。
DOMAIN_LABELS = {
    "fitness": "健身计划",
    "diet": "饮食计划",
    "rehab": "康复计划",
    "posture": "体态调整",
}

ACTIVE_STATUSES = ("pending", "running", "succeeded")
TERMINAL_STATUSES = ("confirmed", "discarded", "failed")

# 正在本进程后台跑的 task_id,防止重复启动线程。
_running_task_ids: set[int] = set()
_running_lock = threading.Lock()


# ============================================================
# 读取
# ============================================================

def _row_to_task(row: sqlite3.Row | None) -> dict[str, Any] | None:  # type: ignore[name-defined]
    task = row_to_dict(row)
    if task is None:
        return None
    task["params"] = json.loads(task["params_json"]) if task.get("params_json") else {}
    task["result"] = json.loads(task["result_json"]) if task.get("result_json") else {}
    return task


def get_task(task_id: int, user_id: int) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM plan_tasks WHERE id = ? AND user_id = ?",
            (task_id, user_id),
        ).fetchone()
    return _row_to_task(row)


def get_active_task(user_id: int, plan_type: str) -> dict[str, Any] | None:
    """取该用户该 plan_type 当前未终结的任务(pending/running/succeeded)。"""
    placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
    with get_connection() as conn:
        row = conn.execute(
            f"SELECT * FROM plan_tasks WHERE user_id = ? AND plan_type = ? "
            f"AND status IN ({placeholders}) "
            f"ORDER BY id DESC LIMIT 1",
            (user_id, plan_type, *ACTIVE_STATUSES),
        ).fetchone()
    return _row_to_task(row)


def list_tasks(user_id: int, limit: int = 50) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM plan_tasks WHERE user_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
    return [t for t in (_row_to_task(r) for r in rows) if t]


# ============================================================
# 创建 / 启动
# ============================================================

def create_task(
    user_id: int,
    plan_type: str,
    params: dict[str, Any],
    title: str = "",
) -> dict[str, Any]:
    """创建任务。若该 user+plan_type 已有活跃任务,直接返回旧任务(幂等防重复)。"""
    existing = get_active_task(user_id, plan_type)
    if existing is not None:
        return existing

    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO plan_tasks (user_id, plan_type, title, params_json, status)
            VALUES (?, ?, ?, ?, 'pending')
            """,
            (user_id, plan_type, title, json.dumps(params, ensure_ascii=False)),
        )
        task_id = int(cursor.lastrowid)
        row = conn.execute(
            "SELECT * FROM plan_tasks WHERE id = ?", (task_id,)
        ).fetchone()
    return _row_to_task(row)  # type: ignore[return-value]


def start_task(task_id: int) -> None:
    """把任务置为 running 并启动后台 worker 线程。"""
    with get_connection() as conn:
        conn.execute(
            "UPDATE plan_tasks SET status = 'running', progress_pct = 1, "
            "progress_message = '任务已启动', updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND status = 'pending'",
            (task_id,),
        )

    with _running_lock:
        if task_id in _running_task_ids:
            return
        _running_task_ids.add(task_id)

    thread = threading.Thread(
        target=_run_worker_safe,
        args=(task_id,),
        name=f"plan-task-{task_id}",
        daemon=True,
    )
    thread.start()


def submit_task(
    user_id: int,
    plan_type: str,
    params: dict[str, Any],
    title: str = "",
) -> dict[str, Any]:
    """便捷方法:create + start,返回任务。"""
    task = create_task(user_id, plan_type, params, title)
    if task["status"] == "pending":
        start_task(task["id"])
    return task


# ============================================================
# 确认 / 放弃
# ============================================================

def confirm_task(user_id: int, task_id: int) -> dict[str, Any]:
    """确认待确认计划:把 items 按 domain 落库到各领域计划表,置 confirmed。"""
    task = get_task(task_id, user_id)
    if task is None:
        raise ValueError("任务不存在")
    if task["status"] != "succeeded":
        raise ValueError(f"任务当前状态为 {task['status']},无法确认")

    items = (task.get("result") or {}).get("items") or []
    if not items:
        raise ValueError("任务没有可确认的计划内容")

    saved_ids = _persist_items(user_id, items)

    with get_connection() as conn:
        conn.execute(
            "UPDATE plan_tasks SET status = 'confirmed', "
            "finished_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND user_id = ?",
            (task_id, user_id),
        )
    confirmed = get_task(task_id, user_id)
    assert confirmed is not None
    confirmed["saved_plan_ids"] = saved_ids
    return confirmed


def discard_task(user_id: int, task_id: int) -> None:
    """放弃待确认/失败任务,置 discarded(保留历史)。"""
    with get_connection() as conn:
        conn.execute(
            "UPDATE plan_tasks SET status = 'discarded', "
            "finished_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND user_id = ? AND status IN ('succeeded','failed','running','pending')",
            (task_id, user_id),
        )


def clear_tasks(user_id: int) -> int:
    """删除该用户所有任务记录(数据管理页用)。返回删除行数。"""
    with get_connection() as conn:
        cursor = conn.execute(
            "DELETE FROM plan_tasks WHERE user_id = ?", (user_id,)
        )
        return cursor.rowcount


# ============================================================
# 落库分发
# ============================================================

def _persist_items(user_id: int, items: list[dict[str, Any]]) -> dict[str, int]:
    """按 domain 调各领域 save_plan,返回 {domain: plan_id}。"""
    saved: dict[str, int] = {}
    for item in items:
        domain = item["domain"]
        plan_text = item.get("plan_text", "")
        safety_notes = item.get("safety_notes", "")
        plan_json = item.get("plan_json") or {}

        if domain == "fitness":
            from services.fitness_service import save_plan

            goal = plan_json.get("goal") or item.get("title") or "综合训练"
            saved[domain] = save_plan(user_id, goal, plan_text, safety_notes, plan_json)

        elif domain == "diet":
            from services.diet_service import save_plan

            header = plan_json.get("header_summary") or item.get("title") or "饮食计划"
            saved[domain] = save_plan(user_id, header, plan_text, safety_notes, plan_json)

        elif domain == "rehab":
            from services.rehab_service import save_plan

            target = plan_json.get("target_condition") or item.get("title") or "康复计划"
            phase = plan_json.get("phase") or ""
            saved[domain] = save_plan(
                user_id, target, phase, plan_text, safety_notes, plan_json
            )

        elif domain == "posture":
            from services.posture_service import save_plan

            target = plan_json.get("target_condition") or item.get("title") or "体态调整"
            level = plan_json.get("training_level") or "gentle"
            saved[domain] = save_plan(
                user_id, target, level, plan_text, safety_notes, plan_json
            )

        else:
            logger.warning("confirm_task: 未知 domain=%s,跳过落库", domain)

    return saved


# ============================================================
# 后台 worker
# ============================================================

def _update_progress(task_id: int, pct: int, message: str) -> None:
    with get_connection() as conn:
        conn.execute(
            "UPDATE plan_tasks SET progress_pct = ?, progress_message = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (int(pct), message[:200], task_id),
        )


def _mark_succeeded(task_id: int, result: dict[str, Any]) -> None:
    with get_connection() as conn:
        conn.execute(
            "UPDATE plan_tasks SET status = 'succeeded', progress_pct = 100, "
            "progress_message = '生成完成,等待确认', result_json = ?, "
            "finished_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ?",
            (json.dumps(result, ensure_ascii=False), task_id),
        )


def _mark_failed(task_id: int, error: str) -> None:
    with get_connection() as conn:
        conn.execute(
            "UPDATE plan_tasks SET status = 'failed', progress_message = '生成失败', "
            "error_message = ?, finished_at = CURRENT_TIMESTAMP, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (error[:500], task_id),
        )


def _run_worker_safe(task_id: int) -> None:
    """线程入口:包裹 _run_worker,保证异常一定落库为 failed 并释放 running 槽位。"""
    try:
        _run_worker(task_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception("plan task %s worker crashed: %s", task_id, exc)
        _mark_failed(task_id, f"后台任务异常: {exc}")
    finally:
        with _running_lock:
            _running_task_ids.discard(task_id)


def _build_generator(plan_type: str, user_id: int, params: dict[str, Any]):
    """按 plan_type 构建对应的 generator(延迟 import 避免循环依赖)。

    单领域任务统一走 plan_registry + HealthContext,从而自动获得手术/伤病
    安全门(曾有 bug:此处 fitness 分支只传 injuries,漏掉手术史)。
    comprehensive 仍委托 plan_orchestrator(它内部也用同一套 registry)。
    """
    if plan_type == "comprehensive":
        from services.plan_orchestrator import generate_plan_stream

        return generate_plan_stream(
            user_id,
            scenario_description=params.get("scenario_description", ""),
            user_intent=params.get("user_intent", ""),
            selected_domains=params.get("selected_domains") or ["diet"],
        )

    if plan_type in DOMAIN_LABELS:
        from services.health_context import build_health_context
        from services.plan_registry import run_stream
        from services.plan_request import PlanRequest

        scenario = params.get("scenario_description", "")
        health = build_health_context(user_id, scenario=scenario)
        req = PlanRequest(
            user_id=user_id,
            domain=plan_type,
            health=health,
            scenario=scenario,
            user_intent=params.get("user_intent", ""),
            domain_options={
                k: v
                for k, v in params.items()
                if k not in ("scenario_description", "user_intent", "selected_domains")
            },
        )
        return run_stream(req)

    raise ValueError(f"未知 plan_type: {plan_type}")


def _derive_title(domain: str, plan_json: dict[str, Any], fallback: str = "") -> str:
    if domain == "fitness":
        return plan_json.get("goal") or fallback or "健身计划"
    if domain == "diet":
        return plan_json.get("header_summary") or fallback or "饮食计划"
    if domain == "rehab":
        target = plan_json.get("target_condition") or fallback or "康复计划"
        phase = plan_json.get("phase")
        return f"{target} ({phase})" if phase else target
    if domain == "posture":
        target = plan_json.get("target_condition") or fallback or "体态调整"
        level = plan_json.get("training_level")
        return f"{target} [{level}]" if level else target
    return fallback or domain


def _normalize_single(plan_type: str, done: dict[str, Any]) -> dict[str, Any]:
    """单领域 done payload → result_json。ok=False 抛 ValueError 让任务 failed。"""
    if done.get("ok") is False:
        raise ValueError(done.get("reason") or "生成失败")

    plan_json = done.get("plan_json") or {}
    title = _derive_title(plan_type, plan_json, done.get("target_condition", ""))
    item = {
        "domain": plan_type,
        "label": DOMAIN_LABELS.get(plan_type, plan_type),
        "title": title,
        "plan_text": done.get("plan_text", ""),
        "safety_notes": done.get("safety_notes", ""),
        "plan_json": plan_json,
    }
    return {"items": [item], "cross_links": []}


def _normalize_comprehensive(done: dict[str, Any]) -> dict[str, Any]:
    """综合 done payload → result_json。全部失败则抛 ValueError。"""
    results = done.get("results") or {}
    items: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []

    for domain, result in results.items():
        if not result.get("ok", False):
            failures.append(
                {"domain": domain, "reason": result.get("reason") or "生成失败"}
            )
            continue
        plan_json = result.get("plan_json") or {}
        items.append(
            {
                "domain": domain,
                "label": DOMAIN_LABELS.get(domain, domain),
                "title": _derive_title(domain, plan_json),
                "plan_text": result.get("plan_text", ""),
                "safety_notes": result.get("safety_notes", ""),
                "plan_json": plan_json,
            }
        )

    if not items:
        reasons = "; ".join(f"{f['domain']}:{f['reason']}" for f in failures)
        raise ValueError(f"所有领域均生成失败: {reasons}")

    return {
        "items": items,
        "failures": failures,
        "cross_links": done.get("cross_links") or [],
    }


def _run_worker(task_id: int) -> None:
    """同步耗尽 generator,把进度/结果写回 plan_tasks。"""
    # 重新从 DB 读任务(线程内不共享连接/对象)。
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM plan_tasks WHERE id = ?", (task_id,)
        ).fetchone()
    task = _row_to_task(row)
    if task is None:
        return
    plan_type = task["plan_type"]
    user_id = int(task["user_id"])
    params = task.get("params") or {}

    generator = _build_generator(plan_type, user_id, params)

    done_payload: dict[str, Any] | None = None
    for event in generator:
        etype = event[0]
        if etype in ("step_start", "domain_start"):
            # (etype, key/domain, pct, message)
            _, _, pct, message = event
            _update_progress(task_id, pct, message)
        elif etype in ("step_done", "domain_done"):
            # (etype, key/domain, pct, message, duration_or_result)
            _update_progress(task_id, event[2], event[3])
        elif etype == "step_error":
            _, _, pct, message, reason = event
            _update_progress(task_id, pct, f"{message}:{reason}")
        elif etype == "done":
            done_payload = event[1]

    if done_payload is None:
        _mark_failed(task_id, "生成流程未返回结果")
        return

    try:
        if plan_type == "comprehensive":
            result = _normalize_comprehensive(done_payload)
        else:
            result = _normalize_single(plan_type, done_payload)
    except ValueError as exc:
        # ok=False / 全领域失败等业务性失败
        _mark_failed(task_id, str(exc))
        return

    _mark_succeeded(task_id, result)


# ============================================================
# 僵尸任务清理(启动兜底)
# ============================================================

def sweep_stale_tasks(timeout_minutes: int = 30) -> int:
    """把超过 N 分钟仍 pending/running 的任务标记为 failed。

    用途:server 重启后,daemon 线程随旧进程消失,残留的 running 记录
    会永久卡住。启动时调一次,提示用户重新生成。
    返回受影响行数。
    """
    # SQLite CURRENT_TIMESTAMP 是 naive UTC 文本('YYYY-MM-DD HH:MM:SS'),
    # 这里也用 naive UTC,保证字符串比较语义正确。
    cutoff = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=timeout_minutes)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    with get_connection() as conn:
        cursor = conn.execute(
            "UPDATE plan_tasks SET status = 'failed', "
            "error_message = '任务因服务重启中断,请重新生成', "
            "finished_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP "
            "WHERE status IN ('pending','running') AND updated_at < ?",
            (cutoff,),
        )
        return cursor.rowcount
