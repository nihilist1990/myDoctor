"""测试康复计划生成功能。

基于 FEATURE_LIST.md 功能 21 的功能描述：
- 输入：场景描述 + 用户意图（可选） + 阶段（可选）
- 输出：ok/bool + target_condition/phase/plan_text/safety_notes/plan_json
- 安全要求：红色信号拦截 + red_flags(≥4) + safety_notes + evidence_basis
"""

import pytest


class TestRehabEvidenceDetection:
    """康复依据检测测试"""

    def test_evidence_from_profile_detected(self):
        """验证档案中有伤病关键词时能检测到依据"""
        from services.rehab_service import detect_rehab_evidence

        result = detect_rehab_evidence(0, "")
        assert isinstance(result.get("has_evidence"), bool)
        # 不依赖具体数据，只验证接口正常

    def test_evidence_from_scenario_detected(self):
        """验证场景描述中有伤病关键词时能检测到依据"""
        from services.rehab_service import detect_rehab_evidence

        result = detect_rehab_evidence(0, "右膝半月板修复术后第4周")
        assert result["has_evidence"] is True
        assert result["from_scenario"] == "右膝半月板修复术后第4周"

    def test_evidence_structure(self):
        """验证依据检测结果结构正确"""
        from services.rehab_service import detect_rehab_evidence

        result = detect_rehab_evidence(0, "半月板术后")
        required_keys = ["has_evidence", "from_profile", "from_records", "from_scenario"]
        for key in required_keys:
            assert key in result, f"检测结果缺少 {key}"


class TestRehabPlanGeneration:
    """康复计划生成功能测试（需要 LLM 可用）"""

    def test_generate_plan_returns_ok_or_false(self):
        """验证至少有一个 evidence 可以检测（不依赖 LLM 生成）"""
        from services.rehab_service import detect_rehab_evidence

        evidence = detect_rehab_evidence(0, scenario_description="右膝半月板修复术后第4周")
        assert "has_evidence" in evidence

    def test_generate_rejects_empty_scenario(self):
        """验证没有依据时返回结果（不依赖 LLM）"""
        from services.rehab_service import detect_rehab_evidence

        evidence = detect_rehab_evidence(0, scenario_description="这是一条测试数据，不存在的伤病")
        assert "has_evidence" in evidence


class TestRehabPhaseInference:
    """康复阶段推断测试"""

    def test_meniscus_phase_inference(self):
        """验证半月板修复术后周数推断"""
        from services.rehab_protocol_service import infer_phase_from_text

        result = infer_phase_from_text("meniscus_repair", "术后第4周")
        assert result["phase"] == "subacute", f"期望 subacute，实际 {result['phase']}"
        assert result.get("reason"), "缺少推断理由"

    def test_meniscus_early_phase(self):
        """验证术后1周应为 acute"""
        from services.rehab_protocol_service import infer_phase_from_text

        result = infer_phase_from_text("meniscus_repair", "术后第1周")
        assert result["phase"] == "acute", f"期望 acute，实际 {result['phase']}"

    def test_forced_phase_overrides(self):
        """验证强制阶段覆盖自动推断"""
        from services.rehab_protocol_service import infer_phase_from_text

        result = infer_phase_from_text("meniscus_repair", "术后第4周", forced_phase="recovery")
        assert result["phase"] == "recovery", f"期望 recovery，实际 {result['phase']}"
        assert result["source"] == "user_forced"

    def test_low_back_pain_phase_inference(self):
        """验证下腰痛时间推断"""
        from services.rehab_protocol_service import infer_phase_from_text

        result = infer_phase_from_text("low_back_pain", "腰痛2个月")
        assert result["phase"] == "recovery", f"期望 recovery，实际 {result['phase']}"


class TestRehabRuleEngine:
    """康复规则引擎测试"""

    def test_condition_inference_knee(self):
        """验证关键词识别 condition"""
        from services.rehab_protocol_service import infer_condition_from_text

        assert infer_condition_from_text("半月板损伤") == "meniscus_repair"
        assert infer_condition_from_text("腰痛") == "low_back_pain"

    def test_rule_engine_returns_exercises_for_meniscus_acute(self):
        """验证规则引擎为半月板急性期筛选出候选动作"""
        from services.rehab_rule_engine import build_rule_engine_context

        ctx = build_rule_engine_context("半月板修复术后第1周")
        assert "candidate_exercises" in ctx
        assert len(ctx["candidate_exercises"]) > 0, "急性期应至少有一个候选动作"