# -*- coding: utf-8 -*-
"""Harness Verify：rag_qa C1～C6"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from harness.verify.rag_qa import (
    path_is_order_data_excluded,
    validate_chunk_store_metadata,
    validate_scan_files_no_order_data,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAG_QA_PATH = PROJECT_ROOT / "data" / "rag" / "rag_qa.py"


def _load_rag_qa():
    spec = importlib.util.spec_from_file_location("rag_qa_harness", RAG_QA_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["rag_qa_harness"] = mod
    spec.loader.exec_module(mod)
    return mod


class TestRagQa_C1_ScanExclude:
    def test_order_data_path_excluded(self):
        assert path_is_order_data_excluded("美团/订单数据/商品数据/foo.csv")

    def test_scan_files_no_order_data(self):
        rag = _load_rag_qa()
        files = rag.scan_files()
        errors = validate_scan_files_no_order_data(files)
        assert errors == [], errors

    def test_violation_detected(self):
        errors = validate_scan_files_no_order_data(["美团/订单数据/x.csv"])
        assert any("rag_qa.C1" in e for e in errors)


class TestRagQa_C2_LocalRetrieval:
    def test_anti_hallucination_in_prompt(self):
        rag = _load_rag_qa()
        prompt = rag.build_rag_system_prompt()
        assert "反幻觉" in prompt


class TestRagQa_C3_HybridSearch:
    def test_hybrid_merge_exists(self):
        rag = _load_rag_qa()
        assert hasattr(rag, "hybrid_merge")


class TestRagQa_C4_ParentRecall:
    def test_resolve_parent_chunks_exists(self):
        rag = _load_rag_qa()
        assert hasattr(rag, "resolve_parent_chunks")


class TestRagQa_C5_StoreMetadata:
    def test_store_config(self):
        rag = _load_rag_qa()
        cfg = rag.get_store_config()
        assert str(cfg.get("store_id")) == "29800447"

    def test_chunk_metadata_valid(self):
        chunk = {"store_id": "29800447", "store_name": "鲸条甄选超市（大居店）", "text": "x"}
        assert validate_chunk_store_metadata(chunk) == []

    def test_chunk_metadata_invalid(self):
        errors = validate_chunk_store_metadata({"store_id": "000", "text": "x"})
        assert any("rag_qa.C5" in e for e in errors)


class TestRagQa_C6_IntegrationGate:
    @pytest.mark.integration
    def test_integration_module_exists(self):
        path = PROJECT_ROOT / "tests" / "test_rag_qa_integration.py"
        assert path.is_file()

    def test_integration_cases_count(self):
        path = PROJECT_ROOT / "tests" / "rag_qa_integration_cases.py"
        text = path.read_text(encoding="utf-8")
        assert "seed_" in text and "ext_" in text
