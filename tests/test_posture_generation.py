"""测试体态调整方案生成功能。

基于 FEATURE_LIST.md 功能 27 的功能描述：
- 输入：体态问题 + 训练强度 + 额外补充（可选）
- 输出：ok/bool + target_condition/training_level/plan_text/safety_notes/plan_json
- 安全要求：red_flags(≥3) + safety_notes + recommended_specialist
"""

import json
from pathlib import Path


class TestPostureProtocol:
    """体态协议库验证"""

    PROTOCOL_PATH = Path("data/knowledge_sources/posture/protocol_library.json")

    def setup_method(self):
        self.data = json.loads(self.PROTOCOL_PATH.read_text(encoding="utf-8"))

    def test_minimum_protocols(self):
        assert len(self.data) >= 2, f"体态protocol不足2个，实际{len(self.data)}"

    def test_each_protocol_has_principles(self):
        for p in self.data:
            assert p.get("principles"), f"{p.get('condition')} 缺少 principles"

    def test_each_protocol_has_red_flag_signals(self):
        for p in self.data:
            assert p.get("red_flag_signals"), f"{p.get('condition')} 缺少 red_flag_signals"


class TestPostureExerciseLibrary:
    """体态动作库验证"""

    EXERCISE_PATH = Path("data/knowledge_sources/posture/exercise_library.json")

    def setup_method(self):
        self.data = json.loads(self.EXERCISE_PATH.read_text(encoding="utf-8"))

    def test_minimum_exercises(self):
        assert len(self.data) >= 8, f"体态动作不足8个，实际{len(self.data)}"

    def test_each_exercise_has_allowed_levels(self):
        for ex in self.data:
            assert ex.get("allowed_levels"), f"{ex.get('exercise_id')} 缺少 allowed_levels"

    def test_each_exercise_has_instructions(self):
        for ex in self.data:
            assert ex.get("instructions"), f"{ex.get('exercise_id')} 缺少 instructions"


class TestPostureService:
    """体态调整方案生成测试"""

    def test_generate_plan_returns_ok_or_false(self):
        from services.posture_service import generate_plan

        result = generate_plan(0, condition="forward_head_posture", training_level="gentle")
        assert "ok" in result
        if result.get("ok"):
            assert result.get("plan_text"), "ok=True 但 plan_text 为空"
        else:
            assert result.get("reason"), "ok=False 但 reason 为空"

    def test_generate_unknown_condition_returns_ok_false(self):
        from services.posture_service import generate_plan

        result = generate_plan(0, condition="unknown_condition")
        assert result["ok"] is False, "未知 condition 应返回 ok=False"

    def test_posture_plan_schema_has_safety(self):
        """验证 PosturePlan schema 安全字段"""
        schema_text = Path("agents/schemas.py").read_text(encoding="utf-8")
        for field in ["red_flags", "safety_notes", "recommended_specialist", "principles"]:
            assert field in schema_text, f"PosturePlan 缺少 {field}"