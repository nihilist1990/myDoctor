"""Q15 · 用户数据隔离 + IDOR 防护测试。

这是多用户改造的**核心安全保证**:任何一个用户都不能读到、改到、删掉
另一个用户的数据。测试策略:

1. 建两个真实账号 alice / bob(走 ``auth_service.register``,不 mock,
   因为业务表有 ``FOREIGN KEY(user_id)`` 约束,uid 必须真实存在)。
2. 对每张业务表做 **write-A-read-B**:alice 写一条,bob 的 list/get 必须
   看不到,alice 自己必须看得到。
3. 对所有"吃 id"的接口(``get_record``/``accept_proposal``/...)做
   **IDOR 尝试**:bob 拿 alice 的 id 去查/改/删,必须静默 no-op 或返回
   统一的"不存在或无权访问",绝不能碰到 alice 的数据。

不测迁移脚本(相信手动备份 + 一次性验证,见 Q15)。
"""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def two_users(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, dict]:
    """隔离 DB + 关闭 embedding,返回 ``{"alice": {...}, "bob": {...}}``。"""
    from config import settings
    from services import record_service
    from storage import db as db_module

    db_path = tmp_path / "isolation.db"
    monkeypatch.setattr(db_module, "DB_PATH", db_path)
    # record_service 用 `from config.settings import is_embedding_available`
    # 把名字绑进了自己的命名空间,两边都 patch 掉,避免触达 Chroma。
    monkeypatch.setattr(settings, "is_embedding_available", lambda: False)
    monkeypatch.setattr(record_service, "is_embedding_available", lambda: False)
    db_module.init_db()

    from services import auth_service

    alice = auth_service.register("alice", "Test1234")
    bob = auth_service.register("bob", "Test5678")
    return {"alice": alice, "bob": bob}


# ============================================================
# 医疗记录:medical_records
# ============================================================


def _make_record(title: str) -> dict:
    return {
        "record_type": "检验报告",
        "title": title,
        "original_text": "血糖 5.6 mmol/L",
        "ai_summary": "大致正常",
        "structured_data": {},
        "risk_level": "low",
        "urgent_warning": False,
        "should_consult_doctor": False,
    }


def test_medical_record_isolation_and_idor(two_users):
    from services import record_service

    alice, bob = two_users["alice"], two_users["bob"]

    rec_id = record_service.create_record(alice["id"], _make_record("alice 的体检报告"))

    # alice 自己看得到
    assert len(record_service.list_records(alice["id"])) == 1
    assert record_service.get_record(alice["id"], rec_id) is not None

    # bob 列表里没有,按 id 直接拿也拿不到(不泄露存在性)
    assert record_service.list_records(bob["id"]) == []
    assert record_service.get_record(bob["id"], rec_id) is None

    # IDOR:bob 尝试删 alice 的记录 → 静默 no-op,alice 的数据还在
    record_service.delete_record(bob["id"], rec_id)
    assert record_service.get_record(alice["id"], rec_id) is not None

    # 反向:bob 自己的数据 alice 也看不到
    bob_rec = record_service.create_record(bob["id"], _make_record("bob 的病历"))
    assert record_service.get_record(alice["id"], bob_rec) is None
    assert len(record_service.list_records(alice["id"])) == 1


# ============================================================
# 各类计划:fitness / diet / rehab / posture
# ============================================================


def _plan_cases():
    """返回 (service_module, save_kwargs, list_get_delete 方法名)。"""
    return [
        ("services.fitness_service", {"goal": "增肌", "plan_text": "plan", "safety_notes": "ok"}),
        ("services.diet_service", {"header_summary": "减脂饮食", "plan_text": "plan", "safety_notes": "ok"}),
        ("services.rehab_service", {"target_condition": "腰痛", "phase": "急性期", "plan_text": "plan", "safety_notes": "ok"}),
        ("services.posture_service", {"target_condition": "圆肩", "training_level": "初级", "plan_text": "plan", "safety_notes": "ok"}),
    ]


@pytest.mark.parametrize(
    "module_path, save_kwargs",
    [(c[0], c[1]) for c in _plan_cases()],
    ids=[c[0].split(".")[-1] for c in _plan_cases()],
)
def test_plan_isolation_and_idor(two_users, module_path, save_kwargs):
    import importlib

    svc = importlib.import_module(module_path)
    alice, bob = two_users["alice"], two_users["bob"]

    plan_id = svc.save_plan(alice["id"], **save_kwargs)

    # alice 看得到,bob 看不到
    assert len(svc.list_plans(alice["id"])) == 1
    assert svc.get_plan(alice["id"], plan_id) is not None
    assert svc.list_plans(bob["id"]) == []
    assert svc.get_plan(bob["id"], plan_id) is None

    # IDOR:bob 删不掉 alice 的计划
    svc.delete_plan(bob["id"], plan_id)
    assert svc.get_plan(alice["id"], plan_id) is not None


def test_rehab_set_plan_status_cannot_touch_other_user(two_users):
    """``set_plan_status`` 也是吃 id 的接口,跨用户必须 no-op。"""
    from services import rehab_service

    alice, bob = two_users["alice"], two_users["bob"]
    plan_id = rehab_service.save_plan(
        alice["id"], target_condition="腰痛", phase="急性期",
        plan_text="plan", safety_notes="ok",
    )

    # bob 试图把 alice 的计划标记为 stopped → 不生效
    rehab_service.set_plan_status(bob["id"], plan_id, "stopped", reason="idr attempt")
    alice_plan = rehab_service.get_plan(alice["id"], plan_id)
    assert alice_plan["status"] == "active"


