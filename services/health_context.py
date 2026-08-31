"""权威健康上下文:所有计划生成器共享的用户画像 + 派生安全约束。

这是一个深模块
--------------
接口只有 ``build_health_context(user_id, scenario)`` 一个入口,背后收拢了
原本散在四个 service 和 ``context_enrichment.py`` 里的查库逻辑,以及
手术史/伤病 → 运动禁忌的规则派生。

调用方(编排器、异步任务、Agent 工具、未来的统一生成页)只需要:

    ctx = build_health_context(user_id, scenario)
    ctx.profile            # 完整档案 dict
    ctx.records            # 医疗记录列表
    ctx.surgical_constraints  # 派生的 MovementConstraint(供 fitness 安全门)

好处:
- **Locality**:以后新增一类禁忌(孕期、心脏支架),只改
  ``fitness_rule_engine.derive_constraints`` + 本模块,所有领域立即生效;
  不会再出现"某个 service 漏读 surgery_history"这类字段级 bug。
- **Leverage**:调用方不必知道要查哪几张表、扫哪些字段。

约束派生当前是**纯规则**(见 fitness_rule_engine),不调 LLM;
LLM 辅助细化留作扩展点,默认关闭以避免每次生成都多一次 LLM 调用。

Java 开发者注意
---------------
- ``@dataclass`` 类似 Java record;``field(default=None)`` 是惰性字段。
- 函数内 ``from ... import`` 是延迟导入,用于打破循环依赖(等价于 Java 里
  不在构造期注入,而在方法内查找 bean)。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from services.fitness_rule_engine import MovementConstraint, derive_constraints


@dataclass
class HealthContext:
    """一次计划生成所需的完整用户健康视图。"""

    user_id: int
    profile: dict[str, Any]
    records: list[dict[str, Any]]
    surgical_constraints: list[MovementConstraint] = field(default_factory=list)
    contraindications: list[str] = field(default_factory=list)
    scenario: str = ""
    # 惰性:多数生成不需要拉康复历史,真正用到时才查
    _prior_rehab_plans: list[dict[str, Any]] | None = field(default=None, init=False)

    @property
    def prior_rehab_plans(self) -> list[dict[str, Any]]:
        if self._prior_rehab_plans is None:
            from services.rehab_service import list_plans

            try:
                self._prior_rehab_plans = list_plans(self.user_id)
            except Exception:  # noqa: BLE001
                self._prior_rehab_plans = []
        return self._prior_rehab_plans


def build_health_context(
    user_id: int, scenario: str = ""
) -> HealthContext:
    """加载档案 + 医疗记录,并派生手术/伤病运动约束。

    在编排器里整个流程只构建一次,然后通过 PlanRequest 传给各领域 runner。
    """
    from services.profile_service import get_profile
    from services.record_service import list_records

    profile = get_profile(user_id) or {}
    try:
        records = list_records(user_id)
    except Exception:  # noqa: BLE001
        records = []

    constraints = derive_constraints(profile, records=records, scenario=scenario)

    contra_raw = (profile.get("contraindications") or "").strip()
    contraindications = [c.strip() for c in contra_raw.replace(";", "\n").splitlines() if c.strip()]

    return HealthContext(
        user_id=user_id,
        profile=profile,
        records=records,
        surgical_constraints=constraints,
        contraindications=contraindications,
        scenario=scenario,
    )
