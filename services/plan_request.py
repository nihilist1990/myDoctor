"""统一的计划生成请求载体。

把原本散落在各 ``generate_plan_stream`` 签名里的参数(user_id、profile、
scenario、user_intent、forced_phase、training_level……)收敛到一个对象,
外加一个共享的 :class:`HealthContext`。

这是个**薄数据载体**,不是引擎——各领域流程差异(rehab 5 步 vs fitness 1 步)
保留在各自 runner 里,不强行抽象成声明式 pipeline(那样会变成浅模块)。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from services.health_context import HealthContext

Domain = Literal["rehab", "diet", "fitness", "posture"]


@dataclass
class PlanRequest:
    user_id: int
    domain: Domain
    health: HealthContext
    scenario: str = ""
    user_intent: str = ""
    # 各领域的少数特例参数:
    # rehab:  forced_phase (str|None)
    # posture: condition (str), training_level (str)
    # fitness: goal / weekly_available_days ... (覆盖 profile 默认值)
    domain_options: dict[str, Any] = field(default_factory=dict)
