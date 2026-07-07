# -*- coding: utf-8 -*-
"""6 月 MySQL 订单库与 RAG 向量库导入/回归 TDD 测试

统一 TDD 入口已合并至 test_data_import_tdd.py；本文件保留向后兼容。
"""

from __future__ import annotations

from collections import Counter
from typing import Any

import faiss
import lancedb
import pytest

from june_data_cases import (
    APRIL_SEED_REGRESSION_CASE,
    JUNE_FILE_TOKEN,
    JUNE_ORDER_DATE_END,
    JUNE_ORDER_DATE_START,
    JUNE_RAG_SOURCE_PATTERNS,
    JUNE_SEARCH_CASES,
    PRIOR_MONTH_TOKENS,
    PRIOR_MYSQL_DATE_RANGES,
)
from rag_integration_helpers import (
    assert_no_duplicate_chunk_ids,
    assert_no_duplicate_text_in_files,
    assert_search_case,
    count_chunks_by_source_patterns,
    filter_metadata_by_token,
)


def _index_exists(rag_qa) -> bool:
    return rag_qa._faiss_paths()["index"].exists()


@pytest.fixture(scope="module")
def require_built_index(rag_qa):
    """模块级：索引未 build 则跳过 integration 用例"""
    if not _index_exists(rag_qa):
        pytest.skip("索引未构建，请先执行: python data/rag/rag_qa.py build --stages")
    rag_qa._persistence_cache = None
    return True


@pytest.fixture(scope="module")
def rag_metadata(rag_qa):
    """加载索引 metadata；无索引则 skip"""
    if not _index_exists(rag_qa):
        pytest.skip("索引未构建，请先执行: python data/rag/rag_qa.py build")
    return rag_qa.load_persistence()["metadata"]


@pytest.fixture(scope="module")
def rag_persistence(rag_qa):
    """加载完整持久化结构；无索引则 skip"""
    if not _index_exists(rag_qa):
        pytest.skip("索引未构建，请先执行: python data/rag/rag_qa.py build")
    rag_qa._persistence_cache = None
    return rag_qa.load_persistence()


# ---------------------------------------------------------------------------
# A. 索引完整性（快速，非 integration）
# ---------------------------------------------------------------------------


def test_rag_storage_counts_consistent(rag_qa, rag_persistence):
    """Faiss / metadata / page_info / BM25 / LanceDB 计数一致"""
    persistence = rag_persistence
    paths = rag_qa._faiss_paths()
    index = faiss.read_index(str(paths["index"]))
    meta_count = len(persistence["metadata"])
    page_count = len(persistence["page_info"])
    bm25_count = len(persistence["bm25_data"]["chunk_ids"])

    db = lancedb.connect(str(rag_qa._lancedb_path()))
    lance_count = db.open_table("knowledge").count_rows()

    assert index.ntotal == meta_count
    assert index.ntotal == page_count
    assert index.ntotal == bm25_count
    assert index.ntotal == lance_count


def test_rag_no_duplicate_chunk_ids(rag_persistence):
    """全局 chunk_id 无重复"""
    assert_no_duplicate_chunk_ids(rag_persistence["page_info"])


def test_rag_june_source_files_exist(rag_metadata):
    """6 月七类报表路径均应有 indexed 源文件"""
    counts = count_chunks_by_source_patterns(rag_metadata, JUNE_RAG_SOURCE_PATTERNS)
    missing = []
    for patterns in JUNE_RAG_SOURCE_PATTERNS:
        key = tuple(patterns)
        if counts.get(key, 0) <= 0:
            missing.append(patterns)
    assert not missing, f"以下 6 月路径模式未命中任何 chunk: {missing}"


def test_rag_june_chunks_nonempty(rag_metadata):
    """6 月源文件 chunk 数均大于 0"""
    june_records = filter_metadata_by_token(rag_metadata, JUNE_FILE_TOKEN)
    assert june_records, "索引中未找到任何 202606 相关 chunk"
    by_file: Counter[str] = Counter()
    for rec in june_records:
        by_file[rec.get("source_file", "")] += 1
    empty_files = [sf for sf, cnt in by_file.items() if cnt <= 0]
    assert not empty_files, f"存在空 chunk 源文件: {empty_files}"


