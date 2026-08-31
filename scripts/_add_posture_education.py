"""一次性脚本:给体态 protocol 加 common_features/self_check/common_causes,并新增高低肩。

幂等:重复运行不会重复添加(已存在的科普字段会被覆盖为最新文案)。
运行:python scripts/_add_posture_education.py
"""
from __future__ import annotations

import json
from pathlib import Path

PATH = Path("data/knowledge_sources/posture/protocol_library.json")

EDUCATION = {
    "forward_head_posture": {
        "common_features": [
            "侧面看耳垂明显落在肩峰前方,头部相对躯干前移",
            "颈后下段常有隆起或褶皱(俗称'富贵包'区域)",
            "长期肩颈僵硬、上斜方肌酸胀",
            "可能伴随头痛、肩胛间区不适",
        ],
        "self_check": [
            "靠墙自然站立:后脑能否轻松贴墙,且不需要刻意仰头或收下巴",
            "侧面拍照/照镜子:耳垂与肩峰是否大致在同一条垂直线上",
            "久坐后是否常感觉颈部前探、需要主动'把头收回来'",
        ],
        "common_causes": [
            "长期低头看手机、笔记本屏幕过低",
            "久坐办公、桌面/屏幕人机工程不佳",
            "胸肌与上颈段紧张、深颈屈肌与上背肌群薄弱",
            "视力问题导致不自觉前伸头部",
        ],
    },
    "rounded_shoulder_kyphosis": {
        "common_features": [
            "双肩向前内扣,从正面/侧面看肩胛骨向外前徙",
            "胸椎后凸增加,背部呈现圆弧状(驼背外观)",
            "胸前(胸大肌/胸小肌)紧张,背后肌群被拉长",
            "可能伴随肩颈不适、呼吸较浅",
        ],
        "self_check": [
            "自然站立时手心是否朝后(拇指指向身体),提示肩内旋",
            "靠墙站立时双肩后侧能否较轻松贴墙",
            "双手自然下垂,从正面看双手是否明显位于大腿前方而非两侧",
        ],
        "common_causes": [
            "长期伏案、含胸坐姿,前胸肌肉适应性缩短",
            "缺乏背部(中下斜方肌、菱形肌)力量训练",
            "长时间单手撑头、背包/负重姿势不对称",
            "青少年时期姿势习惯、年长后骨质疏松相关改变",
        ],
    },
    "anterior_pelvic_tilt": {
        "common_features": [
            "骨盆明显前倾,侧面看腰椎过度前凸(挺腰/塌腰)",
            "腹部前突、臀部后翘的外观",
            "髋屈肌(髂腰肌)紧张,臀肌与腹肌相对薄弱",
            "久站后腰骶部容易酸胀",
        ],
        "self_check": [
            "靠墙站立:后腰与墙面之间是否能轻松穿过一个拳头以上(正常约一掌厚度)",
            "托马斯试验(坐床沿后仰抱一膝,另一腿是否能自然平放)",
            "站立时是否习惯性挺腰、把肚子往前送",
        ],
        "common_causes": [
            "久坐导致髋屈肌紧张、臀肌抑制",
            "核心与臀肌力量不足",
            "长期穿高跟鞋、孕期体态改变",
            "部分训练中过度强调下背/髋屈肌而忽视后侧链",
        ],
    },
    "flat_foot_and_pronation": {
        "common_features": [
            "负重时足弓塌陷、足底几乎完全贴地(扁平足)",
            "行走/站立时足踝向内塌陷,跟骨外翻(过度旋前)",
            "鞋底内侧后跟磨损明显偏快",
            "久站久走后足弓、小腿内侧或膝内侧易疲劳",
        ],
        "self_check": [
            "湿脚印测试:踩湿脚站在纸上,足内侧是否几乎无凹陷留白",
            "从后方看跟腱是否呈向外弯曲('多趾征'——前方能看到过多外侧脚趾)",
            "观察旧鞋:后跟内侧是否明显磨偏",
        ],
        "common_causes": [
            "先天韧带松弛或家族性扁平足",
            "小腿三头肌紧张、足底内在肌与胫后肌力量不足",
            "长期体重超标、长期站立职业",
            "部分为生理性柔韧,儿童期足弓尚未完全发育",
        ],
    },
}

