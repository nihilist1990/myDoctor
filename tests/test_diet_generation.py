"""测试饮食计划生成功能。

基于 FEATURE_LIST.md 功能 19 的功能描述：
- 输入：用户额外诉求（可选）
- 输出：header_summary/plan_text/safety_notes/plan_json
- 安全要求：evidence_basis 必须标注依据来源，avoid_foods 覆盖过敏/用药相互作用
"""

import pytest
from pathlib import Path


class TestDietContext:
    """饮食上下文装配测试"""

    def test_build_diet_context_returns_required_fields(self):
        from services.diet_service import build_diet_context

        context = build_diet_context(0, "")
        required = ["name", "chronic_conditions", "allergies", "medical_summaries"]
        for key in required:
            assert key in context, f"context 缺少 {key}"

    def test_build_diet_context_includes_user_intent(self):
        from services.diet_service import build_diet_context

        context = build_diet_context(0, "我想减脂")
        # user_intent 应该出现在 medical_summaries 或 context 中
        assert "user_intent" in context

    def test_medical_summaries_format(self):
        from services.diet_service import build_diet_context

        context = build_diet_context(0, "")
        assert isinstance(context["medical_summaries"], str)


class TestDietPlanStorage:
    """饮食计划持久化测试"""

    def test_save_and_list_plan(self):
        from services.auth_service import register
        from services.diet_service import save_plan, list_plans, delete_plan
        from storage.db import get_connection

        # 饮食计划 user_id → users.id 有 FOREIGN KEY,必须先建一个真用户。
        # 测试场景下 register 抛 "用户名已占用" 也行,我们只是拿 id,不在乎冲突。
        TEST_USER = "tdstore01"
        try:
            user = register(TEST_USER, "Test1234")
        except ValueError:
            with get_connection() as conn:
                row = conn.execute(
                    "SELECT id FROM users WHERE username = ?",
                    (TEST_USER,),
                ).fetchone()
            user = {"id": int(row["id"])}
        uid = int(user["id"])

        plan_id = save_plan(
            uid,
            header_summary="测试计划",
            plan_text="测试内容",
            safety_notes="安全提示",
        )
        assert plan_id > 0, "保存计划返回 id 无效"

        plans = list_plans(uid)
        assert any(p["id"] == plan_id for p in plans), "列表中没有新保存的计划"

        delete_plan(uid, plan_id)
        plans = list_plans(uid)
        assert not any(p["id"] == plan_id for p in plans), "删除后计划仍存在"


class TestDietPlanSafety:
    """饮食计划安全字段验证"""

    def test_diet_plan_schema_has_safety(self):
        """验证 DietPlan schema 包含必要安全字段"""
        schema_text = Path("agents/schemas.py").read_text(encoding="utf-8")
        for field in ["safety_notes", "evidence_basis", "avoid_foods", "header_summary"]:
            assert field in schema_text, f"DietPlan 缺少 {field}"


class TestFoodData:
    """食物成分表数据验证"""

    CSV_PATH = Path("data/knowledge_sources/food_composition_sample.csv")

    def test_food_csv_exists(self):
        assert self.CSV_PATH.exists(), "食物成分表 CSV 不存在"

    def test_food_csv_has_data(self):
        import csv

        with self.CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) >= 150, f"数据不足150条，实际{len(rows)}"

    def test_food_csv_has_required_fields(self):
        import csv

        with self.CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            fields = reader.fieldnames or []
        required = ["food_name", "category", "energy_kcal", "protein_g", "fat_g", "carb_g"]
        for field in required:
            assert field in fields, f"缺少 {field}"

    def test_food_csv_has_diverse_categories(self):
        import csv

        with self.CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        categories = set(r["category"] for r in rows if r.get("category"))
        assert len(categories) >= 5, f"食物类别不足5种，实际{len(categories)}"