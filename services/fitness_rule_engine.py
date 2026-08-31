"""健身安全门:在调 LLM 前后用硬规则约束负重训练。

为什么是一个独立的深模块
------------------------
fitness 是唯一会推荐负重动作(深蹲、跳跃、弓步)的领域,却长期只靠 LLM
读一句 ``injuries`` 文本自觉规避——用户档案有"三个月前半月板缝合"仍会被
推荐哑铃下蹲。rehab/posture 有候选动作库从源头限制,fitness 的动作是
LLM 自由文本,无法那样做,所以这里用两道闸:

1. **调 LLM 前**:从 ``surgery_history`` / ``injuries`` / ``contraindications``
   / 场景描述派生出 ``MovementConstraint``,渲染成硬性禁忌文本注入 prompt。
2. **LLM 返回后**:扫描 ``days[].exercises`` 自由文本,命中硬禁忌就剔除;
   术后早期等高危情形直接整体拒绝(返回 ``action="reject"``)。

纯函数、无 DB、无 LLM、不 import streamlit——可在后台线程和 Agent 工具里安全调用。
康复阶段/condition 的推断复用 ``services.rehab_protocol_service`` 的正则能力。

Java 开发者注意
---------------
- ``@dataclass`` 类似 Java 的 record,自动生成 ``__init__``/``__eq__``。
- 模块级常量 dict 是"规则表",等价于 Java 里的静态查找表。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from services.rehab_protocol_service import (
    infer_condition_from_text,
    infer_time_since_event_weeks,
    phase_from_weeks,
)

Severity = Literal["hard_block", "caution"]


@dataclass
class MovementConstraint:
    """一条派生出来的运动限制。"""

    body_part: str  # knee / lumbar_spine / shoulder / ankle ...
    pattern: str  # 模式 id,见 _PATTERNS
    reason: str  # 人话原因,会展示给用户和写进 prompt
    severity: Severity = "hard_block"
    source: str = ""  # 来源字段,便于审计:surgery_history / injuries / ...


@dataclass
class FitnessScreen:
    """安全门对一份计划的裁决结果。"""

    action: Literal["allow", "filter", "reject"]
    constraints: list[MovementConstraint] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    blocked_phrases: list[str] = field(default_factory=list)


# ============================================================
# 禁忌模式表:pattern id -> (中文标签, 命中自由文本的关键词)
# ============================================================
# 关键词只匹配"模式词"而非具体动作名(深蹲/跳跃/弓步),保守宁漏勿误杀。
_PATTERNS: dict[str, dict[str, Any]] = {
    "no_loaded_squat": {
        "label": "负重深蹲/下蹲类动作(杠铃深蹲、哑铃深蹲、负重蹲起等)",
        "keywords": ("深蹲", "下蹲", "蹲起", "颈前蹲", "颈后蹲", "哈克蹲"),
    },
    "no_deep_knee_flexion_loaded": {
        "label": "屈膝超过 90° 的负重动作",
        "keywords": ("深蹲", "箭步蹲", "弓步蹲", "保加利亚分腿蹲", "分腿蹲"),
    },
    "no_high_impact": {
        "label": "高冲击动作(跳跃、跑跳、box jump、波比跳等)",
        "keywords": (
            "跳", "跃", "波比", "burpee", "box jump", "高抬腿跑", "冲刺跑", "跳绳"
        ),
    },
    "no_loaded_lunge": {
        "label": "负重弓步/箭步蹲类动作",
        "keywords": ("弓步", "箭步", "分腿蹲", "保加利亚"),
    },
    "no_loaded_spine_flexion": {
        "label": "负重脊柱屈曲/扭转动作(硬拉、负重卷腹转体等)",
        "keywords": ("硬拉", "罗马尼亚硬拉", "直腿硬拉", "负重体侧屈", "负重转体", "仰卧起坐"),
    },
    "no_overhead_load_upper": {
        "label": "肩袖术后早期的过头举铁动作",
        "keywords": ("颈后推举", "过头举", "挺举", "抓举", "倒立撑"),
    },
}


# 每个 (condition, phase) 下要 hard_block 的 pattern。
# 不在表内的 phase 视为可解除(留给 strengthening 期)。
# acute 一律整体拒绝(见 _overall_block),这里列的是 subacute/recovery 的硬禁忌。
_CONDITION_PHASE_BLOCKS: dict[str, dict[str, list[str]]] = {
    "meniscus_repair": {
        "subacute": [
            "no_loaded_squat",
            "no_deep_knee_flexion_loaded",
            "no_high_impact",
            "no_loaded_lunge",
        ],
        "recovery": [
            "no_loaded_squat",
            "no_deep_knee_flexion_loaded",
            "no_high_impact",
            "no_loaded_lunge",
        ],
        # strengthening:只保留高冲击警惕,可逐步负重
        "strengthening": ["no_high_impact"],
    },
    "meniscus_partial_meniscectomy": {
        "subacute": ["no_high_impact", "no_loaded_lunge"],
        "recovery": ["no_high_impact"],
        "strengthening": [],
    },
    "acl_reconstruction": {
        "subacute": [
            "no_loaded_squat",
            "no_deep_knee_flexion_loaded",
            "no_high_impact",
            "no_loaded_lunge",
        ],
        "recovery": [
            "no_loaded_squat",
            "no_high_impact",
            "no_loaded_lunge",
        ],
        "strengthening": ["no_high_impact"],
    },
    "ankle_sprain": {
        "subacute": ["no_high_impact", "no_loaded_lunge"],
        "recovery": ["no_high_impact"],
        "strengthening": [],
    },
    "lumbar_disc_herniation": {
        "acute": ["no_loaded_spine_flexion"],
        "subacute": ["no_loaded_spine_flexion"],
        "recovery": ["no_loaded_spine_flexion"],
        "strengthening": ["no_loaded_spine_flexion"],
    },
    "low_back_pain": {
        "acute": ["no_loaded_spine_flexion"],
        "subacute": ["no_loaded_spine_flexion"],
        "recovery": ["no_loaded_spine_flexion"],
        "strengthening": [],
    },
    "rotator_cuff_repair": {
        "subacute": ["no_overhead_load_upper"],
        "recovery": ["no_overhead_load_upper"],
        "strengthening": ["no_overhead_load_upper"],
    },
}

# 整体禁止负重训练的 condition+phase(术后/急性期):直接 reject 整个健身计划。
_OVERALL_BLOCK_PHASES: dict[str, set[str]] = {
    "meniscus_repair": {"acute"},
    "meniscus_partial_meniscectomy": {"acute"},
    "acl_reconstruction": {"acute"},
    "rotator_cuff_repair": {"acute", "subacute"},
    "ankle_sprain": {"acute"},
    "lumbar_disc_herniation": {"acute"},
    "low_back_pain": {"acute"},
}

_BODY_PART_BY_CONDITION = {
    "meniscus_repair": "knee",
    "meniscus_partial_meniscectomy": "knee",
    "acl_reconstruction": "knee",
    "ankle_sprain": "ankle",
    "lumbar_disc_herniation": "lumbar_spine",
    "low_back_pain": "lumbar_spine",
    "rotator_cuff_repair": "shoulder",
}


# ============================================================
# 派生约束(调 LLM 前)
# ============================================================

def _derive_from_text(
    text: str, source: str
) -> tuple[str | None, int | None, str, list[MovementConstraint]]:
    """从一段文本(手术史/伤病/场景)推断 condition+phase 并产出约束。

    返回 (condition, weeks, phase, constraints)。识别不到 condition 返回
    (None, None, "", [])。
    """
    if not text:
        return None, None, "", []

    condition = infer_condition_from_text(text)
    if not condition:
        return None, None, "", []

    weeks, _time_reason = infer_time_since_event_weeks(text)
    phase = phase_from_weeks(condition, weeks)
    body_part = _BODY_PART_BY_CONDITION.get(condition, "unknown")

    time_desc = f"约 {weeks} 周" if weeks is not None else "时间不明(按最保守阶段)"
    constraints: list[MovementConstraint] = []

    # 整体硬阻断阶段:加一条 sentinel pattern
    if phase in _OVERALL_BLOCK_PHASES.get(condition, set()):
        constraints.append(
            MovementConstraint(
                body_part=body_part,
                pattern="overall_block_weight_training",
                reason=(
                    f"检测到{condition}术后/急性期({time_desc},{phase}),"
                    "不应自行进行负重健身训练,需先完成康复并经专业评估"
                ),
                severity="hard_block",
                source=source,
            )
        )
        return condition, weeks, phase, constraints

    for pattern_id in _CONDITION_PHASE_BLOCKS.get(condition, {}).get(phase, []):
        label = _PATTERNS.get(pattern_id, {}).get("label", pattern_id)
        constraints.append(
            MovementConstraint(
                body_part=body_part,
                pattern=pattern_id,
                reason=f"{condition} 术后 {time_desc}({phase}),禁止 {label}",
                severity="hard_block",
                source=source,
            )
        )

    return condition, weeks, phase, constraints


def derive_constraints(
    profile: dict[str, Any],
    records: list[dict[str, Any]] | None = None,
    scenario: str = "",
) -> list[MovementConstraint]:
    """从档案 + 医疗记录 + 临时场景派生健身运动约束(纯规则,无 LLM)。

    取最严格的一组:任意来源命中整体阻断即整体阻断;否则合并所有 hard_block。
    """
    surgery = (profile.get("surgery_history") or "").strip()
    injuries = (profile.get("injuries") or "").strip()
    contraindications = (profile.get("contraindications") or "").strip()
    scenario = (scenario or "").strip()

    all_constraints: list[MovementConstraint] = []
    overall_block = False

    sources = [
        (surgery, "surgery_history"),
        (injuries, "injuries"),
        (contraindications, "contraindications"),
        (scenario, "scenario"),
    ]

    # 医疗记录摘要里也可能带手术/伤情关键词
    for r in records or []:
        snippet = " ".join(
            str(r.get(k) or "") for k in ("title", "ai_summary", "risk_notes")
        )
        if snippet.strip():
            sources.append((snippet, f"medical_record_#{r.get('id', '')}"))

    for text, source in sources:
        _, _, phase, constraints = _derive_from_text(text, source)
        if not constraints:
            continue
        if any(c.pattern == "overall_block_weight_training" for c in constraints):
            overall_block = True
        all_constraints.extend(constraints)

    # 去重(同 pattern+body_part 留一条,source 合并)
    deduped: dict[tuple[str, str], MovementConstraint] = {}
    for c in all_constraints:
        key = (c.body_part, c.pattern)
        if key not in deduped:
            deduped[key] = c
    result = list(deduped.values())

    # 任意来源整体阻断 → 只保留 overall_block 一条,避免给出矛盾的局部禁忌
    if overall_block:
        return [c for c in result if c.pattern == "overall_block_weight_training"]
    return result


def overall_blocked(constraints: list[MovementConstraint]) -> bool:
    return any(c.pattern == "overall_block_weight_training" for c in constraints)


# ============================================================
# 体态不对称 → 健身单侧训练指导(正向指令,不是禁忌)
# ============================================================

# body_part 英文 → 中文展示名
_ASYM_PART_ZH = {
    "chest": "胸部",
    "back": "背部",
    "shoulder": "肩部",
    "arm": "手臂",
    "bicep": "肱二头肌",
    "tricep": "肱三头肌",
    "trap": "斜方肌",
    "calf": "小腿",
    "quad": "股四头肌",
    "glute": "臀部",
    "forearm": "前臂",
}

_SIDE_ZH = {"left": "左", "right": "右", "unknown": ""}


def derive_asymmetry_guidance(
    asymmetry_findings: list[dict[str, Any]] | None,
) -> str | None:
    """从已确认的左右不对称研判,派生给健身 LLM 的确定性单侧训练指令。

    这是**正向训练指令**(加量弱侧/谨慎加载),不是 MovementConstraint 禁忌,
    因此单独成函数、不混入硬禁忌门。按 likely_cause 分类确定性地生成文案:

    - training_imbalance:弱侧(underdeveloped_side)先做、组数 +1,强侧不超额。
    - post_surgical_or_injury:不盲目加量,谨慎负重,与康复协调。
    - medical_concern / indeterminate / normal_handedness:不给训练指令(返回 None)。
      medical_concern 的安全提示由红灯/安全提示层处理,不在这里伪装成训练建议。

    参数为已确认的不对称列表(每项含 body_part/underdeveloped_side/likely_cause/...)。
    无有效指令时返回 None。
    """
    if not asymmetry_findings:
        return None

    lines: list[str] = []
    for a in asymmetry_findings:
        cause = a.get("likely_cause")
        part = _ASYM_PART_ZH.get(str(a.get("body_part", "")).lower(), str(a.get("body_part", "该部位")))
        weaker = _SIDE_ZH.get(a.get("underdeveloped_side"), "")

        if cause == "training_imbalance" and weaker:
            lines.append(
                f"- 【单侧不平衡修正】{part} {weaker}侧欠发达(较大侧为对侧):"
                f"所有双侧动作(卧推/划船/肩推等)先从{weaker}侧开始,"
                f"{weaker}侧组数 +1,强侧不要超额以追平两侧;"
                f"优先安排{weaker}侧单侧动作(如单臂哑铃卧推/单臂划船/单臂推举),"
                f"避免只练强侧。"
            )
        elif cause == "post_surgical_or_injury":
            lines.append(
                f"- 【伤病相关不对称】{part} 不对称与手术/旧伤相关:"
                f"不要对强侧或弱侧盲目加量,负重动作需谨慎、先与康复计划协调,"
                f"出现疼痛立即停止并咨询物理治疗师。"
            )
        # normal_handedness / indeterminate / medical_concern → 不输出训练指令

    if not lines:
        return None
    header = "以下左右不对称已由体态评估确认,必须在本周训练中体现:"
    return header + "\n" + "\n".join(lines)


def build_forbidden_text(constraints: list[MovementConstraint]) -> str:
    """渲染成注入 fitness prompt 的硬性禁忌文本。"""
    if not constraints:
        return "(无)"
    if overall_blocked(constraints):
        return "【禁止生成负重训练计划】用户处于术后/急性期,不得安排任何负重健身动作。"
    lines = ["以下动作类别绝对禁止出现在每天的训练动作中,违反即不合格:"]
    for c in constraints:
        if c.severity == "hard_block" and c.pattern in _PATTERNS:
            lines.append(f"- {_PATTERNS[c.pattern]['label']}")
    lines.append("只能安排不触犯上述禁忌的安全替代动作(如上肢、核心稳定、低冲击有氧)。")
    return "\n".join(lines)


# ============================================================
# 校验 LLM 输出(调 LLM 后)
# ============================================================

def _iter_exercise_texts(plan_json: dict[str, Any]):
    """产出 (day_index, exercise_str) 供扫描,覆盖 days[].exercises。"""
    for d_idx, day in enumerate(plan_json.get("days") or []):
        for ex in day.get("exercises") or []:
            if isinstance(ex, str) and ex.strip():
                yield d_idx, ex.strip()


def _match_patterns(text: str, pattern_ids: list[str]) -> list[str]:
    """返回文本命中的 pattern id 列表。"""
    low = text.lower()
    hit = []
    for pid in pattern_ids:
        kws = _PATTERNS.get(pid, {}).get("keywords", ())
        if any(kw.lower() in low for kw in kws):
            hit.append(pid)
    return hit


def validate_plan(
    plan_json: dict[str, Any],
    constraints: list[MovementConstraint],
) -> FitnessScreen:
    """对 LLM 产出的 fitness plan_json 做后验拦截。

    - 整体阻断阶段 → action="reject"。
    - 命中硬禁忌的动作从 days[].exercises 中剔除并补进 avoided_exercises;
      若某天被清空或剩余动作过少,action="reject"(计划已不成立)。
    - 否则清洗后 action="filter"(有剔除)或 "allow"。
    """
    if not plan_json:
        return FitnessScreen(action="allow", constraints=constraints)

    hard_patterns = [
        c.pattern
        for c in constraints
        if c.severity == "hard_block" and c.pattern in _PATTERNS
    ]
    reasons = [c.reason for c in constraints if c.severity == "hard_block"]

    if overall_blocked(constraints):
        return FitnessScreen(
            action="reject",
            constraints=constraints,
            reasons=reasons,
            blocked_phrases=[],
        )

    if not hard_patterns:
        return FitnessScreen(action="allow", constraints=constraints)

    avoided = list(plan_json.get("avoided_exercises") or [])
    blocked_phrases: list[str] = []
    removed_any = False

    days = plan_json.get("days") or []
    for day in days:
        kept: list[str] = []
        for ex in day.get("exercises") or []:
            if not isinstance(ex, str):
                kept.append(ex)
                continue
            hits = _match_patterns(ex, hard_patterns)
            if hits:
                blocked_phrases.append(ex)
                if ex not in avoided:
                    avoided.append(ex)
                removed_any = True
            else:
                kept.append(ex)
        day["exercises"] = kept

    # 某天被清空 → 计划残缺,整体拒绝比给空天更安全
    emptied_days = [
        idx for idx, day in enumerate(days) if not (day.get("exercises") or [])
    ]

    if removed_any:
        plan_json["avoided_exercises"] = avoided
        plan_json["safety_screen"] = {
            "removed_exercises": blocked_phrases,
            "reasons": reasons,
        }

    if emptied_days:
        return FitnessScreen(
            action="reject",
            constraints=constraints,
            reasons=reasons
            + [f"剔除禁忌动作后第 {idx + 1} 天无安全动作可安排" for idx in emptied_days],
            blocked_phrases=blocked_phrases,
        )

    return FitnessScreen(
        action="filter" if removed_any else "allow",
        constraints=constraints,
        reasons=reasons,
        blocked_phrases=blocked_phrases,
    )
