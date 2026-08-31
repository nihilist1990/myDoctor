"""计划异步任务服务测试(plan_task_service)。

不真起后台线程、不依赖 LLM:
- 直接同步调用内部 ``_run_worker(task_id)`` 耗尽 generator,确定性断言状态;
- 无 LLM 时 diet/fitness 走占位方案仍返回成功(done 不含 ok=False),
  rehab/posture 返回 ok=False → 任务 failed;
- confirm_task 走真实 save_plan 落库到领域计划表。
"""

from __future__ import annotations

import json

import pytest

from services import plan_task_service as pts
from services import auth_service
from storage.db import get_connection


@pytest.fixture
def user_id(isolated_ui_environment) -> int:
    """在隔离 DB 里注册一个真实用户(业务表带 user_id 外键)。"""
    return int(auth_service.register("alice", "Test1234")["id"])


# ============================================================
# 创建 / 幂等
# ============================================================

class TestCreateTask:
    def test_create_and_get(self, user_id):
        task = pts.create_task(user_id, "diet", {"user_intent": "低脂"})
        assert task["status"] == "pending"
        assert task["plan_type"] == "diet"
        assert task["params"] == {"user_intent": "低脂"}

        fetched = pts.get_task(task["id"], user_id)
        assert fetched is not None
        assert fetched["id"] == task["id"]

    def test_create_is_idempotent_while_active(self, user_id):
        t1 = pts.create_task(user_id, "diet", {"user_intent": "第一次"})
        t2 = pts.create_task(user_id, "diet", {"user_intent": "第二次"})
        assert t1["id"] == t2["id"]

    def test_different_plan_type_separate_tasks(self, user_id):
        td = pts.create_task(user_id, "diet", {})
        tf = pts.create_task(user_id, "fitness", {})
        assert td["id"] != tf["id"]
        assert pts.get_active_task(user_id, "diet")["id"] == td["id"]
        assert pts.get_active_task(user_id, "fitness")["id"] == tf["id"]


# ============================================================
# Worker(同步执行,不起线程)
# ============================================================

