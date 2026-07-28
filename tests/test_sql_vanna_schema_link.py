# -*- coding: utf-8 -*-
"""Schema Linking（方案 A）+ few-shot 选择（方案 B）纯函数单测"""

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

    def test_prunes_side_tables_without_join_signal(self):
        got = sv.apply_schema_join_completion(
            ["order_product_item", "order_after_sales", "order_problem"],
            "4月文具办公一级类目销售汇总",
        )
        assert got == ["order_product_item"]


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

    def test_category_query_drops_side_tables(self):
        ranked = [
            ({"table_name": "order_after_sales", "text": "售后"}, 0.95),
            ({"table_name": "order_problem", "text": "问题"}, 0.9),
            ({"table_name": "order_product_item", "text": "商品"}, 0.5),
        ]
        tables = sv.aggregate_top_tables(
            ranked, top_n=2, question="4月文具办公一级类目的销售订单"
        )
        assert "order_product_item" in tables
        assert "order_after_sales" not in tables
        assert "order_problem" not in tables


class TestFormatLinkedSchema:
    def test_allowlist_constraint_and_compact_columns(self):
        text = sv.format_linked_schema_prompt(
            ["order_product_item"],
            allowlist={
                "order_product_item": [
                    "order_date",
                    "product_actual_sales",
                    "product_category",
                    "product_qty",
                ]
            },
            highlighted=[
                ("order_product_item", "product_category"),
                ("order_product_item", "order_date"),
            ],
        )
        assert "允许列强约束" in text or "必须属于本清单" in text
        assert "允许列:" in text
        assert "product_category" in text
        assert "product_actual_sales" in text
        assert "示例值" not in text
        assert "product_*" not in text
        assert "表关联" in text
        # 详述为短行，非离线长卡
        assert "列 order_product_item.product_category：类型" not in text

    def test_highlighted_uses_business_meaning(self):
        text = sv.format_linked_schema_prompt(
            ["order_product_item"],
            allowlist={"order_product_item": ["product_category"]},
            highlighted=[("order_product_item", "product_category")],
        )
        assert "LIKE" in text or "类目" in text


class TestSelectTopColumnHits:
    def test_picks_column_docs_and_essentials(self):
        ranked = [
            (
                {
                    "doc_type": "column",
                    "table_name": "order_product_item",
                    "column_name": "product_category",
                },
                0.9,
            ),
            (
                {
                    "doc_type": "table",
                    "table_name": "order_product_item",
                    "column_name": "",
                },
                0.8,
            ),
        ]
        got = sv.select_top_column_hits(
            ranked, top_m=1, tables=["order_product_item"]
        )
        assert ("order_product_item", "product_category") in got
        assert ("order_product_item", "order_date") in got


class TestSelectSqlFewShot:
    def test_pins_exact_question_and_limits(self):
        candidates = [
            {
                "question": "查询有退款的订单号与退款原因",
                "sql": "SELECT 1",
                "intent": "refund",
                "_distance": 0.01,
            },
            {
                "question": "4月文具办公一级类目的销售订单与实付销售额",
                "sql": "SELECT 2",
                "intent": "daily_orders",
                "_distance": 0.5,
            },
            {
                "question": "其他问句",
                "sql": "SELECT 3",
                "intent": "order_join",
                "_distance": 0.02,
            },
        ]
        out = sv.select_sql_few_shot(
            "4月文具办公一级类目的销售订单与实付销售额",
            candidates,
            max_few=2,
        )
        assert len(out) == 2
        assert out[0]["question"].startswith("4月文具办公")

    def test_intent_dedupe_prefers_diverse(self):
        candidates = [
            {
                "question": "a1",
                "sql": "SELECT 1",
                "intent": "refund",
                "_distance": 0.01,
            },
            {
                "question": "a2",
                "sql": "SELECT 2",
                "intent": "refund",
                "_distance": 0.02,
            },
            {
                "question": "b1",
                "sql": "SELECT 3",
                "intent": "daily_orders",
                "_distance": 0.03,
            },
        ]
        out = sv.select_sql_few_shot("随便", candidates, max_few=2)
        intents = [x.get("intent") for x in out]
        assert len(out) == 2
        assert "refund" in intents
        assert "daily_orders" in intents


class TestSafeIdent:
    def test_rejects_injection(self):
        with pytest.raises(ValueError):
            sv._safe_sql_ident("order_no; drop table")


class TestFewShotConfigDefaults:
    def test_config_few_shot_is_two(self):
        assert sv.get_n_results_sql() == 2
        assert sv.get_max_sql_few_shot() == 2
        assert sv.get_schema_prompt_top_columns() >= 1
