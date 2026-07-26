"""测试康复协议库数据完整性。

基于 FEATURE_LIST.md 功能 37 的功能描述：
- 7 个 condition
- 每个含 2-4 个 phase
- 每个 phase 含 allowed/forbidden tags
"""

import json
from pathlib import Path


class TestRehabProtocolLibrary:
    """康复协议库验证"""

    PATH = Path("data/knowledge_sources/rehab/protocol_library.json")

    def setup_method(self):
        self.data = json.loads(self.PATH.read_text(encoding="utf-8"))

    def test_json_format_valid(self):
        """验证 JSON 文件格式正确"""
        assert isinstance(self.data, list), "protocol_library.json 应为 JSON 数组"

    def test_minimum_conditions(self):
        """至少包含 7 个 condition"""
        assert len(self.data) >= 7, (
            f"protocol 数量不足，期望 ≥7，实际 {len(self.data)}"
        )

    def test_each_protocol_has_required_fields(self):
        """每个 protocol 必须有 protocol_id/condition/phases/source"""
        for p in self.data:
            assert p.get("protocol_id"), f"protocol 缺少 protocol_id: {p.get('condition')}"
            assert p.get("condition"), f"protocol 缺少 condition"
            assert p.get("phases"), f"protocol {p['condition']} 缺少 phases"
            assert p.get("source"), f"protocol {p['condition']} 缺少 source"

    def test_each_phase_has_tags(self):
        """每个 phase 必须有 allowed_exercise_tags 和 forbidden_exercise_tags"""
        for p in self.data:
            for ph in p.get("phases", []):
                phase_name = ph.get("phase", "?")
                assert isinstance(ph.get("allowed_exercise_tags"), list), (
                    f"{p['condition']}/{phase_name} 缺少 allowed_exercise_tags"
                )
                assert isinstance(ph.get("forbidden_exercise_tags"), list), (
                    f"{p['condition']}/{phase_name} 缺少 forbidden_exercise_tags"
                )

    def test_each_phase_has_red_flags(self):
        """每个 phase 必须有至少 3 条 red_flags"""
        for p in self.data:
            for ph in p.get("phases", []):
                flags = ph.get("red_flags", [])
                assert len(flags) >= 3, (
                    f"{p['condition']}/{ph.get('phase')} red_flags 不足 3 条"
                )

    def test_each_phase_has_progression_and_regression_criteria(self):
        """每个 phase 必须有 progression_criteria 和 regression_criteria"""
        for p in self.data:
            for ph in p.get("phases", []):
                assert ph.get("progression_criteria"), (
                    f"{p['condition']}/{ph.get('phase')} 缺少 progression_criteria"
                )
                assert ph.get("regression_criteria"), (
                    f"{p['condition']}/{ph.get('phase')} 缺少 regression_criteria"
                )

    def test_each_phase_has_daily_template(self):
        """每个 phase 必须有 daily_template"""
        for p in self.data:
            for ph in p.get("phases", []):
                assert ph.get("daily_template"), (
                    f"{p['condition']}/{ph.get('phase')} 缺少 daily_template"
                )


class TestPostureProtocolLibrary:
    """体态协议库验证"""

    PATH = Path("data/knowledge_sources/posture/protocol_library.json")

    def setup_method(self):
        self.data = json.loads(self.PATH.read_text(encoding="utf-8"))

    def test_json_format_valid(self):
        assert isinstance(self.data, list)

    def test_each_protocol_has_training_levels(self):
        """每个体态 protocol 必须有 training_levels"""
        for p in self.data:
            assert p.get("training_levels"), (
                f"{p.get('condition')} 缺少 training_levels"
            )

    def test_each_level_has_goals(self):
        """每个 training_level 必须有 goals"""
        for p in self.data:
            for lv in p.get("training_levels", []):
                assert lv.get("goals"), (
                    f"{p.get('condition')}/{lv.get('level')} 缺少 goals"
                )

    def test_each_level_has_daily_template(self):
        """每个 training_level 必须有 daily_template"""
        for p in self.data:
            for lv in p.get("training_levels", []):
                assert lv.get("daily_template"), (
                    f"{p.get('condition')}/{lv.get('level')} 缺少 daily_template"
                )

    def test_each_protocol_has_red_flag_signals(self):
        """每个体态 protocol 必须有 red_flag_signals"""
        for p in self.data:
            assert p.get("red_flag_signals"), (
                f"{p.get('condition')} 缺少 red_flag_signals"
            )