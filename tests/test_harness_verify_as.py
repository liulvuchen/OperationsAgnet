# -*- coding: utf-8 -*-
"""Harness Verify：agentic_search C1～C6"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from harness.verify.agentic_search import (
    validate_dual_track,
    validate_entity_preserved,
    validate_intent_queries,
    validate_trace_has_cot_fields,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AS_PATH = PROJECT_ROOT / "agent" / "agentic_search.py"
AGENT_DIR = PROJECT_ROOT / "agent"


def _load_as():
    agent_dir = str(AGENT_DIR)
    if agent_dir not in sys.path:
        sys.path.insert(0, agent_dir)
    spec = importlib.util.spec_from_file_location("agentic_search_harness", AS_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["agentic_search_harness"] = mod
    spec.loader.exec_module(mod)
    return mod


class TestAgenticSearch_C1_DualTrack:
    def test_mixed_same_query_fails(self):
        errors = validate_dual_track("mixed", "4月销售", "4月销售")
        assert any("agentic_search.C1" in e for e in errors)

    def test_mixed_separate_passes(self):
        errors = validate_dual_track("mixed", "4月文具办公销售额", "4月退款订单数")
        assert errors == []


class TestAgenticSearch_C2_IntentNonEmpty:
    def test_rag_empty_fails(self):
        errors = validate_intent_queries("rag", "", "x")
        assert any("agentic_search.C2" in e for e in errors)

    def test_sql_empty_fails(self):
        errors = validate_intent_queries("sql", "x", "")
        assert any("agentic_search.C2" in e for e in errors)


class TestAgenticSearch_C3_EntityPreserve:
    def test_order_no_preserved(self):
        q = "查询订单号 1902125673135767127 的商品"
        rw = "订单 1902125673135767127 商品明细"
        assert validate_entity_preserved(q, rw) == []

    def test_order_no_missing_fails(self):
        q = "查询订单号 1902125673135767127 的商品"
        errors = validate_entity_preserved(q, "查询商品")
        assert any("agentic_search.C3" in e for e in errors)


class TestAgenticSearch_C4_ModuleBoundary:
    def test_no_faiss_import(self):
        text = AS_PATH.read_text(encoding="utf-8")
        assert "import faiss" not in text
        assert "import pymysql" not in text
        assert "import lancedb" not in text


class TestAgenticSearch_C5_SqsAntiFake:
    def test_quality_module_exists(self):
        path = PROJECT_ROOT / "tests" / "langgraph_search_quality.py"
        assert path.is_file()

    def test_antifake_test_exists(self):
        path = PROJECT_ROOT / "tests" / "test_langgraph_search_antifake.py"
        assert path.is_file()


class TestAgenticSearch_C6_Trace:
    def test_format_search_trace_exists(self):
        as_mod = _load_as()
        assert hasattr(as_mod, "format_search_trace")

    def test_trace_cot_summary_warning(self):
        as_mod = _load_as()

        class _Rw:
            cot_summary = ""

        class _Trace:
            structured_rewrite = _Rw()

        errors = validate_trace_has_cot_fields(_Trace())
        assert any("agentic_search.C6" in e for e in errors)
