# -*- coding: utf-8 -*-
"""Schema Linking（方案 A）纯函数单测"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "data" / "sql"))

import sql_vanna as sv  # noqa: E402


class TestSchemaJoinCompletion:
    def test_adds_fact_table_when_after_sales_selected(self):
        got = sv.apply_schema_join_completion(
            ["order_after_sales"], "4月退款原因统计"
        )
        assert got[0] == "order_product_item"
        assert "order_after_sales" in got

    def test_adds_after_sales_by_keyword(self):
        got = sv.apply_schema_join_completion(
            ["order_product_item"], "统计退款成功金额"
        )
        assert "order_after_sales" in got


class TestAggregateTopTables:
    def test_top_n_then_join_completion(self):
        ranked = [
            ({"table_name": "order_after_sales", "text": "售后"}, 0.9),
            ({"table_name": "data_import_log", "text": "导入"}, 0.8),
            ({"table_name": "order_product_item", "text": "商品"}, 0.7),
        ]
        tables = sv.aggregate_top_tables(
            ranked, top_n=2, question="退款金额合计"
        )
        assert "order_after_sales" in tables
        assert "order_product_item" in tables


class TestFormatLinkedSchema:
    def test_includes_real_column_names_not_wildcard(self):
        docs = [
            {
                "doc_type": "column",
                "table_name": "order_product_item",
                "column_name": "product_category",
                "text": "列 order_product_item.product_category：类型 varchar。",
            },
            {
                "doc_type": "column",
                "table_name": "order_product_item",
                "column_name": "product_actual_sales",
                "text": "列 order_product_item.product_actual_sales：类型 decimal。",
            },
        ]
        text = sv.format_linked_schema_prompt(["order_product_item"], docs)
        assert "product_category" in text
        assert "product_actual_sales" in text
        assert "product_*" not in text
        assert "product_category_level1" in text  # 反幻觉提示中出现禁止项
        assert "表关联" in text


class TestSafeIdent:
    def test_rejects_injection(self):
        with pytest.raises(ValueError):
            sv._safe_sql_ident("order_no; drop table")
