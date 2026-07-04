# -*- coding: utf-8 -*-
"""@pytest.mark.integration 全链路 search 切片准确性测试（spec §16.4）"""

from __future__ import annotations

from typing import Any

import pytest

from rag_integration_helpers import assert_no_duplicate_text_in_files, assert_search_case
from rag_qa_integration_cases import INTEGRATION_SEARCH_CASES

pytestmark = pytest.mark.integration


def _index_exists(rag_qa) -> bool:
    return rag_qa._faiss_paths()["index"].exists()


@pytest.fixture(scope="module")
def require_built_index(rag_qa):
    """模块级：索引未 build 则跳过全部 integration 用例"""
    if not _index_exists(rag_qa):
        pytest.skip("索引未构建，请先执行: python data/rag/rag_qa.py build --stages")
    rag_qa._persistence_cache = None
    return True


@pytest.mark.parametrize(
    "case",
    INTEGRATION_SEARCH_CASES,
    ids=[c["id"] for c in INTEGRATION_SEARCH_CASES],
)
def test_search_slice_accuracy(rag_qa, require_built_index, case: dict[str, Any]):
    """全链路 search：Embedding + Faiss + BM25 + Rerank + 父块召回"""
    top_k = case.get("top_k", 5)
    retrieve_k = case.get("retrieve_k", 20)
    results, trace = rag_qa.search(
        case["question"],
        top_k=top_k,
        retrieve_k=retrieve_k,
        return_trace=True,
    )
    assert trace.query == case["question"]
    assert trace.step_ms.get("embedding", 0) >= 0
    assert_search_case(results, case)


def test_search_seed_tape_glue_may_recall_parent(rag_qa, require_built_index):
    """种子问题：胶带胶水类目应命中二级块，常见场景可带文具办公父块"""
    results, _ = rag_qa.search(
        "4月胶带胶水类目的销售额是多少？",
        top_k=5,
        return_trace=True,
    )
    direct = [r for r in results if not r.is_parent_context]
    assert any(
        "胶带胶水" in ((r.heading_path or "") + r.text)
        for r in direct
    )


def test_index_product_sales_no_duplicate_chunk_text(rag_qa, require_built_index):
    """商品销售 CSV 去重后：同一 source_file 内不应存在完全相同 text 的 chunk"""
    meta = rag_qa.load_persistence()["metadata"]
    assert_no_duplicate_text_in_files(meta, source_substr="商品销售")


def test_index_md_level1_block_excludes_child_metrics(rag_qa, require_built_index):
    """商品分类销售 MD：一级类目块（heading_path 无层级分隔）不应嵌入子块指标表"""
    meta = rag_qa.load_persistence()["metadata"]
    for rec in meta.values():
        sf = rec.get("source_file", "")
        if "商品分类销售" not in sf:
            continue
        heading_path = rec.get("heading_path") or ""
        if not heading_path or " > " in heading_path:
            continue
        text = rec.get("text", "")
        assert "原价销售额（元）" not in text, (
            f"一级类目块仍含子块指标表: {heading_path}"
        )


def test_search_level1_category_no_child_metrics_table(rag_qa, require_built_index):
    """集成检索：文具办公一级类目直接命中块不应含二级指标表字段"""
    results, _ = rag_qa.search(
        "4月文具办公一级类目的销售汇总情况",
        top_k=10,
        retrieve_k=30,
        return_trace=True,
    )
    direct = [r for r in results if not r.is_parent_context]
    level1_hits = [
        r for r in direct
        if "文具办公" in ((r.heading_path or "") + r.text)
        and "胶带胶水" not in ((r.heading_path or "") + r.text)
    ]
    if not level1_hits:
        pytest.skip("未召回到文具办公一级类目直接块，跳过指标表隔离断言")
    for r in level1_hits:
        path = r.heading_path or ""
        if path and " > " not in path:
            assert "原价销售额（元）" not in r.text
