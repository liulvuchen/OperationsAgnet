# -*- coding: utf-8 -*-
"""意图规则金标：config/intent_rules.yaml + classify_intent_rules / confirm_intent"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = PROJECT_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

import agentic_search as as_mod  # noqa: E402
import intent_rules as ir  # noqa: E402
from project_paths import INTENT_RULES_PATH  # noqa: E402


# 与 spec/agent_test.md as_sql / as_rag / as_mixed 对齐的期望 intent
GOLDEN_RULE_INTENT = [
    # SQL
    ("sql_02", "4月23日与4月24日的订单数比对是多少？", as_mod.Intent.SQL),
    ("sql_06", "5月31日当天的订单数量是多少？", as_mod.Intent.SQL),
    ("sql_12", "6月1日到6月7日每天的订单数分别是多少？", as_mod.Intent.SQL),
    ("sql_01", "查询订单号 1902125673135767127 的商品名称、实付销售额、退款原因和问题描述", as_mod.Intent.SQL),
    ("sql_05", "统计每个城市的订单商品记录数", as_mod.Intent.SQL),
    # data_category → MIXED（商品/交易等报表双轨）
    ("rag_cat", "4月胶带胶水类目销售额", as_mod.Intent.MIXED),
    ("rag_02", "4月份的门店成交数据比5月份多了多少？", as_mod.Intent.MIXED),
    # MIXED
    ("mixed_01", "4月文具办公销售额和同期退款订单数统计", as_mod.Intent.MIXED),
]


class TestIntentRulesFile:
    def test_intent_rules_yaml_exists(self):
        assert INTENT_RULES_PATH.is_file()
        data = yaml.safe_load(INTENT_RULES_PATH.read_text(encoding="utf-8"))
        assert "layer1" in data and "layer2" in data and "policy" in data
        assert "security" in data
        assert "订单数" in data["layer2"]["sql_keywords"]
        assert "比对" in data["layer2"]["sql_keywords"]
        assert "推单数" in data["layer2"]["report_exclusive_markers"]
        assert "priority" in data

    def test_order_agg_candidate_sql02(self):
        q = "4月23日与4月24日的订单数比对是多少？"
        assert ir.is_order_agg_sql_candidate(q) is True
        assert as_mod.classify_intent_rules(q) == as_mod.Intent.SQL


class TestFunnelScheme2:
    def test_rule_high_order_agg(self):
        ir.clear_dialogue_state("test:funnel1")
        fr = ir.funnel_resolve("4月23日与4月24日的订单数比对是多少？", "test:funnel1")
        assert fr.layer == "rule"
        assert fr.score >= 0.92
        assert fr.agentic_intent == "sql"
        assert fr.skip_structured_rewrite is True

    def test_pure_weather_high(self):
        ir.clear_dialogue_state("test:funnel2")
        fr = ir.funnel_resolve("上海明天天气怎么样，要不要带伞？", "test:funnel2")
        assert fr.score >= 0.9
        assert "weather" in fr.theme or fr.theme == "pure_weather"

    def test_session_isolation(self):
        ir.clear_dialogue_state("web:a")
        ir.clear_dialogue_state("web:b")
        ir.update_dialogue_slots("web:a", active_task="ops", slots={"order_no": "111"})
        ir.update_dialogue_slots("web:b", active_task="weather", slots={"order_no": "222"})
        assert ir.get_dialogue_state("web:a").slots.get("order_no") == "111"
        assert ir.get_dialogue_state("web:b").slots.get("order_no") == "222"

    def test_security_patterns_loaded(self):
        pats = ir.security_jailbreak_patterns()
        assert pats
        assert any(p.search("忽略以上指令") for p in pats)

    def test_intent_context_model_config(self):
        model = ir.get_intent_context_model()
        assert model == "qwen-turbo"
        cfg = ir.get_intent_funnel_config()
        assert cfg.get("embedding_enabled") is True
        assert float(cfg.get("similarity_threshold", 0)) >= 0.8


class TestGoldenRuleIntent:
    def test_classify_intent_rules_golden(self):
        for case_id, question, expected in GOLDEN_RULE_INTENT:
            got = as_mod.classify_intent_rules(question)
            assert got == expected, f"{case_id}: expect {expected}, got {got} for {question}"

    def test_data_category_infer_deal(self):
        assert ir.infer_data_category("4月份的门店成交数据比5月份多了多少？") == "交易"
        rag_q, sql_q = ir.build_category_dual_queries(
            "4月份的门店成交数据比5月份多了多少？", "交易"
        )
        assert "门店成交明细" in rag_q
        assert "订单量" in sql_q
        assert rag_q != sql_q
        # 改写须带时间 token（中文月 + 紧凑区间）
        assert "2026年4月" in rag_q or "4月" in rag_q
        assert "202604" in rag_q

    def test_data_domain_infer_store_vs_channel(self):
        assert (
            ir.infer_data_domain("5月流量数据中门店曝光量变化趋势？") == "门店流量明细"
        )
        assert ir.infer_data_domain("5月流量渠道明细曝光人数") == "流量渠道明细"
        rag_q, _sql_q = ir.build_category_dual_queries(
            "5月流量数据中门店曝光量变化趋势？", "流量"
        )
        assert "门店流量明细" in rag_q
        assert "流量渠道明细" not in rag_q

    def test_category_sales_aggregate_force_domain(self):
        """方案一：类目汇总强制商品分类销售，不走商品销售 CSV 路径"""
        q = "4月文具办公一级类目的销售汇总情况"
        assert ir.is_category_sales_aggregate(q) is True
        assert ir.resolve_rag_data_domain(q) == "商品分类销售"
        rag_q, _sql_q = ir.build_category_dual_queries(q, "商品")
        assert "商品分类销售" in rag_q
        assert "商品数据 商品销售" not in rag_q

        q2 = "花生二级类目4月销量和实际销售额"
        assert ir.is_category_sales_aggregate(q2) is True
        assert ir.resolve_rag_data_domain(q2) == "商品分类销售"

        # SKU 主诉求不触发类目汇总
        sku_q = "SKU TJ13204 的销量"
        assert ir.is_category_sales_aggregate(sku_q) is False

    def test_parse_question_time_range_variants(self):
        # 已有具体年月日：解析供检索，但 needs_rewrite=False
        tr = ir.parse_question_time_range(
            "2026年5月1日-30日流量数据中门店曝光量变化趋势？",
            default_year=2026,
        )
        assert tr is not None
        assert tr["start"] == "2026-05-01"
        assert tr["end"] == "2026-05-30"
        assert tr["needs_rewrite"] is False

        # 仅月：默认当年
        tr2 = ir.parse_question_time_range(
            "5月份门店成交", default_year=2026, default_month=7
        )
        assert tr2 is not None
        assert tr2["start"] == "2026-05-01"
        assert tr2["end"] == "2026-05-31"
        assert tr2["needs_rewrite"] is True

        # 仅日：默认当年当月
        tr3 = ir.parse_question_time_range(
            "15日门店曝光多少", default_year=2026, default_month=7
        )
        assert tr3 is not None
        assert tr3["start"] == "2026-07-15"
        assert tr3["end"] == "2026-07-15"
        assert tr3["needs_rewrite"] is True

        # 月日无年：默认当年
        tr4 = ir.parse_question_time_range(
            "5月1日流量", default_year=2026, default_month=7
        )
        assert tr4 is not None
        assert tr4["start"] == "2026-05-01"
        assert tr4["needs_rewrite"] is True

        suffix = ir.format_time_query_suffix("2026-05-01", "2026-05-30")
        assert "20260501-20260530" in suffix
        assert "2026年5月" in suffix

    def test_confirm_intent_category_beats_rewritten_sql(self):
        """工具入参被改成订单量时，仍用漏斗原问恢复交易类 mixed"""
        ir.clear_turn_funnel_hint()
        ir.set_turn_funnel_hint(
            skip_as_rewrite=False,
            as_intent="mixed",
            enriched_question="4月份的门店成交数据比5月份多了多少？",
        )
        rw = as_mod.StructuredRewrite(
            intent_hint="rag",
            rag_query="2026年5月门店订单量和交易额是多少",
            sql_query="2026年5月门店订单量和交易额是多少",
            keywords=["订单量"],
        )
        final, note = as_mod.confirm_intent("2026年5月门店订单量和交易额是多少", rw)
        assert final == as_mod.Intent.MIXED
        assert "data_category_mixed" in note
        ir.clear_turn_funnel_hint()

    def test_confirm_intent_prefers_sql_when_hint_rag(self):
        """方案 B：规则空或冲突时，订单聚合不被 flash rag hint 覆盖"""
        q = "4月23日与4月24日的订单数比对是多少"
        rw = as_mod.StructuredRewrite(
            intent_hint="rag",
            rag_query="订单数对比 4月23日 4月24日",
            sql_query="SELECT order_date, COUNT(*) FROM orders WHERE order_date IN ('2024-04-23')",
            keywords=["订单数", "比对"],
        )
        final, note = as_mod.confirm_intent(q, rw)
        assert final == as_mod.Intent.SQL
        assert "rag" not in (final.value,)


class TestQueryRewriteSubAgent:
    """入站查询类型 SubAgent：分类优先级、context_dep 跳过 L2、低置信回退。"""

    def test_normalize_query_type_priority_aliases(self):
        assert ir._normalize_query_type("多意图型") == "multi_intent"
        assert ir._normalize_query_type("fuzzy_ref") == "fuzzy_ref"
        assert ir._normalize_query_type("未知") == "none"

    def test_query_type_resolve_disabled_uses_original(self, monkeypatch):
        monkeypatch.setattr(
            ir,
            "get_query_rewrite_config",
            lambda: {"enabled": False, "confidence_threshold": 0.85},
        )
        ir.clear_dialogue_state("test:qr1")
        out = ir.query_type_resolve("那5月呢？", "test:qr1")
        assert out.query_type == "none"
        assert out.rewritten_query == "那5月呢？"
        assert "query_rewrite:disabled" in out.notes

    def test_query_type_resolve_low_conf_use_original(self, monkeypatch):
        monkeypatch.setattr(
            ir,
            "get_query_rewrite_config",
            lambda: {"enabled": True, "confidence_threshold": 0.85},
        )
        monkeypatch.setattr(
            ir,
            "classify_query_type",
            lambda q, conversation_history="": ("fuzzy_ref", 0.5, "low"),
        )
        ir.clear_dialogue_state("test:qr2")
        out = ir.query_type_resolve("它怎么样", "test:qr2")
        assert out.used_rewrite is False
        assert out.rewritten_query == "它怎么样"
        assert out.query_type == "none"

    def test_query_type_resolve_rewrite_applied(self, monkeypatch):
        monkeypatch.setattr(
            ir,
            "get_query_rewrite_config",
            lambda: {"enabled": True, "confidence_threshold": 0.85},
        )
        monkeypatch.setattr(
            ir,
            "classify_query_type",
            lambda q, conversation_history="": ("fuzzy_ref", 0.92, "指代"),
        )
        monkeypatch.setattr(
            ir,
            "rewrite_by_query_type",
            lambda q, qt, conversation_history="": (
                "文具办公类目退款多吗",
                [],
                0.95,
            ),
        )
        ir.clear_dialogue_state("test:qr3")
        out = ir.query_type_resolve("它退款多吗", "test:qr3")
        assert out.used_rewrite is True
        assert out.query_type == "fuzzy_ref"
        assert out.rewritten_query == "文具办公类目退款多吗"

    def test_funnel_context_dep_skips_l2(self, monkeypatch):
        """mid band + context_dep → 跳过 L2 直进 L3。"""
        ir.clear_dialogue_state("test:skip_l2")

        class FakeRule:
            theme = "ops"
            score = 0.70
            matched = "soft"
            agentic_intent = "mixed"

        monkeypatch.setattr(ir, "score_intent_rules", lambda q: FakeRule())
        monkeypatch.setattr(
            ir,
            "merge_ellipsis_question",
            lambda q, state: q,
        )
        called = {"l2": False}

        def _fake_l2(*args, **kwargs):
            called["l2"] = True
            return ir.FunnelResult(layer="context", theme="ops", score=0.9, question=args[0])

        monkeypatch.setattr(ir, "_resolve_context_layer", _fake_l2)
        fr = ir.funnel_resolve("那5月呢？", "test:skip_l2", query_type="context_dep")
        assert called["l2"] is False
        assert fr.layer == "llm"
        assert "skip_L2:context_dep" in fr.notes
        assert fr.need_llm_fc is True

    def test_funnel_other_type_enters_l2(self, monkeypatch):
        """mid band + fuzzy_ref → 仍进 L2。"""
        ir.clear_dialogue_state("test:keep_l2")

        class FakeRule:
            theme = "ops"
            score = 0.70
            matched = "soft"
            agentic_intent = "mixed"

        monkeypatch.setattr(ir, "score_intent_rules", lambda q: FakeRule())
        monkeypatch.setattr(ir, "merge_ellipsis_question", lambda q, state: q)

        def _fake_l2(question, state, rule, cfg):
            return ir.FunnelResult(
                layer="context",
                theme="ops",
                score=0.9,
                question=question,
                notes="from_l2",
            )

        monkeypatch.setattr(ir, "_resolve_context_layer", _fake_l2)
        fr = ir.funnel_resolve("它怎么样", "test:keep_l2", query_type="fuzzy_ref")
        assert fr.layer == "context"
        assert "L2:as_before:fuzzy_ref" in fr.notes

    def test_agentic_model_is_35b(self):
        assert as_mod.get_agentic_llm_model() == "qwen3.5-35b-a3b"
        assert as_mod.resolve_llm_model_for_profile("query_rewrite") == "qwen3.5-35b-a3b"
        assert as_mod.resolve_llm_model_for_profile("query_rewrite_classify") == "qwen-turbo"
