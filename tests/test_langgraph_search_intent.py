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


class TestCategoryAggregateSubtasks:
    def test_build_subtasks_disable_bm25_and_force_domain(self):
        q = "4月文具办公一级类目的销售汇总情况"
        rw = as_mod.StructuredRewrite(
            intent_hint="mixed",
            rag_query="4月文具办公销售额 商品数据 商品销售",
            sql_query="4月订单量",
            keywords=["文具办公"],
        )
        notes: list[str] = []
        tasks = as_mod.build_subtasks_from_structured(q, as_mod.Intent.MIXED, rw, notes)
        rag = next(t for t in tasks if t.task_type == as_mod.TaskType.RAG)
        assert rag.data_domain == "商品分类销售"
        assert rag.disable_bm25 is True
        assert rag.force_bm25 is False
        # 路径噪声已压缩；领域由 metadata 承担
        assert "文具办公" in rag.query
        assert "商品数据" not in rag.query
        assert "商品分类销售" not in rag.query
        assert "category_aggregate_disable_bm25" in notes


class TestRewriteDecide:
    def test_parse_rewrite_decide_fields(self):
        raw = """{
          "need_rewrite": true,
          "confidence": 72,
          "reason": "需拆分双轨",
          "intent_hint": "mixed",
          "rag_query": "4月文具办公销售额",
          "sql_query": "4月退款订单数",
          "keywords": ["文具办公"],
          "time_range": null,
          "entities": {"order_no": "", "sku": "", "barcode": ""}
        }"""
        decide = as_mod.parse_rewrite_decide(raw, "4月文具办公销售额和退款")
        assert decide.need_rewrite is True
        assert decide.confidence == 72
        assert isinstance(decide.rewrite, as_mod.StructuredRewrite)
        assert decide.rewrite.intent_hint == "mixed"

    def test_threshold_use_original_when_confidence_above_90(self):
        decide = as_mod.RewriteDecideResult(
            rewrite=as_mod.StructuredRewrite(
                intent_hint="sql",
                rag_query="改写后的RAG",
                sql_query="改写后的SQL",
            ),
            need_rewrite=False,
            confidence=96.0,
            reason="已完整",
        )
        applied = as_mod.apply_rewrite_decide_threshold(
            "查询订单号 1902125673135767127 的退款原因",
            decide,
            threshold=90,
            funnel_intent="sql",
        )
        assert applied.used_original is True
        assert "rewrite_decide:use_original" in applied.notes
        assert isinstance(applied.rewrite, as_mod.StructuredRewrite)
        assert "改写后的SQL" not in applied.rewrite.sql_query
        assert "1902125673135767127" in applied.rewrite.sql_query

    def test_threshold_use_rewrite_when_confidence_at_or_below_90(self):
        decide = as_mod.RewriteDecideResult(
            rewrite=as_mod.StructuredRewrite(
                intent_hint="mixed",
                rag_query="报表侧问句",
                sql_query="订单侧问句",
            ),
            need_rewrite=True,
            confidence=90.0,
            reason="需改写",
        )
        applied = as_mod.apply_rewrite_decide_threshold(
            "原问",
            decide,
            threshold=90,
        )
        assert applied.used_original is False
        assert "rewrite_decide:use_rewrite" in applied.notes
        assert applied.rewrite.rag_query == "报表侧问句"
        assert applied.rewrite.sql_query == "订单侧问句"

    def test_funnel_skip_as_rewrite_no_longer_bypasses_llm(self):
        """漏斗 skip_as_rewrite 不得跳过 rewrite_decide LLM"""
        from unittest.mock import patch

        decide = as_mod.RewriteDecideResult(
            rewrite=as_mod.StructuredRewrite(
                intent_hint="rag",
                rag_query="LLM改写问句",
                sql_query="",
            ),
            need_rewrite=True,
            confidence=40.0,
            reason="test",
        )
        state = {
            "question": "4月曝光",
            "cfg": {
                "structured_rewrite": True,
                "rewrite_decide_enabled": True,
                "rewrite_decide_confidence_threshold": 90,
            },
            "trace": as_mod.SearchTrace(question="4月曝光", intent=""),
        }
        with patch.object(as_mod, "rewrite_decide_query", return_value=decide) as mock_decide:
            with patch(
                "intent_rules.get_turn_funnel_hint",
                return_value={
                    "skip_as_rewrite": True,
                    "as_intent": "rag",
                    "enriched_question": "4月曝光",
                },
            ):
                out = as_mod._node_structured_rewrite(state)
        mock_decide.assert_called_once()
        assert "funnel_skip_rewrite" not in out["trace"].notes
        assert "rewrite_decide:use_rewrite" in out["trace"].notes
        assert out["rewrite"].rag_query == "LLM改写问句"
