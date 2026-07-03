# -*- coding: utf-8 -*-
"""方案二：结构化改写解析单元测试"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = PROJECT_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

import agentic_search as as_mod  # noqa: E402
from langgraph_search_fixtures import (  # noqa: E402
    STRUCTURED_BAD_JSON,
    STRUCTURED_FENCE,
    STRUCTURED_MIXED,
    STRUCTURED_RAG_ONLY,
    STRUCTURED_SKU,
    STRUCTURED_SQL_ONLY,
)


class TestParseStructuredRewrite:
    def test_parse_01_valid_full(self):
        rw = as_mod.parse_structured_rewrite(STRUCTURED_RAG_ONLY, "原问题")
        assert isinstance(rw, as_mod.StructuredRewrite)
        assert rw.intent_hint == "rag"
        assert "胶带胶水" in rw.rag_query
        assert rw.fallback is False
        assert rw.time_range is not None
        assert rw.time_range.start == "2026-04-01"

    def test_parse_02_missing_rag_query(self):
        text = STRUCTURED_RAG_ONLY.replace('"2026年4月 胶带胶水 类目 原价销售额"', '""')
        rw = as_mod.parse_structured_rewrite(text, "原问题")
        assert isinstance(rw, as_mod.StructuredRewrite)
        assert rw.partial is True

    def test_parse_04_json_fence(self):
        rw = as_mod.parse_structured_rewrite(STRUCTURED_FENCE, "曝光")
        assert isinstance(rw, as_mod.StructuredRewrite)
        assert "曝光" in rw.rag_query

    def test_parse_05_invalid_json(self):
        rw = as_mod.parse_structured_rewrite(STRUCTURED_BAD_JSON, "原问题")
        assert isinstance(rw, as_mod.FallbackRewrite)
        assert rw.rewritten_query == "原问题"

    def test_parse_06_empty_string(self):
        rw = as_mod.parse_structured_rewrite("", "fallback题")
        assert isinstance(rw, as_mod.FallbackRewrite)

    def test_parse_08_order_no_entity(self):
        rw = as_mod.parse_structured_rewrite(STRUCTURED_SQL_ONLY, "订单")
        assert rw.entities is not None
        assert rw.entities.order_no == "1902125673135767127"

    def test_parse_09_sku_keywords(self):
        rw = as_mod.parse_structured_rewrite(STRUCTURED_SKU, "SKU")
        assert "TJ13204" in rw.keywords
        assert as_mod._rewrite_needs_bm25(rw) is True

    def test_parse_mixed_dual_query(self):
        rw = as_mod.parse_structured_rewrite(STRUCTURED_MIXED, "混合")
        assert rw.rag_query != rw.sql_query
        assert rw.intent_hint == "mixed"

    def test_parse_cot_summary_and_answer_hints(self):
        text = (
            '{"intent_hint":"rag","rag_query":"动销率","sql_query":"",'
            '"keywords":["动销率"],"time_range":null,'
            '"entities":{"order_no":"","sku":"","barcode":""},'
            '"cot_summary":"动销率属报表指标","answer_hints":{'
            '"must_have_evidence":["动销率数值"],"risk_notes":["可能无直接字段"]}}'
        )
        rw = as_mod.parse_structured_rewrite(text, "动销率")
        assert rw.cot_summary == "动销率属报表指标"
        assert rw.answer_hints is not None
        assert rw.answer_hints.must_have_evidence == ["动销率数值"]
        assert rw.answer_hints.risk_notes == ["可能无直接字段"]
