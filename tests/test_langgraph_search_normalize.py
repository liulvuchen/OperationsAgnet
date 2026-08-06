# -*- coding: utf-8 -*-
"""normalize_structured_rewrite 单元测试"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = PROJECT_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

import agentic_search as as_mod  # noqa: E402


class TestNormalizeStructuredRewrite:
    def test_autofill_sku_from_entities(self):
        rw = as_mod.StructuredRewrite(
            intent_hint="rag",
            rag_query="",
            entities=as_mod.Entities(sku="TJ13204"),
        )
        out, notes = as_mod.normalize_structured_rewrite(
            "SKU TJ13204 的销量", rw, as_mod.Intent.RAG
        )
        assert isinstance(out, as_mod.StructuredRewrite)
        assert "TJ13204" in out.rag_query
        assert "rag_query_autofill:from_entities_sku" in notes

    def test_autofill_from_keywords(self):
        rw = as_mod.StructuredRewrite(
            intent_hint="rag",
            rag_query="",
            keywords=["文具办公", "销售汇总"],
        )
        out, notes = as_mod.normalize_structured_rewrite(
            "4月文具办公一级类目", rw, as_mod.Intent.RAG
        )
        assert "文具办公" in out.rag_query
        assert "rag_query_autofill:from_keywords" in notes

    def test_colloquial_mixed_split(self):
        q = "胶带胶水卖了多少，退款多不多"
        rw = as_mod.StructuredRewrite(intent_hint="mixed", rag_query="", sql_query="")
        out, notes = as_mod.normalize_structured_rewrite(q, rw, as_mod.Intent.MIXED)
        assert out.rag_query
        assert out.sql_query
        assert out.rag_query != out.sql_query
        assert any("colloquial" in n for n in notes)

    def test_extract_sku_from_question_when_entities_empty(self):
        rw = as_mod.StructuredRewrite(intent_hint="rag", rag_query="")
        out, notes = as_mod.normalize_structured_rewrite(
            "SKU TJ13204 的销量", rw, as_mod.Intent.RAG
        )
        assert "TJ13204" in out.rag_query
        assert out.entities is not None
        assert out.entities.sku == "TJ13204"

    def test_sql_order_no_context(self):
        q = "查询订单号 1902125673135767127 的商品名称、实付销售额、退款原因和问题描述"
        rw = as_mod.StructuredRewrite(intent_hint="sql", rag_query="", sql_query="")
        out, notes = as_mod.normalize_structured_rewrite(q, rw, as_mod.Intent.SQL)
        assert "1902125673135767127" in out.sql_query
        assert out.rag_query == ""

    def test_fallback_rewrite_unchanged(self):
        fb = as_mod.FallbackRewrite(rewritten_query="原问题")
        out, notes = as_mod.normalize_structured_rewrite(
            "原问题", fb, as_mod.Intent.RAG
        )
        assert isinstance(out, as_mod.FallbackRewrite)
        assert notes == []

    def test_time_range_autofill_skips_rag_query_inject(self):
        # 仅月：补全 time_range；时间不再注入 rag_query
        q = "5月流量数据中门店曝光量变化趋势？"
        rw = as_mod.StructuredRewrite(
            intent_hint="mixed",
            rag_query="5月流量 门店流量明细",
            sql_query="订单量统计",
            time_range=None,
        )
        out, notes = as_mod.normalize_structured_rewrite(q, rw, as_mod.Intent.MIXED)
        assert isinstance(out, as_mod.StructuredRewrite)
        assert out.time_range is not None
        assert out.time_range.start.endswith("-05-01")
        # 时间进 time_range 元数据，不再注入 rag_query
        assert "202605" not in (out.rag_query or "")
        assert any("rag_query_skip_time_inject" in n for n in notes)

    def test_full_ymd_skips_time_query_rewrite(self):
        # 已有具体年月日：只填 time_range，不做时间改写注入
        q = "2026年5月1日-30日流量数据中门店曝光量变化趋势？"
        rw = as_mod.StructuredRewrite(
            intent_hint="mixed",
            rag_query="5月流量 门店流量明细",
            sql_query="订单量统计",
            time_range=None,
        )
        out, notes = as_mod.normalize_structured_rewrite(q, rw, as_mod.Intent.MIXED)
        assert isinstance(out, as_mod.StructuredRewrite)
        assert out.time_range is not None
        assert out.time_range.start == "2026-05-01"
        assert out.time_range.end == "2026-05-30"
        assert "20260501-20260530" not in (out.rag_query or "")
        assert "rag_query_augment:time_range" not in notes
        assert any("rag_query_skip_time_inject" in n for n in notes)
