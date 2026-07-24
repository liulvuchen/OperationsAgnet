# -*- coding: utf-8 -*-
"""Agentic Search 编排器单元测试（mock RAG/SQL 后端）"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = PROJECT_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

import agentic_search as as_mod  # noqa: E402
from langgraph_search_fixtures import STRUCTURED_MIXED, STRUCTURED_RAG_ONLY  # noqa: E402


@dataclass
class FakeRetrievalResult:
    score: float
    is_parent_context: bool = False
    text: str = "片段"
    source_file: str = "美团/商品数据/商品销售/a.csv"
    row_number: int = 2
    heading_path: str | None = None
    parent_chunk_id: str | None = None
    store_name: str = "鲸条甄选超市（大居店）"
    store_id: str = "29800447"
    store_city: str = "上海"
    date_range: str = "20260401-20260430"
    chunk_id: str = "abc"
    vector_score: float = 0.5
    bm25_score: float = 0.3
    hybrid_score: float = 0.4


class TestClassifyIntent:
    def test_rag_keywords(self):
        # 类目命中 data_category=商品 → 双轨 mixed
        assert as_mod.classify_intent("4月胶带胶水类目销售额") == as_mod.Intent.MIXED

    def test_sql_order_no(self):
        q = "查询订单号 1902125673135767127 的退款原因"
        assert as_mod.classify_intent(q) == as_mod.Intent.SQL

    def test_mixed(self):
        q = "4月文具办公销售额和同期退款订单数统计"
        assert as_mod.classify_intent(q) == as_mod.Intent.MIXED


class TestEvaluateRag:
    def test_sufficient_when_score_high(self):
        results = [FakeRetrievalResult(score=0.8, is_parent_context=False)]
        ok, top, count, reason = as_mod.evaluate_rag(results, None, {"rerank_threshold": 0.35})
        assert ok is True
        assert count == 1
        assert reason == ""

    def test_insufficient_when_low_score(self):
        results = [FakeRetrievalResult(score=0.1, is_parent_context=False)]
        ok, _, _, reason = as_mod.evaluate_rag(results, None, {"rerank_threshold": 0.35})
        assert ok is False
        assert "rerank" in reason


class TestEvaluateSql:
    def test_success_output(self):
        out = "执行的 SQL:\nSELECT 1\n\n查询结果:\n| a |\n|---|\n| 1 |"
        assert as_mod.evaluate_sql(out) is True

    def test_fail_markers(self):
        assert as_mod.evaluate_sql("查询无结果。") is False
        assert as_mod.evaluate_sql("无法生成有效 SQL") is False


class TestDecomposeQuestion:
    def test_rag_single_task(self):
        tasks = as_mod.decompose_question("4月曝光人数", as_mod.Intent.RAG)
        assert len(tasks) == 1
        assert tasks[0].task_type == as_mod.TaskType.RAG

    def test_sql_single_task(self):
        tasks = as_mod.decompose_question("统计退款订单", as_mod.Intent.SQL)
        assert len(tasks) == 1
        assert tasks[0].task_type == as_mod.TaskType.SQL

    @patch.object(as_mod, "call_llm")
    def test_mixed_llm_decompose(self, mock_llm):
        mock_llm.return_value = '[{"type":"rag","query":"4月文具销售额"},{"type":"sql","query":"退款订单数"}]'
        tasks = as_mod.decompose_question("混合问题", as_mod.Intent.MIXED)
        assert len(tasks) == 2
        assert tasks[0].task_type == as_mod.TaskType.RAG
        assert tasks[1].task_type == as_mod.TaskType.SQL


class TestAgenticSearchIntegrationMock:
    def _make_rag_mock(self):
        rag = MagicMock()
        hit = FakeRetrievalResult(score=0.9, is_parent_context=False)
        rag.search.return_value = ([hit], MagicMock())
        rag.build_context.return_value = "ctx"
        rag.format_citations.return_value = "cite"
        rag.warmup_models.return_value = None
        return rag

    def _make_sql_mock(self):
        sql = MagicMock()
        sql.query_database.return_value = (
            "执行的 SQL:\nSELECT 1\n\n查询结果:\n| n |\n|---|\n| 1 |"
        )
        return sql

    @patch.object(as_mod, "rewrite_decide_query")
    @patch.object(as_mod, "expand_rag_query", side_effect=lambda t, a, r, k="": t.query)
    @patch.object(as_mod, "refine_sql_query", side_effect=lambda t, a, o: t.query)
    def test_rag_only_flow(self, _rw_sql, _rw_rag, mock_structured):
        mock_structured.return_value = as_mod.RewriteDecideResult(
            rewrite=as_mod.parse_structured_rewrite(
                STRUCTURED_RAG_ONLY, "4月胶带胶水销售额"
            ),
            need_rewrite=True,
            confidence=50.0,
            reason="test",
        )
        rag = self._make_rag_mock()
        _, output, trace = as_mod.agentic_search(
            "4月胶带胶水销售额",
            get_rag_qa=lambda: rag,
            get_sql_vanna=lambda: MagicMock(),
            get_vanna=lambda: MagicMock(),
        )
        assert trace.intent == "rag"
        assert "【Agentic Search 过程】" in output
        assert "ctx" in output
        rag.search.assert_called()

    @patch.object(as_mod, "rewrite_decide_query")
    @patch.object(as_mod, "expand_rag_query", side_effect=lambda t, a, r, k="": t.query)
    @patch.object(as_mod, "refine_sql_query", side_effect=lambda t, a, o: t.query)
    def test_mixed_parallel_flow(self, _rw_sql, _rw_rag, mock_structured):
        mock_structured.return_value = as_mod.RewriteDecideResult(
            rewrite=as_mod.parse_structured_rewrite(STRUCTURED_MIXED, "混合问题"),
            need_rewrite=True,
            confidence=50.0,
            reason="test",
        )
        rag = self._make_rag_mock()
        sql = self._make_sql_mock()
        vn = MagicMock()

        _, output, trace = as_mod.agentic_search(
            "4月文具办公销售额和同期退款订单数",
            get_rag_qa=lambda: rag,
            get_sql_vanna=lambda: sql,
            get_vanna=lambda: vn,
        )

        assert trace.intent == "mixed"
        assert len(trace.sub_results) == 2
        assert "知识库" in output
        assert "订单库" in output
        sql.query_database.assert_called_once()


class TestAgenticFlashModelRouting:
    def test_flash_profiles_use_agentic_llm_model(self):
        assert as_mod.get_agentic_llm_model() == "qwen-flash"
        assert as_mod.resolve_llm_model_for_profile("agentic_classify") == "qwen-flash"
        assert as_mod.resolve_llm_model_for_profile("agentic_rewrite") == "qwen-flash"
        assert as_mod.resolve_llm_model_for_profile("guard_classify") == "qwen-flash"

    def test_non_flash_profile_keeps_plus(self):
        assert as_mod.resolve_llm_model_for_profile("rag_answer") == "qwen3.7-plus"


class TestNormalizeSqlQueryGuard:
    def test_reject_raw_sql_query(self):
        q = "查询订单号 1902125673135767127 的商品名称、实付销售额、退款原因和问题描述"
        rw = as_mod.StructuredRewrite(
            intent_hint="sql",
            rag_query="",
            sql_query=(
                "SELECT order_id, sku_name FROM orders "
                "WHERE order_id = '1902125673135767127'"
            ),
            keywords=[],
            time_range=None,
            entities=as_mod.Entities(order_no="1902125673135767127"),
        )
        out, notes = as_mod.normalize_structured_rewrite(q, rw, as_mod.Intent.SQL)
        assert isinstance(out, as_mod.StructuredRewrite)
        assert out.sql_query == q
        assert "sql_query_sanitized:reject_raw_sql" in notes

    def test_order_no_primary_forces_raw_question(self):
        q = "查询订单号 1902125673135767127 的退款原因"
        rw = as_mod.StructuredRewrite(
            intent_hint="rag",
            rag_query="退款",
            sql_query="退款原因",
            keywords=[],
            time_range=None,
            entities=as_mod.Entities(order_no="1902125673135767127"),
        )
        out, notes = as_mod.normalize_structured_rewrite(q, rw, as_mod.Intent.SQL)
        assert isinstance(out, as_mod.StructuredRewrite)
        assert out.sql_query == q
        assert "sql_query_autofill:order_no_primary_force" in notes


class TestFlashRewriteRiskAudit:
    def test_order_no_missing(self):
        q = "查询订单号 1902125673135767127 的退款"
        rw = as_mod.parse_structured_rewrite(
            '{"intent_hint":"sql","rag_query":"","sql_query":"退款原因",'
            '"keywords":[],"time_range":null,'
            '"entities":{"order_no":"","sku":"","barcode":""}}',
            q,
        )
        notes = as_mod.audit_structured_rewrite_risks(q, rw)
        assert any(n.startswith("order_no_missing:") for n in notes)

    def test_rag_sql_identical(self):
        q = "4月销售额和退款"
        rw = as_mod.parse_structured_rewrite(
            '{"intent_hint":"mixed","rag_query":"同一句","sql_query":"同一句",'
            '"keywords":[],"time_range":null,'
            '"entities":{"order_no":"","sku":"","barcode":""}}',
            q,
        )
        notes = as_mod.audit_structured_rewrite_risks(q, rw)
        assert "rag_sql_query_identical" in notes

    def test_order_but_hint_rag(self):
        q = "订单号 1902125673135767127 退款原因"
        rw = as_mod.parse_structured_rewrite(
            '{"intent_hint":"rag","rag_query":"退款","sql_query":"",'
            '"keywords":[],"time_range":null,'
            '"entities":{"order_no":"1902125673135767127","sku":"","barcode":""}}',
            q,
        )
        notes = as_mod.audit_structured_rewrite_risks(q, rw)
        assert "mixed_risk:order_but_hint_rag" in notes
