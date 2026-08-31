"""体态评估状态机单元测试。

mock 掉 VLM/LLM chain,纯测编排逻辑与硬护栏:
- 正常草案 / ask_user 多轮 / vlm_focus 复查上限 / 总轮次上限强制草案
- 红灯熔断(VLM 客观体征)
- 衣着保守护栏(loose/covered 强制 indeterminate)
- 持久化与最近确认上下文
"""

from __future__ import annotations

import pytest

from agents.schemas import (
    AsymmetryFinding,
    BodyPartObservation,
    ConditionSuspicion,
    DraftAssessment,
    LLMDecision,
    VLMObservation,
)
from services import posture_assessment_service as svc
from storage import db


# ============================================================
# fixtures
# ============================================================

@pytest.fixture
def assessment_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "assess.db")
    db.init_db()
    from services import auth_service

    user = auth_service.register("bob", "Test1234")
    return user["id"]


@pytest.fixture
def fake_images():
    # 状态机不真正解码图片,chain 被 mock,这里只需非空占位字节
    return {"front": b"f", "side": b"s", "back": b"b"}


def _vlm_obs(*, concerns=None, clothing=None):
    clothing = clothing or "fitted"
    return VLMObservation(
        observations=[
            BodyPartObservation(
                view="front",
                body_part="shoulder",
                clothing=clothing,
                neutral_description="双肩大致等高",
            ),
            BodyPartObservation(
                view="front",
                body_part="chest",
                clothing=clothing,
                neutral_description="左侧胸肌视觉上略饱满",
            ),
        ],
        global_concerns=concerns or [],
        photo_quality_note="",
    )


def _set_fakes(monkeypatch, *, vlm_obs=None, decisions):
    """把 chain 的 VLM/LLM 调用替换成可控的假返回。

    decisions 可以是单个 LLMDecision(每次都返回它)或一个 list(逐轮弹出)。
    """
    monkeypatch.setattr(svc, "is_vision_available", lambda: True)
    monkeypatch.setattr(svc, "is_llm_available", lambda: True)

    vlm_obs = vlm_obs or _vlm_obs()
    monkeypatch.setattr(svc, "run_vlm_observe", lambda *a, **k: vlm_obs)

    seq = list(decisions) if isinstance(decisions, (list, tuple)) else [decisions]

    calls = {"n": 0}

    def _fake_decide(**kwargs):
        idx = min(calls["n"], len(seq) - 1)
        calls["n"] += 1
        return seq[idx]

    monkeypatch.setattr(svc, "run_llm_decide", _fake_decide)


# ============================================================
# 流程测试
# ============================================================

def test_draft_immediately(monkeypatch, assessment_db, fake_images):
    draft = DraftAssessment(
        summary="观察到轻度含胸",
        suspected_conditions=[
            ConditionSuspicion(
                condition="rounded_shoulder_kyphosis",
                confidence=0.6,
                evidence="正面观察",
            )
        ],
        suggested_training_level="gentle",
    )
    _set_fakes(monkeypatch, decisions=LLMDecision(action="draft", draft=draft))

    session = svc.start_session(assessment_db, fake_images)
    assert session.state == svc.STATE_READY_DRAFT
    assert session.draft is not None
    assert session.draft.suggested_training_level == "gentle"
    assert session.round_count == 0


def test_ask_user_then_draft(monkeypatch, assessment_db, fake_images):
    ask = LLMDecision(
        action="ask_user",
        question="你常用哪只手?",
        question_reason="判断不对称是否为惯用侧导致",
        options=["右撇子", "左撇子", "双手均衡"],
    )
    draft = DraftAssessment(
        summary="右撇子轻度差异,正常",
        asymmetry_findings=[
            AsymmetryFinding(
                body_part="chest",
                larger_side="right",
                magnitude="mild",
                clothing="fitted",
                likely_cause="normal_handedness",
                underdeveloped_side="unknown",
            )
        ],
    )
    _set_fakes(monkeypatch, decisions=[ask, LLMDecision(action="draft", draft=draft)])

    session = svc.start_session(assessment_db, fake_images)
    assert session.state == svc.STATE_AWAITING_USER
    assert session.pending_question is not None
    assert "哪只手" in session.pending_question.question

    svc.submit_user_answer(session, "右撇子")
    assert session.state == svc.STATE_READY_DRAFT
    assert session.qa_pairs[-1]["answer"] == "右撇子"


def test_vlm_focus_respects_max_two(monkeypatch, assessment_db, fake_images):
    # LLM 一直要求复查,应在 2 次后跳过复查、继续研判
    focus = LLMDecision(
        action="vlm_focus",
        focus_body_part="shoulder",
        focus_view="front",
        focus_instruction="对比两侧肩峰",
    )
    _set_fakes(monkeypatch, decisions=focus)

    session = svc.start_session(assessment_db, fake_images)
    # 2 次 focus 用完后,LLM 仍只回 focus → 被 continue 跳过直到触顶强制草案
    assert session.focus_count == 2
    assert session.state in (svc.STATE_LIMIT_REACHED, svc.STATE_READY_DRAFT)


