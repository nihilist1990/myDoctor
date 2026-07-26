"""测试医疗安全字段完整性。

基于 FEATURE_LIST.md 中各功能的安全要求：
- 康复计划生成时必须包含 red_flags(≥4)、safety_notes、evidence_basis
- 饮食计划生成时必须包含 safety_notes、evidence_basis
- 体态方案生成时必须包含 red_flags、safety_notes
"""

import json
from pathlib import Path


class TestRehabPlanSafety:
    """康复计划安全字段验证"""

    REHAB_PLAN_SCHEMA_PATH = Path("agents/schemas.py")

    def test_rehab_plan_schema_has_safety_fields(self):
        """验证 RehabPlan schema 包含安全字段定义"""
        schema_text = self.REHAB_PLAN_SCHEMA_PATH.read_text(encoding="utf-8")
        required = ["red_flags", "safety_notes", "evidence_basis", "recommended_specialist"]
        for field in required:
            assert field in schema_text, (
                f"RehabPlan schema 中缺少 {field} 字段定义"
            )

    def test_rehab_exercise_has_pain_threshold(self):
        """验证 RehabExercise schema 包含 pain_threshold"""
        schema_text = self.REHAB_PLAN_SCHEMA_PATH.read_text(encoding="utf-8")
        assert "pain_threshold" in schema_text, "RehabExercise 缺少 pain_threshold"

    def test_rehab_exercise_has_exercise_id(self):
        """验证 RehabExercise schema 包含 exercise_id"""
        schema_text = self.REHAB_PLAN_SCHEMA_PATH.read_text(encoding="utf-8")
        assert "exercise_id" in schema_text, "RehabExercise 缺少 exercise_id"


class TestDietPlanSafety:
    """饮食计划安全字段验证"""

    DIET_SCHEMA_PATH = Path("agents/schemas.py")

    def test_diet_plan_has_safety_fields(self):
        """验证 DietPlan schema 包含安全字段"""
        schema_text = self.DIET_SCHEMA_PATH.read_text(encoding="utf-8")
        assert "safety_notes" in schema_text, "DietPlan 缺少 safety_notes"
        assert "evidence_basis" in schema_text, "DietPlan 缺少 evidence_basis"
        assert "avoid_foods" in schema_text, "DietPlan 缺少 avoid_foods"


class TestPosturePlanSafety:
    """体态方案安全字段验证"""

    POSTURE_SCHEMA_PATH = Path("agents/schemas.py")

    def test_posture_plan_has_safety_fields(self):
        """验证 PosturePlan schema 包含安全字段"""
        schema_text = self.POSTURE_SCHEMA_PATH.read_text(encoding="utf-8")
        assert "red_flags" in schema_text, "PosturePlan 缺少 red_flags"
        assert "safety_notes" in schema_text, "PosturePlan 缺少 safety_notes"
        assert "recommended_specialist" in schema_text, "PosturePlan 缺少 recommended_specialist"


class TestRehabFeedbackSafety:
    """康复反馈系统安全验证"""

    FB_SCHEMA_PATH = Path("services/rehab_feedback_service.py")

    def test_evaluate_feedback_exists(self):
        """验证反馈评估函数存在"""
        text = self.FB_SCHEMA_PATH.read_text(encoding="utf-8")
        assert "def evaluate_feedback" in text, "缺少 evaluate_feedback 函数"
        assert "def analyze_plan_feedback" in text, "缺少 analyze_plan_feedback 函数"

    def test_feedback_levels_defined(self):
        """验证反馈评估包含 danger/warn 级别"""
        text = self.FB_SCHEMA_PATH.read_text(encoding="utf-8")
        assert "danger" in text, "反馈评估缺少 danger 级别"
        assert "warn" in text, "反馈评估缺少 warn 级别"


class TestMedicalDisclaimer:
    """医疗免责声明验证"""

    PROMPTS_PATH = Path("agents/prompts.py")

    def test_disclaimer_in_prompts(self):
        """验证 prompt 中包含医疗免责声明"""
        text = self.PROMPTS_PATH.read_text(encoding="utf-8")
        assert "不替代医生" in text or "不替代医生诊断" in text, "prompt 中缺少医疗免责声明"
        assert "MEDICAL_SAFETY_DISCLAIMER" in text, "prompt 中缺少 MEDICAL_SAFETY_DISCLAIMER"


class TestFoodData:
    """食物成分表数据完整性验证"""

    FOOD_PATH = Path("data/knowledge_sources/food_composition_sample.csv")

    def test_food_csv_has_data(self):
        """验证食物成分表有足够数据"""
        import csv

        with self.FOOD_PATH.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) >= 150, f"食物成分表数据不足150条，实际{len(rows)}"

    def test_food_csv_has_required_fields(self):
        """验证食物成分表包含必要字段"""
        import csv

        with self.FOOD_PATH.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            fields = reader.fieldnames or []
        required = ["food_name", "category", "energy_kcal", "protein_g", "fat_g", "carb_g"]
        for field in required:
            assert field in fields, f"食物成分表缺少 {field} 字段"