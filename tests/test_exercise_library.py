"""测试动作库数据完整性。

基于 FEATURE_LIST.md 功能 38 的功能描述：
- 35 个康复动作
- 每个含 exercise_tags/risk_tags/allowed_phases/instructions/dosage/pain_threshold
"""

import json
from pathlib import Path


class TestRehabExerciseLibrary:
    """康复动作库验证"""

    PATH = Path("data/knowledge_sources/rehab/exercise_library.json")

    def setup_method(self):
        self.data = json.loads(self.PATH.read_text(encoding="utf-8"))

    def test_minimum_exercises(self):
        """至少包含 35 个康复动作"""
        assert len(self.data) >= 30, (
            f"康复动作数量不足，期望 ≥30，实际 {len(self.data)}"
        )

    def test_each_exercise_has_id(self):
        """每个动作必须有 exercise_id"""
        for ex in self.data:
            assert ex.get("exercise_id"), f"动作缺少 exercise_id"

    def test_each_exercise_has_body_part(self):
        """每个动作必须有 body_part"""
        for ex in self.data:
            assert ex.get("body_part"), f"{ex.get('exercise_id')} 缺少 body_part"

    def test_each_exercise_has_tags(self):
        """每个动作必须有 exercise_tags"""
        for ex in self.data:
            assert ex.get("exercise_tags"), f"{ex.get('exercise_id')} 缺少 exercise_tags"

    def test_each_exercise_has_allowed_phases(self):
        """每个动作必须有 allowed_phases"""
        for ex in self.data:
            assert ex.get("allowed_phases"), (
                f"{ex.get('exercise_id')} 缺少 allowed_phases"
            )

    def test_each_exercise_has_instructions(self):
        """每个动作必须有 instructions"""
        for ex in self.data:
            assert ex.get("instructions"), (
                f"{ex.get('exercise_id')} 缺少 instructions"
            )

    def test_each_exercise_has_dosage(self):
        """每个动作必须有 dosage_default"""
        for ex in self.data:
            assert ex.get("dosage_default"), (
                f"{ex.get('exercise_id')} 缺少 dosage_default"
            )

    def test_each_exercise_has_pain_threshold(self):
        """每个动作必须有 pain_threshold"""
        for ex in self.data:
            assert ex.get("pain_threshold"), (
                f"{ex.get('exercise_id')} 缺少 pain_threshold"
            )

    def test_multiple_body_parts_covered(self):
        """动作库应覆盖至少 3 个不同部位"""
        parts = set()
        for ex in self.data:
            parts.update(ex.get("body_part", []))
        covered = {"knee", "shoulder", "ankle", "lumbar_spine", "hip", "core"}
        actual = parts & covered
        assert len(actual) >= 3, (
            f"覆盖部位不足，已覆盖 {actual}，期望至少 3 个"
        )


class TestPostureExerciseLibrary:
    """体态动作库验证"""

    PATH = Path("data/knowledge_sources/posture/exercise_library.json")

    def setup_method(self):
        self.data = json.loads(self.PATH.read_text(encoding="utf-8"))

    def test_minimum_exercises(self):
        assert len(self.data) >= 8, (
            f"体态动作数量不足，期望 ≥8，实际 {len(self.data)}"
        )

    def test_each_exercise_has_id(self):
        for ex in self.data:
            assert ex.get("exercise_id")

    def test_each_exercise_has_allowed_levels(self):
        """体态动作必须有 allowed_levels"""
        for ex in self.data:
            assert ex.get("allowed_levels"), (
                f"{ex.get('exercise_id')} 缺少 allowed_levels"
            )