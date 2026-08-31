"""阶段4 集成测试:体态评估接入计划编排。

覆盖:
- derive_asymmetry_guidance 五分类 + 空值
- enrich_context / _detect_posture_context 读已确认评估
- "最近一条无确认项 → 不注入、不回退旧记录"
- format_extra_context_for_prompt 含 condition 中文名/不对称指令/transcript
"""

from __future__ import annotations

import pytest

from services import context_enrichment as ce
from services import posture_assessment_service as svc
from services.fitness_rule_engine import derive_asymmetry_guidance
from storage import db


@pytest.fixture
def assess_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "stage4.db")
    db.init_db()
    from services import auth_service

    return auth_service.register("carol", "Test1234")["id"]


def _save(
    user_id,
    *,
    conditions=None,
    asymmetry=None,
    red_flag=False,
    concerns=None,
    summary="总结",
    transcript=None,
):
    """直接 INSERT 一条评估,绕过 VLM/LLM。"""
    import json
    from datetime import datetime

    with db.get_connection() as conn:
        conn.execute(
            """
            INSERT INTO posture_assessments
                (user_id, needs_medical_attention, concerns_json,
                 observation_json, draft_json,
                 confirmed_conditions_json, confirmed_asymmetry_json,
                 transcript_json, notes, created_at)
            VALUES (?, ?, ?, '[]', ?, ?, ?, ?, '', ?)
            """,
            (
                user_id,
                1 if red_flag else 0,
                json.dumps(concerns or [], ensure_ascii=False),
                json.dumps({"summary": summary}, ensure_ascii=False),
                json.dumps(conditions or [], ensure_ascii=False),
                json.dumps(asymmetry or [], ensure_ascii=False),
                json.dumps(transcript or [], ensure_ascii=False),
                datetime.now().isoformat(timespec="seconds"),
            ),
        )


# ============================================================
# derive_asymmetry_guidance 五分类
# ============================================================

def test_guidance_training_imbalance():
    text = derive_asymmetry_guidance(
        [{"body_part": "chest", "underdeveloped_side": "right",
          "likely_cause": "training_imbalance"}]
    )
    assert text is not None
    assert "右侧" in text
    assert "组数 +1" in text
    assert "单侧" in text


def test_guidance_post_surgical():
    text = derive_asymmetry_guidance(
        [{"body_part": "shoulder", "underdeveloped_side": "left",
          "likely_cause": "post_surgical_or_injury"}]
    )
    assert text is not None
    assert "谨慎" in text and "康复" in text


@pytest.mark.parametrize("cause", ["normal_handedness", "indeterminate", "medical_concern"])
def test_guidance_non_actionable_returns_none(cause):
    assert derive_asymmetry_guidance(
        [{"body_part": "arm", "likely_cause": cause}]
    ) is None


def test_guidance_empty():
    assert derive_asymmetry_guidance(None) is None
    assert derive_asymmetry_guidance([]) is None


# ============================================================
# enrich_context 读评估
# ============================================================

def test_enrich_reads_confirmed_assessment(assess_db):
    _save(
        assess_db,
        conditions=["uneven_shoulders"],
        asymmetry=[{
            "body_part": "chest", "larger_side": "left",
            "underdeveloped_side": "right", "magnitude": "mild",
            "likely_cause": "training_imbalance", "medical_concern": False,
        }],
        summary="轻度高低肩+左胸偏大",
        transcript=[{"type": "ask_user", "question": "惯用手?", "answer": "右撇子"}],
    )
    ctx = ce.enrich_context(assess_db, target_domains=["posture"])
    p = ctx["posture"]
    assert p["has_posture_relevance"] is True
    assert "uneven_shoulders" in p["confirmed_conditions"]
    assert p["asymmetry"][0]["likely_cause"] == "training_imbalance"

    text = ce.format_extra_context_for_prompt(ctx)
    assert "高低肩" in text  # 中文名
    assert "单侧加量" in text  # 不对称指令
    assert "惯用手" in text  # transcript 灵活上下文


def test_enrich_no_confirmation_means_no_injection(assess_db):
    # 最近一条一个都没确认 → 不回退旧记录
    _save(assess_db, conditions=[], asymmetry=[], summary="看不出问题")
    ctx = ce.enrich_context(assess_db, target_domains=["posture"])
    p = ctx["posture"]
    assert p["confirmed_conditions"] == []
    assert p["asymmetry"] == []
    assert "体态评估 #" not in ce.format_extra_context_for_prompt(ctx)


def test_enrich_red_flag_propagates(assess_db):
    _save(
        assess_db,
        conditions=[],
        red_flag=True,
        concerns=["脊柱明显弯曲"],
        summary="需就医",
    )
    ctx = ce.enrich_context(assess_db, target_domains=["posture"])
    assert ctx["posture"]["needs_medical_attention"] is True
    text = ce.format_extra_context_for_prompt(ctx)
    assert "医学关注" in text


def test_enrich_latest_unconfirmed_does_not_fallback_to_older(assess_db):
    # 旧记录有确认
    _save(assess_db, conditions=["forward_head_posture"], summary="旧的头前引")
    # 新记录没确认
    _save(assess_db, conditions=[], asymmetry=[], summary="新的看不出")
    ctx = ce.enrich_context(assess_db, target_domains=["posture"])
    # 最近一条无确认 → 视为当前无确认体态问题
    assert ctx["posture"]["confirmed_conditions"] == []


def test_fitness_collects_asymmetry_from_assessment(assess_db, monkeypatch):
    """fitness_service 能就地从最近评估派生单侧指导。"""
    _save(
        assess_db,
        asymmetry=[{
            "body_part": "chest", "underdeveloped_side": "right",
            "likely_cause": "training_imbalance",
        }],
    )
    # 模拟 Agent 直调:options 不带 asymmetry_findings,service 自己查
    from services import fitness_service

    guidance = fitness_service._collect_asymmetry_guidance(assess_db, {})
    assert guidance is not None and "右侧" in guidance