def test_rag_prior_month_files_still_indexed(rag_metadata):
    """4–5 月源文件仍存在且 chunk 数大于 0"""
    for token in PRIOR_MONTH_TOKENS:
        records = filter_metadata_by_token(rag_metadata, token)
        files = {rec.get("source_file", "") for rec in records}
        assert files, f"索引中未找到 {token} 相关源文件"
        assert len(records) > 0, f"{token} 相关 chunk 数为 0"


def test_rag_prior_month_no_text_duplicate(rag_metadata):
    """商品销售：同文件内无重复 text chunk（含 6 月增量后）"""
    assert_no_duplicate_text_in_files(rag_metadata, source_substr="商品销售")


# ---------------------------------------------------------------------------
# B. MySQL 订单库（integration）
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_mysql_june_order_rows_exist(mysql_conn):
    """order_product_item 中 2026-06 订单行数大于 0"""
    with mysql_conn.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*) FROM order_product_item
            WHERE order_date BETWEEN %s AND %s
            """,
            (JUNE_ORDER_DATE_START, JUNE_ORDER_DATE_END),
        )
        count = cur.fetchone()[0]
    assert count > 0, "MySQL 中无 2026-06 订单商品行"


@pytest.mark.integration
def test_mysql_june_import_log_success(mysql_conn):
    """data_import_log 存在 6 月 success 导入记录"""
    with mysql_conn.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*) FROM data_import_log
            WHERE status = 'success' AND file_name LIKE %s
            """,
            (f"%{JUNE_FILE_TOKEN}%",),
        )
        count = cur.fetchone()[0]
    assert count > 0, "data_import_log 中无 6 月 success 记录"


@pytest.mark.integration
def test_mysql_june_dates_in_range(mysql_conn):
    """6 月导入文件的 order_date 不应落在 4–5 月"""
    with mysql_conn.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*) FROM order_product_item
            WHERE source_file LIKE %s
              AND (
                order_date < %s OR order_date > %s
              )
            """,
            (f"%{JUNE_FILE_TOKEN}%", JUNE_ORDER_DATE_START, JUNE_ORDER_DATE_END),
        )
        out_of_range = cur.fetchone()[0]
    assert out_of_range == 0, f"6 月 source_file 存在 {out_of_range} 条 order_date 超出 2026-06"


@pytest.mark.integration
def test_mysql_prior_months_still_have_rows(mysql_conn):
    """4–5 月 order_date 行数均大于 0"""
    for token, (start, end) in PRIOR_MYSQL_DATE_RANGES.items():
        with mysql_conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) FROM order_product_item
                WHERE order_date BETWEEN %s AND %s
                """,
                (start, end),
            )
            count = cur.fetchone()[0]
        assert count > 0, f"MySQL 中 {token} 订单行数为 0"


@pytest.mark.integration
def test_mysql_prior_month_source_files_intact(mysql_conn):
    """4–5 月 source_file 记录仍存在，未被 6 月导入覆盖"""
    for token in PRIOR_MONTH_TOKENS:
        with mysql_conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) FROM order_product_item
                WHERE source_file LIKE %s
                """,
                (f"%{token}%",),
            )
            count = cur.fetchone()[0]
        assert count > 0, f"MySQL 中 source_file 含 {token} 的记录数为 0"


# ---------------------------------------------------------------------------
# C. RAG 检索回归（integration）
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize(
    "case",
    JUNE_SEARCH_CASES,
    ids=[c["id"] for c in JUNE_SEARCH_CASES],
)
def test_june_search_cases(rag_qa, require_built_index, case: dict[str, Any]):
    """6 月全链路 search 召回"""
    top_k = case.get("top_k", 5)
    retrieve_k = case.get("retrieve_k", 20)
    results, trace = rag_qa.search(
        case["question"],
        top_k=top_k,
        retrieve_k=retrieve_k,
        return_trace=True,
    )
    assert trace.query == case["question"]
    assert_search_case(results, case)


@pytest.mark.integration
def test_april_seed_still_works(rag_qa, require_built_index):
    """4 月种子问题仍能命中 202604 源文件（6 月增量未破坏历史检索）"""
    case = APRIL_SEED_REGRESSION_CASE
    results, _ = rag_qa.search(
        case["question"],
        top_k=5,
        return_trace=True,
    )
    assert_search_case(results, case)
