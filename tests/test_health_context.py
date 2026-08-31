"""HealthContext 测试:一次构建拿到档案+记录+派生禁忌。"""

from __future__ import annotations

import pytest

from services.fitness_rule_engine import MovementConstraint
from services.health_context import build_health_context


@pytest.fixture
def user_id(isolated_ui_environment) -> int:
    from services import auth_service
    return int(auth_service.register("carol", "Test1234")["id"])


def test_build_loads_profile_and_derives_constraints(user_id):
    from services.profile_service import save_profile

    save_profile(user_id, {"surgery_history": "三个月前半月板缝合手术"})
    ctx = build_health_context(user_id)

    assert ctx.profile.get("surgery_history")
    assert isinstance(ctx.records, list)
    patterns = {c.pattern for c in ctx.surgical_constraints}
    assert "no_loaded_squat" in patterns
    assert all(isinstance(c, MovementConstraint) for c in ctx.surgical_constraints)


def test_contraindications_split(user_id):
    from services.profile_service import save_profile

    save_profile(user_id, {"contraindications": "负重深蹲;高冲击有氧"})
    ctx = build_health_context(user_id)
    assert "负重深蹲" in ctx.contraindications
    assert "高冲击有氧" in ctx.contraindications


def test_prior_rehab_plans_lazy_loaded(user_id):
    """prior_rehab_plans 是惰性的,首次访问才查库且不报错。"""
    ctx = build_health_context(user_id)
    assert ctx.prior_rehab_plans == []


def test_registry_fitness_passes_precomputed_constraints(user_id, monkeypatch):
    """plan_registry 必须把 HealthContext.surgical_constraints 透传给 fitness_service。

    回归断点:曾出现编排器构建了禁忌但 registry 只传 profile,fitness_service
    又重新查库派生,导致共享安全门形同虚设。这里给一个空 profile(自派生会得到
    空约束),但 HealthContext 里塞入一条硬禁忌,若透传生效则整体拒绝。
    """
    from services import fitness_service
    from services.fitness_rule_engine import MovementConstraint
    from services.health_context import HealthContext
    from services.plan_registry import run_stream
    from services.plan_request import PlanRequest

    captured = {}

    def fake_stream(user_id_arg, profile, options):
        # 只捕获 options,验证预计算约束透传到了 service 层
        captured["constraints"] = options.get("constraints")
        captured["scenario"] = options.get("scenario_description")
        yield ("done", {"ok": True, "goal": "x", "plan_text": "ok", "plan_json": {}})

    monkeypatch.setattr(fitness_service, "generate_plan_stream", fake_stream)

    ctx = HealthContext(
        user_id=user_id,
        profile={},  # 空档案:若 service 自派生将得到 []
        records=[],
        surgical_constraints=[
            MovementConstraint(
                body_part="knee",
                pattern="overall_block_weight_training",
                reason="术后急性期测试",
                severity="hard_block",
                source="test",
            )
        ],
        scenario="半月板术后 1 周",
    )
    req = PlanRequest(
        user_id=user_id, domain="fitness", health=ctx, scenario=ctx.scenario, user_intent=""
    )

    final = None
    for event in run_stream(req):
        if event[0] == "done":
            final = event[1]

    assert final is not None
    # 关键断言:预计算约束确实透传,而不是让 service 重新查库(空 profile 会得 [])
    assert captured["constraints"] == ctx.surgical_constraints
    assert captured["scenario"] == ctx.scenario
