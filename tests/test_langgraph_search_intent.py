# -*- coding: utf-8 -*-
"""方案二：意图校验与仲裁单元测试"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = PROJECT_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

import agentic_search as as_mod  # noqa: E402
from langgraph_search_fixtures import STRUCTURED_CONFLICT, STRUCTURED_MIXED, STRUCTURED_RAG_ONLY  # noqa: E402


class TestConfirmIntent:
    def test_intent_01_rag_agree(self):
        rw = as_mod.parse_structured_rewrite(STRUCTURED_RAG_ONLY, "4月胶带胶水销售额")
        final, note = as_mod.confirm_intent("4月胶带胶水类目销售额", rw)
        assert final == as_mod.Intent.MIXED
        assert "data_category_mixed" in note

    def test_intent_04_rule_sql_overrides_hint_rag(self):
        q = "查询订单号 1902125673135767127 的退款原因"
        rw = as_mod.parse_structured_rewrite(STRUCTURED_CONFLICT, q)
        final, note = as_mod.confirm_intent(q, rw)
        assert final == as_mod.Intent.SQL
        assert "order_no_primary" in note or "rule_wins" in note

    def test_intent_07_mixed_with_order_and_category(self):
        q = "4月文具办公销售额和订单1902125673135767127退款"
        rw = as_mod.parse_structured_rewrite(STRUCTURED_MIXED, q)
        final, _ = as_mod.confirm_intent(q, rw)
        assert final == as_mod.Intent.MIXED

    def test_intent_fallback(self):
        fb = as_mod.FallbackRewrite(rewritten_query="4月曝光")
        final, note = as_mod.confirm_intent("4月门店曝光人数", fb)
        assert final == as_mod.Intent.MIXED
        assert "data_category_mixed" in note

    def test_rag02_deal_mixed(self):
        q = "4月份的门店成交数据比5月份多了多少？"
        rw = as_mod.StructuredRewrite(
            intent_hint="rag",
            rag_query=q,
            sql_query="",
            keywords=["门店成交"],
        )
        final, note = as_mod.confirm_intent(q, rw)
        assert final == as_mod.Intent.MIXED
        assert "data_category_mixed" in note
        out, notes = as_mod.normalize_structured_rewrite(q, rw, final)
        assert out.rag_query.strip()
        assert out.sql_query.strip()
        assert out.rag_query != out.sql_query
        assert "门店成交明细" in out.rag_query or any("data_category" in n for n in notes)
