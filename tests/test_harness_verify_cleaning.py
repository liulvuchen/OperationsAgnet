# -*- coding: utf-8 -*-
"""Harness Verify：data_cleaning + 数据.md C1～C6 / C1～C5"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from harness.verify.data_cleaning import (
    read_module_source,
    validate_atomic_write_in_save_csv,
    validate_category_sales_deletes_csv,
    validate_detect_encoding_present,
    validate_run_data_cleaning_has_tdd,
)
from harness.verify.rag_qa import path_is_order_data_excluded

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class TestDataCleaning_C1_Encoding:
    def test_detect_encoding_in_read_common(self):
        src = read_module_source("data/read_common.py")
        assert validate_detect_encoding_present(src) == []


class TestDataCleaning_C2_AtomicWrite:
    def test_save_csv_atomic(self):
        src = read_module_source("data/read_common.py")
        assert validate_atomic_write_in_save_csv(src) == []


class TestDataCleaning_C3_Idempotent:
    def test_needs_save_pattern(self):
        src = read_module_source("data/read_common.py")
        assert "needs_save" in src or "save_csv" in src


class TestDataCleaning_C4_CategoryCsvToMd:
    def test_category_sales_deletes_csv(self):
        src = read_module_source("data/read_category_sales.py")
        assert validate_category_sales_deletes_csv(src) == []


class TestDataCleaning_C5_OrderIsolation:
    def test_order_path_excluded(self):
        assert path_is_order_data_excluded("美团/订单数据/foo.csv")


class TestDataCleaning_C6_TddGate:
    def test_run_data_cleaning_has_tdd(self):
        src = read_module_source("data/run_data_cleaning.py")
        assert validate_run_data_cleaning_has_tdd(src) == []

    def test_tdd_registry_exists(self):
        path = PROJECT_ROOT / "tests" / "data_import_tdd_registry.py"
        assert path.is_file()


class TestDataModel_C1_TableWhitelist:
    def test_config_has_business_tables(self):
        import tomllib

        with (PROJECT_ROOT / "config" / "config.toml").open("rb") as f:
            cfg = tomllib.load(f)
        tables = cfg.get("business_tables", [])
        assert len(tables) == 4


class TestDataModel_C2_OrderJoin:
    def test_join_in_prompt(self):
        text = (PROJECT_ROOT / "config" / "prompt.yaml").read_text(encoding="utf-8")
        assert "order_no" in text.lower() or "订单号" in text


class TestDataModel_C3_RagSqlSplit:
    def test_tools_has_rag_and_sql(self):
        path = PROJECT_ROOT / "agent" / "tools.py"
        text = path.read_text(encoding="utf-8")
        assert "agentic_search" in text
        assert "query_operations_db" in text


class TestDataModel_C4_ImportIdempotent:
    def test_import_log_in_script(self):
        path = PROJECT_ROOT / "data" / "import_order_data_to_mysql.py"
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            assert "data_import_log" in text or "import_log" in text


class TestDataModel_C5_OrderNotInRag:
    def test_rag_scan_exclude_config(self):
        path = PROJECT_ROOT / "data" / "rag" / "rag_qa.py"
        text = path.read_text(encoding="utf-8")
        assert "订单数据" in text
