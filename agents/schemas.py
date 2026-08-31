"""LangChain 结构化输出的 Pydantic schema 集中地。

设计重点
--------
1. 所有 schema 集中在这里,便于在 chain、service、UI 间共享。
2. 每个字段都带 `Field(description=...)`,这段描述会随 schema 一起发给 LLM,
   作为字段含义的提示,直接影响模型输出质量。
3. 使用 Pydantic v2 (LangChain 0.3 默认),与 langchain_core 的 BaseModel 配合最佳。

Java 开发者注意
---------------
- Pydantic `BaseModel` 类似 Java 的 DTO/Record,但内置类型校验、JSON 序列化。
- `Field(description=...)` 类似 OpenAPI 注解 `@Schema(description=...)`。
- `Literal["low", "medium", "high"]` 类似 Java 的枚举约束。
- `list[Item]` 等价于 `List<Item>`,Python 3.9+ 内置语法。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


# ============================================================
# 医疗记录解析
# ============================================================

class AbnormalIndicator(BaseModel):
    """单条异常指标。"""

    name: str = Field(description="指标名称,例如 '总胆固醇'、'空腹血糖'")
    value: str = Field(description="指标数值及单位,例如 '6.2 mmol/L'")
    status: str = Field(description="状态判断,例如 '偏高'、'偏低'、'明显异常'")


class MedicalSummary(BaseModel):
    """医疗记录的结构化摘要。

    所有字段都会进入数据库和 UI 渲染,务必保持精炼、可读。
    """

    summary: str = Field(
        description="1-3 句话的整体摘要,概括这份医疗记录的核心信息"
    )
    key_findings: list[str] = Field(
        default_factory=list,
        description="关键发现列表,每条一句,例如就诊结论、症状要点、医生建议",
    )
    abnormal_indicators: list[AbnormalIndicator] = Field(
        default_factory=list,
        description="结构化的异常指标列表;若不是体检报告或没有异常,留空",
    )
    risk_level: Literal["low", "medium", "high"] = Field(
        description=(
            "风险等级:low=轻度关注或正常;medium=需要关注,建议复查或调整生活方式;"
            "high=明显异常或潜在严重问题,建议尽快就医"
        )
    )
    urgent_warning: bool = Field(
        default=False,
        description="是否存在需要紧急就医的红色信号(如急性胸痛、呼吸困难、意识障碍等)",
    )
    should_consult_doctor: bool = Field(
        default=True,
        description="是否建议用户线下咨询医生。多数情况下应为 True",
    )
    disclaimer: str = Field(
        default="本解析不替代医生诊断,仅用于辅助记录管理。",
        description="非诊断声明,固定文案即可",
    )


# ============================================================
# 健身计划生成
# ============================================================

class TrainingDay(BaseModel):
    """一天的训练安排。"""

    day: str = Field(description="第几天或星期几,例如 '周一' 或 'Day 1'")
    focus: str = Field(description="当天训练主题,例如 '上肢力量 + 核心'、'低冲击有氧'")
    exercises: list[str] = Field(
        default_factory=list,
        description="具体动作或活动列表,每条简短",
    )
    duration_minutes: int = Field(
        description="当天计划总时长(分钟)",
        ge=0,
        le=240,
    )


class FitnessPlan(BaseModel):
    """结构化的一周健身计划。"""

    goal: str = Field(description="本计划针对的训练目标")
    weekly_summary: str = Field(
        description="对整周计划的简要说明,1-2 句话"
    )
    days: list[TrainingDay] = Field(
        default_factory=list,
        description="按天列出的训练安排",
    )
    safety_notes: str = Field(
        description="安全提示,务必提到何时需要停止训练或咨询医生"
    )
    avoided_exercises: list[str] = Field(
        default_factory=list,
        description="基于用户运动限制主动规避的动作,例如 '跳跃类'、'深蹲跳'",
    )


# ============================================================
# 饮食计划(以健康档案+医疗记录为依据)
# ============================================================

class MealPattern(BaseModel):
    """每日饮食的整体结构建议。"""

    breakfast: str = Field(description="早餐建议(原则、推荐组合),≤30 字")
    lunch: str = Field(description="午餐建议,≤30 字")
    dinner: str = Field(description="晚餐建议,≤30 字")
    snacks: str = Field(
        default="",
        description="加餐/零食建议,≤30 字,无需加餐时可留空",
    )


class FoodGuidance(BaseModel):
    """单条食物建议(推荐或避免)。"""

    food: str = Field(description="食物或食材名,例如 '深海鱼'、'酒精',≤15 字")
    reason: str = Field(
        description="选择/规避的原因,要说明依据来自档案/记录的哪些字段,≤30 字"
    )
    severity: Literal["low", "medium", "high"] = Field(
        default="low",
        description=(
            "严重程度:仅对 avoid_foods 有意义。"
            "high=会引起过敏或与药物相互作用等明确医学风险;"
            "medium=慢病饮食限制(如高血压控盐);"
            "low=一般性建议(如减脂期少糖)。"
        ),
    )


class DietPlan(BaseModel):
    """结构化的个性化饮食计划。

    强调"档案/记录驱动":必须说明本计划的依据来源,
    并对过敏/药物相互作用等高风险项做强标记。
    """

    header_summary: str = Field(
        description="1-2 句话的整体方向说明,≤40 字,例如 '以低 GI、低饱和脂肪的清淡饮食为主'"
    )
    daily_pattern: MealPattern = Field(
        description="每日饮食结构建议(早/午/晚/加餐)"
    )
    recommended_foods: list[FoodGuidance] = Field(
        default_factory=list,
        description="重点推荐的食物/食材列表,4-6 条,每条说明原因",
    )
    avoid_foods: list[FoodGuidance] = Field(
        default_factory=list,
        description=(
            "需要避免或限量的食物列表,4-6 条。"
            "严格要求:用户档案中的过敏物、与当前用药相互作用的食物,"
            "必须出现在这里且 severity 标为 'high'。"
        ),
    )
    key_nutrients: list[str] = Field(
        default_factory=list,
        description="重点关注的营养素或饮食模式,≤5 条每条 ≤20 字,例如 '可溶性纤维、Omega-3、控钠'",
    )
    portion_guidance: str = Field(
        default="",
        description="分量/总热量参考,≤60 字(粗略即可,不替代营养师计算)",
    )
    safety_notes: str = Field(
        description=(
            "安全提示,≤150 字。如有慢病、孕期、哺乳期、儿童、老年等场景,"
            "必须明确建议咨询医生或注册营养师。"
        )
    )
    evidence_basis: list[str] = Field(
        default_factory=list,
        description=(
            "本计划的依据来源,≤5 条每条 ≤25 字。例如:"
            "'过敏史: 青霉素';"
            "'2026-06 体检: 总胆固醇 6.2 偏高';"
            "'用户偏好: 不吃辣'。"
            "若用户档案/记录信息不足,需在此明确说明。"
        ),
    )


# ============================================================
# 康复计划(以伤病/术后/疼痛医疗记录为依据)
# ============================================================

REHAB_PHASE = Literal["acute", "subacute", "recovery", "strengthening"]


class RehabExercise(BaseModel):
    """单个康复动作。

    设计要点
    --------
    - exercise_id 让计划能反向链接动作库/视频/姿态识别规则。
    - 不强制 sets/reps 数字字段,因为康复动作很多以"持续秒数""活动度"等
      非组数维度衡量,用 sets_or_duration 文本字段更合适。
    - pain_threshold 是康复独有的关键字段,用于训练时自我监测。
    - video_url / pose_check_rules / progression_note 由 service 层后处理时
      从候选动作库(exercise_id 反查)自动注入,不让 LLM 输出,避免 token 浪费。
    """

    exercise_id: str = Field(
        default="",
        description="动作库中的 exercise_id。必须来自候选动作列表,不要自创。",
    )
    name: str = Field(description="动作名,例如 '直腿抬高'")
    purpose: str = Field(description="康复目的,15 字以内")
    description: str = Field(description="做法要点,40 字以内")
    sets_or_duration: str = Field(description="组数/次数或持续时间")
    frequency: str = Field(description="频率,例如 '每天 2 次'")
    pain_threshold: str = Field(
        default="疼痛不超过 3/10;若超过则停止",
        description="疼痛标尺",
    )


class RehabDay(BaseModel):
    """每日康复计划。

    day 用于 UI 和反馈表关联,planned_exercises 中的 exercise_id 用于动作库/视频/反馈关联。
    """

    day: str = Field(description="第几天,例如 Day 1 / Day 2 / 周一")
    focus: str = Field(description="当天重点,例如 '消肿 + 股四头肌激活'")
    planned_exercises: list[RehabExercise] = Field(
        default_factory=list,
        description="当天安排的动作,必须来自候选动作库",
    )
    monitoring: str = Field(
        default="疼痛不超过3/10,训练后不应出现持续肿胀或加重疼痛",
        description="当天执行时需要监测的事项",
    )
    stop_conditions: list[str] = Field(
        default_factory=list,
        description="当天出现哪些情况必须停止训练",
    )


class RehabPlan(BaseModel):
    """结构化的康复计划。

    强制要求
    --------
    - target_condition 必须明确针对什么伤病/术后场景,不允许笼统(如"膝盖")。
    - phase 必须根据医疗记录或临时场景描述判定,不能省略。
    - red_flags / recommended_specialist / safety_notes 都是医疗合规必填项。
    """

    target_condition: str = Field(
        description=(
            "针对的具体伤病/术后场景,要尽量精确。"
            "例如 '右膝半月板部分切除术后第 4 周'、'慢性下腰痛(无神经症状)'。"
            "如无法精确,至少给出部位 + 疑似类型 + 时间。"
        )
    )
    phase: REHAB_PHASE = Field(
        description=(
            "康复所处阶段:"
            "acute=急性期(伤后 0-72h,以 RICE 为主,不做训练);"
            "subacute=亚急性期(1-2 周,温和被动活动,避免负重);"
            "recovery=恢复期(主动活动度恢复 + 轻度力量);"
            "strengthening=强化期(全功能恢复 + 运动准备)。"
            "判断错误会带来二次伤害风险,谨慎判断;"
            "若证据不足,选保守阶段(更早期),并在 evidence_basis 说明。"
        )
    )
    duration_estimate: str = Field(
        default="",
        description="该阶段预计持续时长,例如 '约 2-3 周后再评估'",
    )
    principles: list[str] = Field(
        default_factory=list,
        description=(
            "本阶段康复总原则,例如:"
            "'疼痛不超过 3/10';"
            "'每次训练后不应有持续 24 小时以上的肿胀';"
            "'优先恢复活动度再谈力量'。"
        ),
    )
    weekly_schedule: list[RehabDay] = Field(
        default_factory=list,
        description=(
            "每日康复计划。优先输出 3-5 天安排;每一天必须包含 focus、planned_exercises、monitoring、stop_conditions。"
            "如果阶段不适合训练(如 acute 且红色信号风险高),可以为空,并在 principles/safety_notes 中说明。"
        ),
    )
    progression_criteria: str = Field(
        description=(
            "进阶判定:达到什么标准时,可以考虑进入下一阶段。"
            "例如 '无肿胀且能完成 3 组 × 15 次直腿抬高、屈膝达 90° 无痛'。"
        )
    )
    red_flags: list[str] = Field(
        default_factory=list,
        description=(
            "红色信号:出现任何一条都必须**立即停止训练并就医**。"
            "至少给出 4 条,例如:"
            "'突发肿胀或疼痛明显加重';"
            "'静息痛 > 5/10';"
            "'出现关节响声 + 卡压感';"
            "'肢体麻木、刺痛或感觉异常'。"
        ),
    )
    avoid_actions: list[str] = Field(
        default_factory=list,
        description=(
            "本阶段必须避免的动作类别,例如:"
            "'跳跃类'、'深蹲超过 90°'、'扭转动作'、'高冲击有氧'。"
        ),
    )
    recommended_specialist: list[str] = Field(
        default_factory=list,
        description=(
            "建议同时寻求的专业人士,例如:"
            "'骨科医生(术后随访)'、'康复科医生(功能评估)'、"
            "'物理治疗师(动作监督)'。至少给出一项。"
        ),
    )
    safety_notes: str = Field(
        description=(
            "安全提示。必须包含:本计划不替代物理治疗师/康复科医生的专业评估,"
            "动作执行前最好有专业人士现场指导。"
        )
    )
    evidence_basis: list[str] = Field(
        default_factory=list,
        description=(
            "本计划的依据来源,逐条列出。例如:"
            "'医疗记录 #3: 2026-05 右膝半月板部分切除';"
            "'用户档案 injuries 字段: 膝盖不适';"
            "'用户临时输入: 术后第 4 周'(若来自临时场景描述,务必如此标注)。"
        ),
    )


# ============================================================
# 体态调整计划(独立于康复,training_level 而非 phase)
# ============================================================

POSTURE_LEVEL = Literal["gentle", "standard", "challenge"]


class PosturePlan(BaseModel):
    """结构化体态调整计划。

    体态类与医学康复不同:
    - 没有术后时间轴,不使用 phase(acute/subacute/recovery/strengthening)
    - 用 training_level(gentle/standard/challenge)表达强度
    - 不承诺矫正效果,重点在'长期日常改善'
    - 出现红色信号(持续疼痛/神经症状)应转向就医评估
    """

    target_condition: str = Field(
        description="目标体态问题,例如 '头前引 / 颈椎前倾'、'含胸驼背 / 圆肩'"
    )
    training_level: POSTURE_LEVEL = Field(
        description="训练强度: gentle=温和入门 / standard=常规训练 / challenge=进阶训练"
    )
    principles: list[str] = Field(
        default_factory=list,
        description="本次训练的总体原则,3-5 条,每条 ≤25 字",
    )
    exercises: list[RehabExercise] = Field(
        default_factory=list,
        description="本次建议的动作,必须从候选动作库中选,不要自创;总数 4-6 个",
    )
    daily_advice: str = Field(
        default="",
        description="融入日常习惯的建议,≤200 字,例如'屏幕高度调整、久坐每45分钟起身'",
    )
    red_flags: list[str] = Field(
        default_factory=list,
        description="需要停止训练并就医的红色信号,3-5 条,每条 ≤20 字",
    )
    recommended_specialist: list[str] = Field(
        default_factory=list,
        description="建议同时寻求的专业人士,1-2 项(例如物理治疗师/康复科)",
    )
    safety_notes: str = Field(
        description=(
            "安全提示,≤150 字,必须包含:体态调整不构成医学诊断,"
            "若持续疼痛或神经症状请就医"
        )
    )
    evidence_basis: list[str] = Field(
        default_factory=list,
        description="本计划依据来源,≤5 条,每条 ≤25 字",
    )


# ============================================================
# 体态照片评估(VLM 客观描述 ⇄ LLM 多轮研判 → 用户确认)
# ============================================================

# 本轮闭集的 5 个体态 condition id(与 protocol_library.json 的 condition 字段对齐)
POSTURE_CONDITION = Literal[
    "forward_head_posture",
    "rounded_shoulder_kyphosis",
    "anterior_pelvic_tilt",
    "flat_foot_and_pronation",
    "uneven_shoulders",
]

# VLM 对每个部位判断的衣着状态:skin=赤膊/贴身皮肤可见;fitted=紧身衣物;
# loose=宽松衣物(维度差不可靠);covered=完全遮挡(无法判断)。
CLOTHING_STATE = Literal["skin", "fitted", "loose", "covered", "unknown"]

SIDE = Literal["left", "right", "bilateral", "unknown"]

# 不对称的研判类别(LLM 结合病史给出,下游据此确定性路由):
# - normal_handedness:惯用侧导致的轻度正常差异,不注入训练指令
# - training_imbalance:训练不均,可安全纠正 → 健身单侧加量弱侧
# - post_surgical_or_injury:与手术/旧伤相关 → 谨慎加载,协调康复
# - medical_concern:疑似病变/神经症状 → 红灯就医
# - indeterminate:证据不足(遮挡/照片不够)→ 不作依据
ASYMMETRY_CAUSE = Literal[
    "normal_handedness",
    "training_imbalance",
    "post_surgical_or_injury",
    "medical_concern",
    "indeterminate",
]


class BodyPartObservation(BaseModel):
    """VLM 对单张视角下某个部位的客观描述。

    VLM 只记录看得见的事实,不下诊断、不猜病因。判断不了就如实说无法判断。
    """

    view: Literal["front", "side", "back"] = Field(
        description="该观察来自哪张照片:front=正面 / side=侧面 / back=背面"
    )
    body_part: str = Field(
        description="身体部位,例如 head/neck/shoulder/chest/back/spine/pelvis/leg/foot"
    )
    clothing: CLOTHING_STATE = Field(
        description="该部位的衣着状态。loose/covered 时不允许对维度/对称性下判断。"
    )
    neutral_description: str = Field(
        description=(
            "客观、中性的视觉描述,只说看到了什么(位置、形状、对称度、姿态),"
            "不使用诊断性词汇,不给病因、不给建议。无法判断时明确写'无法判断'及原因。"
        )
    )
    visible_concern_signs: list[str] = Field(
        default_factory=list,
        description=(
            "客观可见、值得医学关注的体征,例如'脊柱明显侧凸','单侧明显肿胀',"
            "'手术瘢痕','皮肤破损/瘀斑','单侧肌肉明显萎缩'。只描述看到的,不诊断。"
        ),
    )


class VLMObservation(BaseModel):
    """VLM 一次观察(首轮或 vlm_focus 复查)的结构化输出。"""

    observations: list[BodyPartObservation] = Field(
        default_factory=list,
        description="对各视角各部位的客观观察列表,尽量覆盖颈/肩/胸/背/脊柱/骨盆/腿/足。",
    )
    global_concerns: list[str] = Field(
        default_factory=list,
        description="照片整体可见、可能需要医学关注的客观体征(不限部位)。",
    )
    photo_quality_note: str = Field(
        default="",
        description="对照片质量/角度/光线/衣着是否影响判断的说明,≤60 字",
    )


class ConditionSuspicion(BaseModel):
    """LLM 对某个体态 condition 的研判(疑点 + 证据),最终由用户确认。"""

    condition: POSTURE_CONDITION = Field(description="嫌疑的体态问题(闭集)")
    confidence: float = Field(
        description="0-1 的研判置信度,证据不足时给低分", ge=0.0, le=1.0
    )
    evidence: str = Field(
        description=(
            "研判依据:引用哪些 VLM 客观观察、档案病史或用户回答。"
            "区分'照片可见'与'病史/用户自述',不要把推测说成事实。"
        )
    )
    self_check_suggestion: str = Field(
        default="",
        description="给用户的简单自查建议(来自静态知识库 common_features/self_check),≤60 字",
    )


class AsymmetryFinding(BaseModel):
    """左右形体/肌肉不对称研判。与 condition 平级,主要驱动健身单侧训练。"""

    body_part: str = Field(
        description="不对称部位,例如 chest/back/shoulder/arm/trap/calf"
    )
    larger_side: SIDE = Field(
        default="unknown",
        description="VLM 观察到维度更大的一侧;衣着遮挡无法判断时 unknown。",
    )
    magnitude: Literal["mild", "moderate", "severe", "unknown"] = Field(
        default="unknown",
        description="不对称程度的估计(非精确测量);无法判断时 unknown。",
    )
    visual_evidence: str = Field(
        default="",
        description="VLM 观察到的客观视觉依据,≤80 字",
    )
    clothing: CLOTHING_STATE = Field(
        default="unknown",
        description="该部位判断时的衣着状态;loose/covered 时 magnitude 必须为 unknown。",
    )
    likely_cause: ASYMMETRY_CAUSE = Field(
        description="LLM 结合病史/用户回答研判的类别(决定下游动作)",
    )
    underdeveloped_side: SIDE = Field(
        default="unknown",
        description=(
            "需要加量/训练的欠发达侧。larger_side 已知且 likely_cause=training_imbalance "
            "时,取 larger_side 的对侧;其他情况按研判给,无法判断 unknown。"
        ),
    )
    medical_concern: bool = Field(
        default=False,
        description="是否存在需要医学关注的迹象(突发萎缩/神经症状/肿胀等)。",
    )
    confidence: float = Field(
        default=0.0, ge=0.0, le=1.0, description="本研判的置信度"
    )
    reason: str = Field(
        default="",
        description="为什么判为这个 likely_cause,引用病史/用户回答/观察,≤100 字",
    )


class DraftAssessment(BaseModel):
    """LLM 多轮研判结束时给出的评估草案,交用户确认。"""

    suspected_conditions: list[ConditionSuspicion] = Field(
        default_factory=list,
        description="嫌疑的体态问题列表(闭集),没有把握就不要硬凑",
    )
    asymmetry_findings: list[AsymmetryFinding] = Field(
        default_factory=list,
        description="左右不对称研判;没有可靠发现就留空",
    )
    needs_medical_attention: bool = Field(
        default=False,
        description=(
            "是否需要医学关注:VLM 客观体征或病史提示严重问题时为 true。"
            "true 时不推荐训练、不预填训练强度,只给就医提示。"
        ),
    )
    concerns: list[str] = Field(
        default_factory=list,
        description="需要就医或谨慎的具体原因,逐条列出",
    )
    suggested_training_level: Literal["gentle", "standard", "challenge", "none"] = (
        Field(
            default="gentle",
            description=(
                "建议的体态训练强度。needs_medical_attention=true 时必须为 none;"
                "其余默认 gentle,severe/证据不足时也只给 gentle。"
            ),
        )
    )
    summary: str = Field(
        description="给用户看的 1-3 句客观总结:观察到什么、哪些需要确认、哪些建议就医",
    )


class LLMDecision(BaseModel):
    """LLM 在每一轮研判中返回的决策(三选一, discriminated by action)。

    LLM 充当调度者:信息够了就出 draft,不够就问用户,或让 VLM 再细看某个部位。
    """

    action: Literal["ask_user", "vlm_focus", "draft"] = Field(
        description=(
            "ask_user=向用户提一个澄清问题;"
            "vlm_focus=让视觉模型带具体问题再看一次同样的照片;"
            "draft=信息已足够,输出评估草案。"
        )
    )
    question: str = Field(
        default="",
        description="action=ask_user 时:要问用户的问题(惯用手/哪边发力多/有无外伤手术/疼不疼等)。",
    )
    question_reason: str = Field(
        default="",
        description="action=ask_user 时:为什么问这个(说明它会影响什么判断),≤40 字",
    )
    options: list[str] = Field(
        default_factory=list,
        description="action=ask_user 时:可选的闭合选项(如 ['右撇子','左撇子','双手均衡']),便于用户快速作答;开放问题可留空。",
    )
    focus_body_part: str = Field(
        default="",
        description="action=vlm_focus 时:要 VLM 重点复查的部位",
    )
    focus_view: Literal["front", "side", "back"] = Field(
        default="front",
        description="action=vlm_focus 时:重点复查哪个视角",
    )
    focus_instruction: str = Field(
        default="",
        description="action=vlm_focus 时:具体让 VLM 看什么/对比什么(如'对比两侧肩峰高度、锁骨轮廓')",
    )
    focus_reason: str = Field(
        default="",
        description="action=vlm_focus 时:为什么要复查,≤40 字",
    )
    draft: DraftAssessment | None = Field(
        default=None,
        description="action=draft 时:评估草案;其他 action 时为 null",
    )


class RehabCaseExtraction(BaseModel):
    """康复场景结构化抽取结果。

    用于把用户自然语言(如"上个月做了半月板手术,现在一个多月")转成规则引擎
    可消费的 condition / week / red flags。
    """

    condition: Literal["meniscus_repair", "low_back_pain", "unknown"] = Field(
        description=(
            "康复场景分类。meniscus_repair=半月板修复/术后相关; "
            "low_back_pain=下腰痛/腰椎相关; unknown=无法确认。"
        )
    )
    body_part: str = Field(default="", description="身体部位,例如 right_knee/lumbar_spine")
    side: Literal["left", "right", "bilateral", "unknown"] = Field(
        default="unknown",
        description="左右侧。无法判断用 unknown。",
    )
    is_post_surgery: bool = Field(default=False, description="是否明确为术后场景")
    time_description: str = Field(
        default="",
        description="用户原文中的时间描述,例如 '一个多月'、'术后第4周'。",
    )
    weeks_since_event: int | None = Field(
        default=None,
        description=(
            "估算距离受伤/手术发生的周数。"
            "例如 '一个多月' 可估算为 5; '四五周' 可估算为 4 或 5。"
            "无法估算填 null。"
        ),
    )
    phase_hint: Literal["acute", "subacute", "recovery", "strengthening", "unknown"] = Field(
        default="unknown",
        description="基于语义给出的阶段提示。最终 phase 仍由规则引擎结合 protocol 决定。",
    )
    red_flag_symptoms: list[str] = Field(
        default_factory=list,
        description="用户文本中出现的红色信号,如麻木、大小便异常、发热、严重肿胀等。",
    )
    confidence: float = Field(default=0.0, ge=0.0, le=1.0, description="抽取置信度")
    reasoning: str = Field(default="", description="1-2句话说明抽取依据")


# ============================================================
# LangGraph Conductor:意图分类
# ============================================================

class Intent(BaseModel):
    """对话意图分类结果。

    设计取舍
    --------
    4 类够覆盖医疗助手的核心场景,且分类准确率高;
    再细就需要更长 prompt + 易混淆,得不偿失。
    """

    category: Literal["urgent", "qa", "record_mgmt", "unsupported"] = Field(
        description=(
            "意图类别:\n"
            "- urgent: 用户描述了可能危及生命的症状,例如胸痛、呼吸困难、意识障碍、"
            "  大出血、严重过敏反应、自伤/自杀念头等。**只要有任何疑似,务必标记 urgent**。\n"
            "- qa: 健康/健身咨询、关于自己档案或既往记录的查询。\n"
            "- record_mgmt: 用户在分享值得保存到档案的长期信息,例如过敏、慢性病、"
            "  运动伤病、饮食偏好等。\n"
            "- unsupported: 与健康/健身完全无关的请求,例如代码、娱乐、天气等。"
        )
    )
    confidence: float = Field(
        description="0-1,表示分类置信度。低于 0.6 时通常应当走 qa 兜底。",
        ge=0.0,
        le=1.0,
    )
    reasoning: str = Field(
        description="1-2 句话说明为何这样分类",
    )
