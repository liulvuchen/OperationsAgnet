# -*- coding: utf-8 -*-
"""Harness Verify：sql_vanna C1～C6"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from harness.verify.sql_vanna import (
    assert_readonly_sql,
    is_readonly_sql,
    validate_sql_tables,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SQL_VANNA_PATH = PROJECT_ROOT / "data" / "sql" / "sql_vanna.py"


def _load_sql_vanna():
    spec = importlib.util.spec_from_file_location("sql_vanna_harness", SQL_VANNA_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["sql_vanna_harness"] = mod
    spec.loader.exec_module(mod)
    return mod


class TestSqlVanna_C1_TableWhitelist:
    def test_business_tables_count(self):
        sql_vanna = _load_sql_vanna()
        tables = sql_vanna.get_business_tables()
        assert len(tables) == 4

    def test_unknown_table_rejected(self):
        sql_vanna = _load_sql_vanna()
        tables = sql_vanna.get_business_tables()
        errors = validate_sql_tables(
            "SELECT * FROM evil_table JOIN order_product_item ON 1=1",
            tables,
        )
        assert any("sql_vanna.C1" in e and "evil_table" in e for e in errors)


class TestSqlVanna_C2_Readonly:
    def test_select_allowed(self):
        assert is_readonly_sql("SELECT * FROM order_product_item LIMIT 10")

    def test_with_cte_allowed(self):
        assert is_readonly_sql("WITH t AS (SELECT 1) SELECT * FROM t")

    def test_insert_rejected(self):
        with pytest.raises(ValueError, match="sql_vanna.C2"):
            assert_readonly_sql("INSERT INTO order_product_item VALUES (1)")

    def test_update_rejected(self):
        with pytest.raises(ValueError, match="sql_vanna.C2"):
            assert_readonly_sql("UPDATE order_product_item SET id=1")

    def test_delete_rejected(self):
        with pytest.raises(ValueError, match="sql_vanna.C2"):
            assert_readonly_sql("DELETE FROM order_product_item")


class TestSqlVanna_C3_OrderJoin:
    def test_prompt_mentions_order_no(self):
        sql_vanna = _load_sql_vanna()
        prompt = sql_vanna.build_sql_system_prompt()
        assert "order_no" in prompt.lower() or "订单" in prompt


class TestSqlVanna_C4_CompactPrompt:
    def test_no_langchain_agent_in_source(self):
        text = SQL_VANNA_PATH.read_text(encoding="utf-8").lower()
        assert "sqlagent" not in text.replace("_", "")


class TestSqlVanna_C5_Credentials:
    def test_require_agicto_exists(self):
        sql_vanna = _load_sql_vanna()
        assert hasattr(sql_vanna, "require_agicto_credentials")


class TestSqlVanna_C6_AllowLlmSeeData:
    def test_default_false(self):
        sql_vanna = _load_sql_vanna()
        val = sql_vanna.get_allow_llm_to_see_data()
        assert val is False