def test_rehab_feedback_cannot_attach_to_other_users_plan(two_users):
    """``add_feedback`` 必须校验 rehab_plan_id 归属,防 IDOR 写入。"""
    from services import rehab_feedback_service, rehab_service

    alice, bob = two_users["alice"], two_users["bob"]
    plan_id = rehab_service.save_plan(
        alice["id"], target_condition="腰痛", phase="急性期",
        plan_text="plan", safety_notes="ok",
    )

    # bob 试图给 alice 的计划挂反馈 → 必须拒绝,且不写入任何行
    with pytest.raises(ValueError):
        rehab_feedback_service.add_feedback(
            bob["id"], rehab_plan_id=plan_id, day="第1天",
            exercise_id="ex1", exercise_name="动作", completed=True,
            pain_score=0, swelling=False, difficulty="ok", notes="idr",
        )
    assert rehab_feedback_service.list_feedback(alice["id"], plan_id) == []

    # alice 自己写 → 正常落库
    rehab_feedback_service.add_feedback(
        alice["id"], rehab_plan_id=plan_id, day="第1天",
        exercise_id="ex1", exercise_name="动作", completed=True,
        pain_score=0, swelling=False, difficulty="ok", notes="ok",
    )
    assert len(rehab_feedback_service.list_feedback(alice["id"], plan_id)) == 1


# ============================================================
# 用户档案:user_profiles
# ============================================================


def test_profile_isolation(two_users):
    from services import profile_service

    alice, bob = two_users["alice"], two_users["bob"]

    profile_service.save_profile(alice["id"], {"name": "Alice", "allergies": "花生"})

    alice_profile = profile_service.get_profile(alice["id"])
    assert alice_profile.get("name") == "Alice"
    assert alice_profile.get("allergies") == "花生"

    # bob 的档案绝不能出现 alice 的值(bob 注册时建了空行)
    bob_profile = profile_service.get_profile(bob["id"])
    assert bob_profile.get("name") in (None, "")
    assert bob_profile.get("allergies") in (None, "")


# ============================================================
# 待确认提议:pending_proposals(含 IDOR 统一错误)
# ============================================================


def test_proposal_isolation_and_idor(two_users):
    from services import proposal_service

    alice, bob = two_users["alice"], two_users["bob"]

    created = proposal_service.create_profile_proposal(
        alice["id"], field="allergies", proposed_value="海鲜", reason="体检提示"
    )
    assert created["ok"] is True
    pid = created["proposal_id"]

    # alice 看得到,bob 看不到
    assert len(proposal_service.list_pending_proposals(alice["id"])) == 1
    assert proposal_service.list_pending_proposals(bob["id"]) == []
    assert proposal_service.get_proposal(bob["id"], pid) is None

    # IDOR:bob 接受/拒绝 alice 的提议 → 统一返回"不存在或无权访问",
    # 且 alice 的提议状态仍是 pending(没被 bob 处理掉)
    accept_res = proposal_service.accept_proposal(bob["id"], pid, mode="overwrite")
    assert accept_res["ok"] is False
    assert "无权访问" in accept_res["error"]

    reject_res = proposal_service.reject_proposal(bob["id"], pid)
    assert reject_res["ok"] is False
    assert "无权访问" in reject_res["error"]

    alice_prop = proposal_service.get_proposal(alice["id"], pid)
    assert alice_prop["status"] == "pending"

    # bob 真的接受时,只能接受自己的;接受后 alice 档案不受影响
    bob_pid = proposal_service.create_profile_proposal(
        bob["id"], field="allergies", proposed_value="芒果", reason=""
    )["proposal_id"]
    proposal_service.accept_proposal(bob["id"], bob_pid, mode="overwrite")
    from services import profile_service
    assert profile_service.get_profile(alice["id"]).get("allergies") in (None, "")
    assert profile_service.get_profile(bob["id"]).get("allergies") == "芒果"


# ============================================================
# 操作日志:operation_logs(含 NULL 日志不向普通用户泄露,Q11/Q17.2)
# ============================================================


def test_operation_log_isolation_and_null_hidden(two_users):
    from services import log_service

    alice, bob = two_users["alice"], two_users["bob"]

    # 注意:register 本身已为 alice/bob 各写了一条 register_success 日志,
    # 所以这里不用"列表为空",而是断言 bob 看不到 alice 这条具体日志。
    bob_log_ids_before = {log["id"] for log in log_service.list_logs(bob["id"])}
    alice_log_id = log_service.log(
        log_type="custom", source="test", summary="alice 的操作", user_id=alice["id"]
    )

    # bob 的列表里没有 alice 这条,按 id 也拿不到
    bob_log_ids_after = {log["id"] for log in log_service.list_logs(bob["id"])}
    assert alice_log_id not in bob_log_ids_after
    assert bob_log_ids_after == bob_log_ids_before  # 没有因 alice 写入而多出任何东西
    assert log_service.get_log(bob["id"], alice_log_id) is None

    # alice 自己按 id 拿得到
    assert log_service.get_log(alice["id"], alice_log_id) is not None

    # 未认证事件(user_id=None,如 login_fail)不进任何普通用户的列表(Q11/Q17.2)
    log_service.log(
        log_type="auth", source="auth_service",
        summary="login_fail", user_id=None,
        input_json={"attempted_username": "alice", "failure_reason": "wrong_password"},
    )
    assert all(log["user_id"] is not None for log in log_service.list_logs(alice["id"]))
    assert all(log["user_id"] is not None for log in log_service.list_logs(bob["id"]))
    # NULL 日志 id 不会泄露给任何用户
    null_logs = [
        log for log in log_service.list_logs(alice["id"]) + log_service.list_logs(bob["id"])
        if log["summary"] == "login_fail"
    ]
    assert null_logs == []