class TestWorker:
    """用假 generator 注入 _build_generator,不依赖真实 LLM/网络。"""

    @pytest.fixture(autouse=True)
    def _patch_builder(self, monkeypatch):
        def make_fake(done_payload):
            def _fake(plan_type, user_id, params):
                yield ("step_start", "x", 10, "开始")
                yield ("step_done", "x", 50, "进行中", 0.1)
                yield ("done", done_payload)
            return _fake
        self.make_fake = make_fake

    def test_worker_succeeds_and_normalizes_single(self, user_id, monkeypatch):
        done = {
            "ok": True,
            "header_summary": "低脂高蛋白",
            "plan_text": "## 饮食",
            "safety_notes": "遵医嘱",
            "plan_json": {"header_summary": "低脂高蛋白"},
        }
        monkeypatch.setattr(pts, "_build_generator", self.make_fake(done))

        task = pts.create_task(user_id, "diet", {"user_intent": "清淡"})
        pts._run_worker(task["id"])

        result_task = pts.get_task(task["id"], user_id)
        assert result_task["status"] == "succeeded", result_task.get("error_message")
        items = result_task["result"]["items"]
        assert len(items) == 1
        assert items[0]["domain"] == "diet"
        assert items[0]["title"] == "低脂高蛋白"
        assert items[0]["plan_text"] == "## 饮食"

    def test_worker_marks_failed_when_ok_false(self, user_id, monkeypatch):
        done = {"ok": False, "reason": "未启用 LLM"}
        monkeypatch.setattr(pts, "_build_generator", self.make_fake(done))

        task = pts.create_task(
            user_id,
            "posture",
            {"condition": "forward_head_posture", "training_level": "gentle"},
        )
        pts._run_worker(task["id"])

        result_task = pts.get_task(task["id"], user_id)
        assert result_task["status"] == "failed"
        assert "未启用 LLM" in (result_task.get("error_message") or "")

    def test_worker_records_progress(self, user_id, monkeypatch):
        done = {"ok": True, "plan_text": "x", "plan_json": {"goal": "增肌"}}
        monkeypatch.setattr(pts, "_build_generator", self.make_fake(done))

        task = pts.create_task(user_id, "fitness", {"goal": "增肌"})
        pts._run_worker(task["id"])
        result_task = pts.get_task(task["id"], user_id)
        assert result_task["progress_pct"] == 100

    def test_worker_comprehensive_partial_failure(self, user_id, monkeypatch):
        """综合任务部分领域失败:成功的进 items,失败的进 failures,仍 succeeded。"""
        done = {
            "ok": True,
            "results": {
                "diet": {"ok": True, "plan_text": "饮食", "safety_notes": "", "plan_json": {"header_summary": "饮食方向"}},
                "posture": {"ok": False, "reason": "未启用 LLM"},
            },
            "cross_links": [{"domains": "rehab→diet", "message": "抗炎"}],
        }
        monkeypatch.setattr(pts, "_build_generator", self.make_fake(done))

        task = pts.create_task(
            user_id, "comprehensive",
            {"selected_domains": ["diet", "posture"]},
        )
        pts._run_worker(task["id"])

        result_task = pts.get_task(task["id"], user_id)
        assert result_task["status"] == "succeeded"
        result = result_task["result"]
        assert [it["domain"] for it in result["items"]] == ["diet"]
        assert result["failures"][0]["domain"] == "posture"
        assert result["cross_links"][0]["domains"] == "rehab→diet"

    def test_worker_comprehensive_all_failed(self, user_id, monkeypatch):
        done = {
            "ok": True,
            "results": {"rehab": {"ok": False, "reason": "红色信号"}},
        }
        monkeypatch.setattr(pts, "_build_generator", self.make_fake(done))

        task = pts.create_task(user_id, "comprehensive", {"selected_domains": ["rehab"]})
        pts._run_worker(task["id"])
        assert pts.get_task(task["id"], user_id)["status"] == "failed"


# ============================================================
# 确认 / 放弃
# ============================================================

class TestConfirmDiscard:
    @pytest.fixture(autouse=True)
    def _patch_builder(self, monkeypatch):
        def _fake(plan_type, user_id, params):
            yield ("step_start", "x", 10, "开始")
            yield ("done", {
                "ok": True,
                "header_summary": "高蛋白饮食",
                "plan_text": "## 饮食方案",
                "safety_notes": "安全提示",
                "plan_json": {"header_summary": "高蛋白饮食"},
            })
        monkeypatch.setattr(pts, "_build_generator", _fake)

    def _make_succeeded_diet_task(self, user_id: int) -> dict:
        task = pts.create_task(user_id, "diet", {"user_intent": "高蛋白"})
        pts._run_worker(task["id"])
        assert pts.get_task(task["id"], user_id)["status"] == "succeeded"
        return task

    def test_confirm_persists_plan(self, user_id):
        from services.diet_service import list_plans as list_diet_plans

        assert list_diet_plans(user_id) == []

        task = self._make_succeeded_diet_task(user_id)
        confirmed = pts.confirm_task(user_id, task["id"])

        assert confirmed["status"] == "confirmed"
        assert confirmed["finished_at"]
        saved = list_diet_plans(user_id)
        assert len(saved) == 1
        assert saved[0]["plan_text"]

    def test_confirm_twice_raises(self, user_id):
        task = self._make_succeeded_diet_task(user_id)
        pts.confirm_task(user_id, task["id"])
        with pytest.raises(ValueError):
            pts.confirm_task(user_id, task["id"])

    def test_confirm_running_task_raises(self, user_id):
        task = pts.create_task(user_id, "diet", {})
        with get_connection() as conn:
            conn.execute(
                "UPDATE plan_tasks SET status='running' WHERE id=?", (task["id"],)
            )
        with pytest.raises(ValueError):
            pts.confirm_task(user_id, task["id"])

    def test_discard(self, user_id):
        task = self._make_succeeded_diet_task(user_id)
        pts.discard_task(user_id, task["id"])
        assert pts.get_task(task["id"], user_id)["status"] == "discarded"
        # 放弃后允许重新创建
        new_task = pts.create_task(user_id, "diet", {})
        assert new_task["id"] != task["id"]

    def test_discard_does_not_persist(self, user_id):
        from services.diet_service import list_plans as list_diet_plans

        task = self._make_succeeded_diet_task(user_id)
        pts.discard_task(user_id, task["id"])
        assert list_diet_plans(user_id) == []


