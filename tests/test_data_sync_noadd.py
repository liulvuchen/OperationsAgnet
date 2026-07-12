# -*- coding: utf-8 -*-
"""data_sync NoAdd、manifest CrossCheck、freshness 单元测试"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
if str(DATA_DIR) not in sys.path:
    sys.path.insert(0, str(DATA_DIR))

from data_sync import (  # noqa: E402
    ChunkRegistry,
    OrderRowRegistry,
    check_freshness_warnings,
    compute_content_hash,
    compute_row_hash,
    crosscheck_manifest,
    filter_chunks_noadd,
    normalize_embed_text,
    register_chunks_after_persist,
)


@dataclass
class _FakeChunk:
    text: str
    heading_path: str | None = None
    chunk_id: str = "c1"
    source_file: str = "test.md"


class TestContentHash:
    def test_normalize_whitespace(self):
        assert normalize_embed_text("a  b\nc") == "a b c"

    def test_same_content_same_hash(self):
        h1 = compute_content_hash("销售额 100", "标题")
        h2 = compute_content_hash("销售额  100", "标题")
        assert h1 == h2

    def test_different_heading_different_hash(self):
        h1 = compute_content_hash("text", "A")
        h2 = compute_content_hash("text", "B")
        assert h1 != h2


class TestRowHash:
    def test_same_row_same_hash(self):
        h1 = compute_row_hash("order_product_item", ["o1", "sku1", "2026-06-01", "2", "10.0"])
        h2 = compute_row_hash("order_product_item", ["o1", "sku1", "2026-06-01", "2", "10.0"])
        assert h1 == h2

    def test_different_table_different_hash(self):
        vals = ["o1", "2026-06-01", "10.0", "1.0"]
        h1 = compute_row_hash("order_after_sales", vals)
        h2 = compute_row_hash("order_problem", vals)
        assert h1 != h2


class TestRagNoAdd:
    def test_filter_skips_registered_hash(self):
        registry = ChunkRegistry()
        chunk = _FakeChunk(text="重复内容", heading_path="h1", chunk_id="id1")
        content_hash = compute_content_hash(chunk.text, chunk.heading_path)
        registry.register(content_hash, "id0", "old.md")

        kept, skipped = filter_chunks_noadd([chunk], registry)
        assert len(kept) == 0
        assert skipped == 1

    def test_register_after_persist_only_new(self):
        registry = ChunkRegistry()
        c1 = _FakeChunk(text="新内容", chunk_id="id1")
        c2 = _FakeChunk(text="新内容", chunk_id="id2")
        added = register_chunks_after_persist([c1], registry)
        assert added == 1
        kept, skipped = filter_chunks_noadd([c2], registry)
        assert skipped == 1
        assert len(kept) == 0


class TestManifestCrossCheck:
    def test_crosscheck_empty_aligned_fails(self):
        manifest = {"freshness": {"aligned_months": []}, "coverage": {"rag": {}, "sql": {}}}
        errors = crosscheck_manifest(manifest)
        assert any("aligned_months" in e for e in errors)

    def test_crosscheck_chunk_regression(self):
        prev = {"coverage": {"rag": {"total_chunks": 100}, "sql": {"unique_row_hashes": 50}}}
        cur = {
            "freshness": {"aligned_months": ["202606"]},
            "coverage": {"rag": {"total_chunks": 90}, "sql": {"unique_row_hashes": 50}},
        }
        errors = crosscheck_manifest(cur, prev)
        assert any("RAG chunk" in e for e in errors)

    def test_crosscheck_pass(self):
        manifest = {
            "freshness": {"aligned_months": ["202606"]},
            "coverage": {"rag": {"total_chunks": 100}, "sql": {"unique_row_hashes": 50}},
        }
        assert crosscheck_manifest(manifest) == []


class TestFreshnessWarning:
    def test_rag_only_month_warning(self):
        manifest = {
            "freshness": {"aligned_months": ["202605"]},
            "coverage": {
                "rag": {"month_tokens": ["202606", "202605"]},
                "sql": {"month_tokens": ["202605"]},
            },
        }
        warnings = check_freshness_warnings("20260601", "20260630", manifest)
        assert any("报表已索引但订单未导入" in w for w in warnings)

    def test_aligned_month_no_warning(self):
        manifest = {
            "freshness": {"aligned_months": ["202606"]},
            "coverage": {
                "rag": {"month_tokens": ["202606"]},
                "sql": {"month_tokens": ["202606"]},
            },
        }
        warnings = check_freshness_warnings("20260601", "20260630", manifest)
        assert warnings == []


class TestOrderRowRegistry:
    def test_remove_by_source_file(self):
        reg = OrderRowRegistry()
        reg.register("h1", "order_product_item", "202606.csv")
        reg.register("h2", "order_product_item", "202607.csv")
        removed = reg.remove_by_source_file("202606.csv")
        assert removed == 1
        assert not reg.has("h1")
        assert reg.has("h2")
