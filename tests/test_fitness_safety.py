"""健身安全门回归测试。

核心事故:用户档案有"三个月前半月板缝合手术史",综合/健身计划仍推荐
哑铃下蹲。这些测试锁死:
- 手术史被规则引擎派生成 knee 相关 hard_block;
- 术后早期整体拒绝;
- LLM 输出含负重深蹲/跳跃时被后验拦截或剔除;
- 安全门在 fitness_service 层生效(覆盖编排/任务/Agent 工具三条入口)。
"""

from __future__ import annotations

import pytest

from services import fitness_service
from services.fitness_rule_engine import (
    build_forbidden_text,
    derive_constraints,
    overall_blocked,
    validate_plan,
)


# ============================================================
# 纯规则:derive_constraints
# ============================================================

class TestDeriveConstraints:
    def test_meniscus_repair_3_months_blocks_knee_loaded_movements(self):
        """报告中的事故案例:三个月前半月板缝合 → 禁止负重深蹲/跳跃。"""
        profile = {"surgery_history": "三个月前进行了半月板缝合手术"}
        constraints = derive_constraints(profile)

        patterns = {c.pattern for c in constraints}
        assert "no_loaded_squat" in patterns
        assert "no_high_impact" in patterns
        assert all(c.body_part == "knee" for c in constraints)
        assert all(c.severity == "hard_block" for c in constraints)
        # 12 周属于 recovery,不应整体拒绝(仍可给安全替代)
        assert not overall_blocked(constraints)

    def test_post_op_1_week_overall_blocked(self):
        profile = {"surgery_history": "1周前半月板缝合手术"}
        constraints = derive_constraints(profile)
        assert overall_blocked(constraints)

    def test_acl_early_phase_blocks(self):
        profile = {"surgery_history": "ACL 重建术后 3 周"}
        constraints = derive_constraints(profile)
        patterns = {c.pattern for c in constraints}
        assert "no_loaded_squat" in patterns
        assert "no_high_impact" in patterns

    def test_no_surgery_history_no_constraints(self):
        profile = {"injuries": "无", "surgery_history": ""}
        assert derive_constraints(profile) == []

    def test_injuries_field_also_derives_constraints(self):
        """伤病字段里写了同样信息也要能识别(不只靠手术史)。"""
        profile = {"injuries": "右膝半月板缝合术后一个月"}
        constraints = derive_constraints(profile)
        assert any(c.pattern == "no_loaded_squat" for c in constraints)

    def test_scenario_text_considered(self):
        """临时场景描述(可能比档案更新)也参与判定。"""
        profile = {}
        constraints = derive_constraints(
            profile, scenario="右膝半月板修复术后第 4 周"
        )
        assert any(c.pattern == "no_loaded_squat" for c in constraints)

    def test_forbidden_text_mentions_squat(self):
        profile = {"surgery_history": "三个月前半月板缝合手术"}
        text = build_forbidden_text(derive_constraints(profile))
        assert "深蹲" in text
        assert "跳" in text


# ============================================================
# 后验:validate_plan
# ============================================================

def _plan_with_exercises(exercises_per_day):
    return {
        "goal": "增肌",
        "days": [
            {"day": f"Day {i + 1}", "focus": "力量", "exercises": exs, "duration_minutes": 40}
            for i, exs in enumerate(exercises_per_day)
        ],
        "avoided_exercises": [],
    }


class TestValidatePlan:
    def test_removes_loaded_squat(self):
        constraints = derive_constraints(
            {"surgery_history": "三个月前半月板缝合手术"}
        )
        plan = _plan_with_exercises([
            ["哑铃深蹲 4组10次", "坐姿肩推 4组12次", "平板支撑 3组60秒"],
        ])
        screen = validate_plan(plan, constraints)
        assert screen.action in ("filter", "reject")
        all_ex = " ".join(
            " ".join(d["exercises"]) for d in plan["days"]
        )
        assert "深蹲" not in all_ex
        assert any("深蹲" in a for a in plan["avoided_exercises"])

    def test_removes_jump(self):
        constraints = derive_constraints(
            {"surgery_history": "三个月前半月板缝合手术"}
        )
        plan = _plan_with_exercises([["跳箱 4组", "哑铃划船"]])
        validate_plan(plan, constraints)
        all_ex = " ".join(" ".join(d["exercises"]) for d in plan["days"])
        assert "跳" not in all_ex

    def test_upper_body_only_passes(self):
        constraints = derive_constraints(
            {"surgery_history": "三个月前半月板缝合手术"}
        )
        plan = _plan_with_exercises([
            ["坐姿肩推", "哑铃划船", "平板支撑"],
        ])
        screen = validate_plan(plan, constraints)
        assert screen.action == "allow"

    def test_overall_block_rejects(self):
        constraints = derive_constraints(
            {"surgery_history": "1周前半月板缝合手术"}
        )
        plan = _plan_with_exercises([["坐姿肩推"]])
        screen = validate_plan(plan, constraints)
        assert screen.action == "reject"

    def test_emptied_day_rejects(self):
        """某天所有动作都是禁忌被清空 → 计划残缺,整体拒绝。"""
        constraints = derive_constraints(
            {"surgery_history": "三个月前半月板缝合手术"}
        )
        plan = _plan_with_exercises([
            ["哑铃深蹲", "跳跃弓步"],  # 全是禁忌
        ])
        screen = validate_plan(plan, constraints)
        assert screen.action == "reject"


