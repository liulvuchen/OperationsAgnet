# -*- coding: utf-8 -*-
"""Harness Verify：sql_vanna C1～C9"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from harness.verify.sql_vanna import (
    REQUIRED_SQL_INTENT_FAMILIES,
    assert_readonly_sql,
    assert_sql_columns,
    is_readonly_sql,
    validate_few_shot_config,
    validate_sample_sql_coverage,
    validate_sql_columns,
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

    def test_generate_sql_skips_ddl_injection(self):
        """C4：generate_sql 组装 prompt 时 ddl_list/doc_list 必须为空列表字面量"""
        text = SQL_VANNA_PATH.read_text(encoding="utf-8")
        assert "ddl_list=[]" in text
        assert "doc_list=[]" in text or "doc_list=[]," in text


class TestSqlVanna_C5_Credentials:
    def test_require_agicto_exists(self):
        sql_vanna = _load_sql_vanna()
        assert hasattr(sql_vanna, "require_agicto_credentials")


class TestSqlVanna_C6_AllowLlmSeeData:
    def test_default_false(self):
        sql_vanna = _load_sql_vanna()
        val = sql_vanna.get_allow_llm_to_see_data()
        assert val is False


class TestSqlVanna_C7_ColumnWhitelist:
    def test_unknown_qualified_column_rejected(self):
        catalog = {
            "order_problem": {"order_no", "merchant_service_issue", "refund_amount"},
            "order_product_item": {"order_no", "product_name"},
        }
        sql = (
            "SELECT pr.merchant_serviceissue FROM order_problem pr "
            "WHERE pr.order_no = '1'"
        )
        errors = validate_sql_columns(sql, catalog)
        assert any("sql_vanna.C7" in e and "merchant_serviceissue" in e for e in errors)

    def test_valid_qualified_column_passes(self):
        catalog = {
            "order_problem": {"order_no", "merchant_service_issue"},
        }
        sql = (
            "SELECT pr.merchant_service_issue FROM order_problem pr "
            "WHERE pr.order_no = '1'"
        )
        assert validate_sql_columns(sql, catalog) == []
        assert_sql_columns(sql, catalog)


class TestSqlVanna_C8_SampleCoverage:
    def test_sample_pairs_meet_coverage(self):
        sql_vanna = _load_sql_vanna()
        records = sql_vanna.get_sample_sql_pair_records()
        errors = validate_sample_sql_coverage(records)
        assert errors == [], errors

    def test_required_intent_families_constant(self):
        assert "order_join" in REQUIRED_SQL_INTENT_FAMILIES
        assert len(REQUIRED_SQL_INTENT_FAMILIES) == 6


class TestSqlVanna_C9_FewShotConfig:
    def test_few_shot_config_from_vanna_sql(self):
        sql_vanna = _load_sql_vanna()
        n_results = sql_vanna.get_n_results_sql()
        max_few = sql_vanna.get_max_sql_few_shot()
        errors = validate_few_shot_config(n_results, max_few)
        assert errors == [], errors

    def test_embed_uses_normalized_question(self):
        """C9：add_question_sql 应以规范化问句生成向量，而非整段 JSON"""
        text = SQL_VANNA_PATH.read_text(encoding="utf-8")
        assert "normalize_sql_question" in text
        assert "generate_embedding(embed_text)" in text or (
            "generate_embedding(normalize_sql_question" in text
        )


class TestSqlVanna_SqlLatencyGuards:
    """A+B+C′：短输出约束、SQL max_tokens、单次 SQL 尝试"""

    def test_response_guidelines_forbid_long_reasoning(self):
        sql_vanna = _load_sql_vanna()
        guidelines = sql_vanna.get_sql_response_guidelines()
        assert "禁止" in guidelines
        assert "intermediate_sql" in guidelines
        compact = sql_vanna.build_sql_system_prompt(compact=True)
        assert "思考链" in compact or "输出约束" in compact

    def test_sql_max_tokens_from_config(self):
        sql_vanna = _load_sql_vanna()
        assert sql_vanna.get_sql_max_tokens() == 512

    def test_sql_llm_model_is_flash(self):
        sql_vanna = _load_sql_vanna()
        assert sql_vanna.get_sql_llm_model() == "qwen3.5-35b-a3b"

    def test_sql_enable_thinking_default_false(self):
        sql_vanna = _load_sql_vanna()
        assert sql_vanna.get_sql_enable_thinking() is False

    def test_sql_llm_create_kwargs_disable_thinking(self):
        sql_vanna = _load_sql_vanna()
        kwargs = sql_vanna.build_sql_llm_create_kwargs()
        assert kwargs["max_tokens"] == 512
        assert kwargs["extra_body"]["enable_thinking"] is False

    def test_max_sql_attempts_is_one(self):
        sql_vanna = _load_sql_vanna()
        cfg = sql_vanna.load_config().get("agentic_search", {})
        assert int(cfg.get("max_sql_attempts", 0)) == 1

    def test_sql_column_refine_attempts_from_config(self):
        sql_vanna = _load_sql_vanna()
        assert sql_vanna.get_sql_column_refine_attempts() == 1
