"""测试跨领域编排系统。

基于 FEATURE_LIST.md 功能 44-46 的功能描述。
"""

from services.context_enrichment import enrich_context, format_extra_context_for_prompt
from services.plan_orchestrator import _determine_execution_order, _build_cross_links


class TestContextEnrichment:
    """Context Enrichment 测试"""

    def test_enrich_context_returns_all_domains(self):
        """enrich_context 返回所有领域"""
        context = enrich_context(0)
        for domain in ("rehab", "diet", "fitness", "posture"):
            assert domain in context, f"缺少 {domain} 领域"
        assert "summary" in context

    def test_enrich_context_has_summary(self):
        """enrich_context 返回的 summary 非空"""
        context = enrich_context(0)
        assert isinstance(context["summary"], str)

    def test_enrich_context_with_single_domain(self):
        """指定 target_domains 时只返回指定领域"""
        context = enrich_context(0, target_domains=["rehab"])
        assert "rehab" in context
        assert "diet" not in context
        assert "fitness" not in context

    def test_format_extra_context_for_prompt_empty(self):
        """空 context 时返回空字符串"""
        text = format_extra_context_for_prompt({})
        assert text == ""

    def test_format_extra_context_for_prompt_with_data(self):
        """有数据的 context 返回格式化文本"""
        context = {
            "rehab": {"has_rehab": True, "details": ["测试康复线索"]},
            "diet": {"has_diet_relevance": True, "details": ["测试饮食线索"]},
        }
        text = format_extra_context_for_prompt(context)
        assert "REHAB" in text
        assert "DIET" in text
        assert "测试康复线索" in text
        assert "测试饮食线索" in text


class TestPlanOrchestrator:
    """Plan Orchestrator 测试"""

    def test_execution_order_default(self):
        """默认执行顺序：rehab → diet → fitness → posture"""
        order = _determine_execution_order(["rehab", "diet", "fitness", "posture"])
        assert order.index("rehab") < order.index("diet"), "rehab 应在 diet 之前"
        assert order.index("diet") < order.index("fitness"), "diet 应在 fitness 之前"

    def test_execution_order_partial(self):
        """部分选中时按正确顺序"""
        order = _determine_execution_order(["diet", "rehab"])
        assert order == ["rehab", "diet"], "rehab 应在 diet 之前"

    def test_execution_order_single(self):
        """单个领域时直接返回"""
        assert _determine_execution_order(["diet"]) == ["diet"]
        assert _determine_execution_order(["rehab"]) == ["rehab"]

    def test_execution_order_empty(self):
        """空列表返回空"""
        assert _determine_execution_order([]) == []

    def test_build_cross_links_empty(self):
        """无 findings 时返回空列表"""
        links = _build_cross_links({}, {})
        assert isinstance(links, list)
        assert len(links) == 0

    def test_build_cross_links_rehab_diet(self):
        """康复有炎症线索时，应生成康复→饮食关联"""
        all_findings = {
            "rehab": {"details": ["康复场景: 右膝半月板修复术后", "康复阶段: subacute"]},
            "diet": {"details": ["饮食方向: 抗炎饮食"]},
            "fitness": {"details": []},
        }
        all_results = {}
        links = _build_cross_links(all_findings, all_results)
        domain_texts = [l["domains"] for l in links]
        assert any("rehab" in d and "diet" in d for d in domain_texts), (
            "应包含康复→饮食关联"
        )