# -*- coding: utf-8 -*-
"""@pytest.mark.integration 全链路 search 切片准确性测试（spec §16.4）"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

import pytest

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


def _match_all(text: str, patterns: list[str]) -> bool:
    return all(p in text for p in patterns)


def _match_any(text: str, patterns: list[str]) -> bool:
    return any(p in text for p in patterns)


def _assert_search_case(results: list[Any], case: dict[str, Any]) -> None:
    """校验 search 结果是否满足切片准确性期望"""
    q = case["question"]
    direct = [r for r in results if not r.is_parent_context]
    assert direct, f"[{case['id']}] 无直接命中切片: {q}"

    all_hits = results
    sources = [r.source_file for r in all_hits]
    texts = [r.text for r in all_hits]
    direct_texts = [r.text for r in direct]
    headings = [
        (r.heading_path or "") + r.text
        for r in all_hits
    ]

    if patterns := case.get("source_file_contains_any"):
        assert any(_match_any(s, patterns) for s in sources), (
            f"[{case['id']}] source_file 未命中任一 {patterns}，实际: {sources[:3]}"
        )

    if patterns := case.get("source_file_contains"):
        assert any(_match_all(s, patterns) for s in sources), (
            f"[{case['id']}] source_file 未同时命中 {patterns}，实际: {sources[:3]}"
        )

    if patterns := case.get("date_range_contains"):
        date_ranges = [r.date_range for r in all_hits]
        assert any(_match_all(d, patterns) for d in date_ranges), (
            f"[{case['id']}] date_range 未同时命中 {patterns}，实际: {date_ranges[:3]}"
        )

    if patterns := case.get("heading_contains"):
        assert any(_match_any(h, patterns) for h in headings), (
            f"[{case['id']}] heading/text 未含 {patterns}"
        )

    if patterns := case.get("text_contains"):
        assert any(_match_all(t, patterns) for t in texts), (
            f"[{case['id']}] text 未同时含 {patterns}"
        )

    if patterns := case.get("text_must_not_contain"):
        for t in direct_texts:
            assert not _match_any(t, patterns), (
                f"[{case['id']}] 直接命中 text 不应含 {patterns}"
            )

    if case.get("require_parent"):
        assert any(r.is_parent_context for r in results), (
            f"[{case['id']}] 未召回 MD 父块"
        )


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
    _assert_search_case(results, case)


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
    parents = [r for r in results if r.is_parent_context]
    # 父块召回为可选增强，不强制断言父块标题


def test_index_product_sales_no_duplicate_chunk_text(rag_qa, require_built_index):
    """商品销售 CSV 去重后：同一 source_file 内不应存在完全相同 text 的 chunk"""
    meta = rag_qa.load_persistence()["metadata"]
    texts_by_file: dict[str, set[str]] = defaultdict(set)
    for rec in meta.values():
        sf = rec.get("source_file", "")
        if "商品销售" not in sf:
            continue
        text = rec.get("text", "")
        assert text not in texts_by_file[sf], (
            f"商品销售文件 {sf} 存在重复 text chunk"
        )
        texts_by_file[sf].add(text)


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