# ============================================================
# 僵尸任务清理
# ============================================================

class TestSweep:
    def test_sweep_marks_stale_running_failed(self, user_id):
        task = pts.create_task(user_id, "diet", {})
        with get_connection() as conn:
            # 把 updated_at 改成 1 小时前,模拟上次进程崩溃残留
            conn.execute(
                "UPDATE plan_tasks SET status='running', "
                "updated_at=datetime('now','-2 hours') WHERE id=?",
                (task["id"],),
            )

        affected = pts.sweep_stale_tasks(timeout_minutes=30)
        assert affected >= 1
        assert pts.get_task(task["id"], user_id)["status"] == "failed"

    def test_sweep_keeps_recent_running(self, user_id):
        task = pts.create_task(user_id, "diet", {})
        with get_connection() as conn:
            conn.execute(
                "UPDATE plan_tasks SET status='running' WHERE id=?", (task["id"],)
            )
        pts.sweep_stale_tasks(timeout_minutes=30)
        # 刚更新的不应被 sweep
        assert pts.get_task(task["id"], user_id)["status"] == "running"


# ============================================================
# 清除(数据管理页用)
# ============================================================

class TestClear:
    def test_clear_tasks(self, user_id):
        t1 = pts.create_task(user_id, "diet", {})
        t2 = pts.create_task(user_id, "fitness", {})
        assert pts.clear_tasks(user_id) == 2
        assert pts.get_task(t1["id"], user_id) is None
        assert pts.get_task(t2["id"], user_id) is None


# ============================================================
# 回归:第二处 bug —— 任务系统 fitness 分支漏传手术史
# 用真实 _build_generator(registry 路径)+ 真实 worker,不 mock builder。
# ============================================================

class TestFitnessSafetyViaTaskWorker:
    """锁死:单领域 fitness 任务经 plan_task_service 也必须过安全门。"""

    def test_early_postop_fitness_task_fails(self, user_id, monkeypatch):
        """术后早期 → 安全门在 fitness_service 内返回 ok=False → 任务 failed。"""
        from services import fitness_service
        from services.profile_service import save_profile

        monkeypatch.setattr(fitness_service, "is_llm_available", lambda: False)
        save_profile(user_id, {"surgery_history": "1周前半月板缝合手术"})

        task = pts.create_task(user_id, "fitness", {"goal": "增肌"})
        pts._run_worker(task["id"])  # 真实 builder + 真实 worker

        result = pts.get_task(task["id"], user_id)
        assert result["status"] == "failed"
        assert "康复" in (result.get("error_message") or "") or "评估" in (result.get("error_message") or "")

    def test_recovery_phase_fitness_task_succeeds_without_llm(self, user_id, monkeypatch):
        """术后 12 周(恢复期,非整体阻断)→ 占位方案成功,任务 succeeded。"""
        from services import fitness_service
        from services.profile_service import save_profile

        monkeypatch.setattr(fitness_service, "is_llm_available", lambda: False)
        save_profile(user_id, {"surgery_history": "三个月前半月板缝合手术"})

        task = pts.create_task(user_id, "fitness", {"goal": "减脂"})
        pts._run_worker(task["id"])

        result = pts.get_task(task["id"], user_id)
        assert result["status"] == "succeeded", result.get("error_message")