# ============================================================
# service 层集成:安全门对三条入口都生效
# ============================================================

@pytest.fixture
def user_id(isolated_ui_environment) -> int:
    from services import auth_service
    return int(auth_service.register("bob", "Test1234")["id"])


def _set_profile(user_id, **fields):
    from services.profile_service import save_profile
    save_profile(user_id, fields)


def _run_to_done(user_id, profile, options):
    final = None
    for event in fitness_service.generate_plan_stream(user_id, profile, options):
        if event[0] == "done":
            final = event[1]
    return final


class TestFitnessServiceSafetyGate:
    def test_post_op_early_returns_ok_false_without_llm(self, user_id, monkeypatch):
        """术后早期即使不调 LLM,也必须 ok=False(整体拒绝)。"""
        monkeypatch.setattr(fitness_service, "is_llm_available", lambda: False)
        _set_profile(user_id, surgery_history="1周前半月板缝合手术")
        from services.profile_service import get_profile
        profile = get_profile(user_id)

        result = _run_to_done(user_id, profile, {"goal": "增肌"})
        assert result["ok"] is False
        assert result["plan_text"] == ""
        assert "康复" in result["safety_notes"] or "评估" in result["safety_notes"]

    def test_llm_output_with_squat_gets_filtered_or_rejected(self, user_id, monkeypatch):
        """模拟 LLM 不听话输出哑铃深蹲 → service 后验拦截。"""
        monkeypatch.setattr(fitness_service, "is_llm_available", lambda: True)

        class _FakePlan:
            def model_dump(self):
                # model_dump() 必须返回纯 dict(含 days 为 dict 列表)
                return {
                    "goal": "增肌",
                    "weekly_summary": "下肢为主",
                    "days": [
                        {
                            "day": "Day 1",
                            "focus": "下肢",
                            "exercises": ["哑铃深蹲 4组10次", "坐姿肩推 4组12次"],
                            "duration_minutes": 40,
                        }
                    ],
                    "safety_notes": "注意安全",
                    "avoided_exercises": [],
                }

        import agents.chains.fitness_plan_chain as chain_mod
        monkeypatch.setattr(chain_mod, "run_fitness_plan", lambda profile, options: _FakePlan())

        _set_profile(user_id, surgery_history="三个月前半月板缝合手术")
        from services.profile_service import get_profile
        profile = get_profile(user_id)

        result = _run_to_done(user_id, profile, {"goal": "增肌"})
        # 深蹲不得出现在"每日安排"里(可以出现在"主动规避动作"清单中)
        plan_json = result.get("plan_json") or {}
        day_exercises = " ".join(
            " ".join(d.get("exercises", [])) for d in plan_json.get("days", [])
        )
        assert "深蹲" not in day_exercises
        # 要么被剔除(filter 后仍成功),要么被整体拒绝
        if result.get("ok") is False:
            assert "康复" in result["safety_notes"] or "禁忌" in result["safety_notes"]
        else:
            assert any("深蹲" in a for a in plan_json.get("avoided_exercises", []))
            assert "剔除" in result["safety_notes"]

    def test_no_surgery_history_generates_normally(self, user_id, monkeypatch):
        monkeypatch.setattr(fitness_service, "is_llm_available", lambda: False)
        _set_profile(user_id, fitness_goal="减脂")
        from services.profile_service import get_profile
        profile = get_profile(user_id)

        result = _run_to_done(user_id, profile, {"goal": "减脂"})
        # 无手术史 → 占位方案正常返回(占位路径无 ok 键,视为成功)
        assert result.get("ok", True) is not False
        assert result["plan_text"]