def test_round_limit_forces_draft(monkeypatch, assessment_db, fake_images):
    # LLM 不停问问题,超过 MAX_TOTAL_ROUNDS 强制出保守草案
    ask = LLMDecision(action="ask_user", question="还有补充吗?")
    _set_fakes(monkeypatch, decisions=ask)

    session = svc.start_session(assessment_db, fake_images)
    for _ in range(svc.MAX_TOTAL_ROUNDS + 2):
        if session.state != svc.STATE_AWAITING_USER:
            break
        svc.submit_user_answer(session, "没有")
    assert session.state in (svc.STATE_LIMIT_REACHED, svc.STATE_RED_FLAG)
    assert session.draft is not None


def test_red_flag_from_vlm_concerns(monkeypatch, assessment_db, fake_images):
    obs = _vlm_obs(concerns=["背面观脊柱明显呈 C 形弯曲"])
    draft = DraftAssessment(summary="需就医评估", suggested_training_level="none")
    _set_fakes(
        monkeypatch,
        vlm_obs=obs,
        decisions=LLMDecision(action="draft", draft=draft),
    )

    session = svc.start_session(assessment_db, fake_images)
    assert session.state == svc.STATE_RED_FLAG
    assert session.red_flag is True
    assert session.draft.needs_medical_attention is True
    assert session.draft.suggested_training_level == "none"


def test_clothing_guardrail_demotes_asymmetry(monkeypatch, assessment_db, fake_images):
    # VLM 说 chest 被宽松衣服遮着,LLM 却硬判 training_imbalance → 后端降级
    obs = _vlm_obs(clothing="loose")
    draft = DraftAssessment(
        summary="研判",
        asymmetry_findings=[
            AsymmetryFinding(
                body_part="chest",
                larger_side="left",
                magnitude="moderate",
                clothing="loose",
                likely_cause="training_imbalance",
                underdeveloped_side="right",
                confidence=0.8,
            )
        ],
    )
    _set_fakes(
        monkeypatch,
        vlm_obs=obs,
        decisions=LLMDecision(action="draft", draft=draft),
    )
    session = svc.start_session(assessment_db, fake_images)
    asym = session.draft.asymmetry_findings[0]
    assert asym.likely_cause == "indeterminate"
    assert asym.magnitude == "unknown"
    assert asym.larger_side == "unknown"
    assert asym.underdeveloped_side == "unknown"


# ============================================================
# 持久化
# ============================================================

def test_save_and_get_latest_confirmed(monkeypatch, assessment_db, fake_images):
    draft = DraftAssessment(
        summary="含胸 + 轻度不对称",
        suspected_conditions=[
            ConditionSuspicion(
                condition="rounded_shoulder_kyphosis",
                confidence=0.7,
                evidence="观察",
            )
        ],
        asymmetry_findings=[
            AsymmetryFinding(
                body_part="chest",
                larger_side="left",
                magnitude="mild",
                clothing="fitted",
                likely_cause="training_imbalance",
                underdeveloped_side="right",
            )
        ],
    )
    _set_fakes(monkeypatch, decisions=LLMDecision(action="draft", draft=draft))
    session = svc.start_session(assessment_db, fake_images)

    aid = svc.save_assessment(
        assessment_db,
        session,
        confirmed_conditions=["rounded_shoulder_kyphosis"],
        confirmed_asymmetry=[{"body_part": "chest", "underdeveloped_side": "right"}],
    )
    assert aid > 0

    ctx = svc.get_latest_confirmed_context(assessment_db)
    assert ctx is not None
    assert ctx["assessment_id"] == aid
    assert ctx["confirmed_conditions"] == ["rounded_shoulder_kyphosis"]
    assert ctx["confirmed_asymmetry"][0]["body_part"] == "chest"


def test_latest_with_no_confirmations_returns_none(monkeypatch, assessment_db, fake_images):
    _set_fakes(
        monkeypatch,
        decisions=LLMDecision(action="draft", draft=DraftAssessment(summary="无明显问题")),
    )
    session = svc.start_session(assessment_db, fake_images)
    svc.save_assessment(assessment_db, session, confirmed_conditions=[], confirmed_asymmetry=[])

    # 最近一条一个都没确认 = 无可用上下文,不回退旧记录
    assert svc.get_latest_confirmed_context(assessment_db) is None


def test_user_isolation(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "iso.db")
    db.init_db()
    from services import auth_service

    alice = auth_service.register("alice", "Test1234")
    bob = auth_service.register("bob", "Test1234")
    _set_fakes(
        monkeypatch,
        decisions=LLMDecision(
            action="draft",
            draft=DraftAssessment(
                summary="x",
                suspected_conditions=[
                    ConditionSuspicion(
                        condition="forward_head_posture",
                        confidence=0.6,
                        evidence="x",
                    )
                ],
            ),
        ),
    )
    s_alice = svc.start_session(alice["id"], {"front": b"f", "side": b"s", "back": b"b"})
    svc.save_assessment(
        alice["id"], s_alice,
        confirmed_conditions=["forward_head_posture"],
        confirmed_asymmetry=[],
    )
    assert svc.get_latest_confirmed_context(bob["id"]) is None
    assert svc.get_latest_confirmed_context(alice["id"]) is not None
