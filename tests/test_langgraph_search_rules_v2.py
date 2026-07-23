# -*- coding: utf-8 -*-
"""意图规则精调单元测试（订单号主诉求、口语 mixed）"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = PROJECT_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

import agentic_search as as_mod  # noqa: E402


class TestOrderNoPrimarySql:
    def test_seed_03_is_sql_primary(self):
        q = "查询订单号 1902125673135767127 的商品名称、实付销售额、退款原因和问题描述"
        assert as_mod.is_order_no_primary_sql(q) is True
        assert as_mod.classify_intent_rules(q) == as_mod.Intent.SQL

    def test_confirm_intent_override(self):
        q = "查询订单号 1902125673135767127 的商品名称、实付销售额、退款原因和问题描述"
        rw = as_mod.StructuredRewrite(intent_hint="mixed", rag_query="x", sql_query="y")
        intent, note = as_mod.confirm_intent(q, rw)
        assert intent == as_mod.Intent.SQL
        assert "order_no_primary" in note


class TestColloquialMixed:
    def test_ext_12(self):
        q = "胶带胶水卖了多少，退款多不多"
        assert as_mod.is_colloquial_mixed(q) is True
        assert as_mod.classify_intent_rules(q) == as_mod.Intent.MIXED

    def test_confirm_override(self):
        q = "胶带胶水卖了多少，退款多不多"
        rw = as_mod.StructuredRewrite(intent_hint="sql", rag_query="", sql_query="退款")
        intent, note = as_mod.confirm_intent(q, rw)
        assert intent == as_mod.Intent.MIXED
        assert "colloquial_mixed" in note

    def test_pure_sql_not_colloquial_mixed(self):
        q = "统计每个城市的订单商品记录数"
        assert as_mod.is_colloquial_mixed(q) is False


class TestClassifyIntentRulesRegression:
    def test_seed_04_still_mixed(self):
        q = "4月文具办公销售额和同期退款订单数"
        assert as_mod.classify_intent_rules(q) == as_mod.Intent.MIXED

    def test_sku_rag(self):
        # SKU 属商品 data_category → mixed 双轨
        assert as_mod.classify_intent_rules("SKU TJ13204 的销量") == as_mod.Intent.MIXED