UNEVEN_SHOULDERS = {
    "protocol_id": "uneven_shoulders_mvp",
    "condition": "uneven_shoulders",
    "condition_name_zh": "高低肩",
    "body_part": "shoulder_girdle",
    "source": {
        "name": "Uneven shoulders correction principles (structured summary)",
        "url": "",
        "authority": "posture_correction_summary",
        "language": "zh",
        "copyright_note": "学习项目结构化摘要,基于常见物理治疗与姿态训练原则整理,不构成医学诊断。",
    },
    "common_features": [
        "正面自然站立时两侧肩峰不在同一水平,一侧明显偏高",
        "高侧常伴随上斜方肌/肩胛提肌紧张、酸胀",
        "领口、背带总向一侧滑落或一侧更紧",
        "可能伴随颈部偏向一侧、两侧腰线不对称",
    ],
    "self_check": [
        "正对镜子自然站立,比较两侧肩峰/锁骨最高点是否等高",
        "请人从正面拍照,观察双肩水平线",
        "触摸两侧上斜方肌,高侧是否更紧张、按压更酸",
        "评估是否总用同一侧背包、单侧托腮或长期单侧负重",
    ],
    "common_causes": [
        "长期单侧负重(单肩包)、单侧托腮、坐姿歪斜",
        "两侧肌肉力量/张力不平衡(一侧上斜方肌过紧、对侧稳定肌薄弱)",
        "脊柱侧弯、下肢不等长、骨盆倾斜等上游问题(需就医评估)",
        "运动模式或职业动作长期偏用一侧",
    ],
    "principles": [
        "先排查上游原因(脊柱侧弯/下肢不等长),这些需要专业评估而非自我训练",
        "放松高侧紧张的上斜方肌与肩胛提肌,激活弱侧稳定肌",
        "纠正单侧负重、歪斜坐姿等日常习惯比单次训练更重要",
        "如出现持续疼痛、神经症状或明显结构性侧弯,请就医",
    ],
    "training_levels": [
        {
            "level": "gentle",
            "level_name": "温和入门",
            "goals": ["放松高侧肩颈紧张", "建立肩胛中立的本体感觉", "改善日常姿势觉察"],
            "allowed_exercise_tags": [
                "upper_back_relaxation",
                "neck_gentle_mobility",
                "scapular_activation",
                "thoracic_mobility",
            ],
            "forbidden_exercise_tags": ["loaded_neck_flexion", "high_impact", "heavy_overhead_press"],
            "daily_template": {
                "frequency": "每日1-2次",
                "session_duration_minutes": "8-12",
                "structure": [
                    {"block": "高侧肩颈放松", "exercise_tags": ["upper_back_relaxation", "neck_gentle_mobility"], "duration": "4-6分钟"},
                    {"block": "肩胛激活与活动度", "exercise_tags": ["scapular_activation", "thoracic_mobility"], "duration": "4-6分钟"},
                ],
            },
            "progression_criteria": ["高侧紧张感减轻", "能在镜中主动把双肩调到水平并保持"],
            "regression_criteria": ["训练诱发手臂麻木", "肩颈疼痛加重"],
        },
        {
            "level": "standard",
            "level_name": "常规训练",
            "goals": ["加强弱侧肩胛稳定与上背力量", "改善胸椎活动度", "巩固对称发力模式"],
            "allowed_exercise_tags": [
                "upper_back_strength",
                "scapular_activation",
                "thoracic_mobility",
                "core_control",
            ],
            "forbidden_exercise_tags": ["loaded_neck_flexion", "high_impact"],
            "daily_template": {
                "frequency": "每日1-2次",
                "session_duration_minutes": "12-18",
                "structure": [
                    {"block": "胸椎活动度", "exercise_tags": ["thoracic_mobility"], "duration": "4-5分钟"},
                    {"block": "肩胛稳定与上背力量", "exercise_tags": ["scapular_activation", "upper_back_strength"], "duration": "6-8分钟"},
                    {"block": "核心控制", "exercise_tags": ["core_control"], "duration": "3-5分钟"},
                ],
            },
            "progression_criteria": ["两侧上背力量趋于均衡", "日常双肩能自然保持水平"],
            "regression_criteria": ["出现疼痛或代偿", "高低差反而加重"],
        },
        {
            "level": "challenge",
            "level_name": "进阶训练",
            "goals": ["在负载下维持肩胛对称与稳定", "整合全身姿势控制"],
            "allowed_exercise_tags": [
                "upper_back_strength",
                "scapular_activation",
                "postural_control",
                "core_control",
            ],
            "forbidden_exercise_tags": ["loaded_neck_flexion"],
            "daily_template": {
                "frequency": "每日1次",
                "session_duration_minutes": "18-25",
                "structure": [
                    {"block": "热身与活动度", "exercise_tags": ["thoracic_mobility"], "duration": "4-5分钟"},
                    {"block": "负重肩胛稳定", "exercise_tags": ["scapular_activation", "upper_back_strength", "postural_control"], "duration": "10-12分钟"},
                    {"block": "核心整合", "exercise_tags": ["core_control", "postural_control"], "duration": "4-8分钟"},
                ],
            },
            "progression_criteria": ["负载下双侧对称发力", "姿势问题在日常稳定改善"],
            "regression_criteria": ["出现疼痛、麻木或不对称代偿"],
        },
    ],
    "red_flag_signals": [
        "手臂或手指麻木、无力、放射痛",
        "明显脊柱侧弯或双肩高度差持续加重",
        "颈部活动受限伴剧烈疼痛",
        "突发的一侧无力或肌肉萎缩",
        "外伤后出现的肩部不对称",
    ],
}


def main() -> None:
    data = json.loads(PATH.read_text(encoding="utf-8"))
    by_condition = {p["condition"]: p for p in data}

    for cond, edu in EDUCATION.items():
        if cond in by_condition:
            by_condition[cond].update(edu)

    if "uneven_shoulders" not in by_condition:
        data.append(UNEVEN_SHOULDERS)
    else:
        by_condition["uneven_shoulders"].update(
            {k: v for k, v in UNEVEN_SHOULDERS.items() if k in ("common_features", "self_check", "common_causes")}
        )

    PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"updated {PATH}: {len(data)} conditions")


if __name__ == "__main__":
    main()
