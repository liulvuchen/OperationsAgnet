# -*- coding: utf-8 -*-
"""数据导入 TDD 统一验证：新月份导入成功 + 历史月份不退化（spec/data_cleaning.md §14）"""

from __future__ import annotations

from collections import Counter
from typing import Any

import faiss
import lancedb
import pytest

from data_import_tdd_registry import REGISTERED_MONTHS, MonthImportBundle
from rag_integration_helpers import (
    assert_no_duplicate_chunk_ids,
    assert_no_duplicate_text_in_files,
    assert_search_case,
    count_chunks_by_source_patterns,
    filter_metadata_by_token,
)

MONTH_IDS = [m.token for m in REGISTERED_MONTHS]


def _index_exists(rag_qa) -> bool:
    return rag_qa._faiss_paths()["index"].exists()


@pytest.fixture(scope="module")
def require_built_index(rag_qa):
    """模块级：索引未 build 则跳过 integration 用例"""
    if not _index_exists(rag_qa):
        pytest.skip("索引未构建，请先执行: python data/run_data_cleaning.py 或 rag_qa build --stages")
    rag_qa._persistence_cache = None
    return True


@pytest.fixture(scope="module")
def rag_metadata(rag_qa):
    """加载索引 metadata；无索引则 skip"""
    if not _index_exists(rag_qa):
        pytest.skip("索引未构建，请先执行: python data/run_data_cleaning.py 或 rag_qa build --stages")
    return rag_qa.load_persistence()["metadata"]


@pytest.fixture(scope="module")
def rag_persistence(rag_qa):
    """加载完整持久化结构；无索引则 skip"""
    if not _index_exists(rag_qa):
        pytest.skip("索引未构建，请先执行: python data/run_data_cleaning.py 或 rag_qa build --stages")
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


def test_rag_prior_month_no_text_duplicate(rag_metadata):
    """商品销售：同文件内无重复 text chunk（含增量后）"""
    assert_no_duplicate_text_in_files(rag_metadata, source_substr="商品销售")


# ---------------------------------------------------------------------------
# B. 新数据导入（RAG 快速层）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("month_bundle", REGISTERED_MONTHS, ids=MONTH_IDS)
def test_rag_month_source_files_exist(rag_metadata, month_bundle: MonthImportBundle):
    """新月份七类报表路径均应有 indexed 源文件"""
    counts = count_chunks_by_source_patterns(rag_metadata, month_bundle.rag_source_patterns)
    missing = []
    for patterns in month_bundle.rag_source_patterns:
        key = tuple(patterns)
        if counts.get(key, 0) <= 0:
            missing.append(patterns)
    assert not missing, f"[{month_bundle.token}] 以下路径模式未命中任何 chunk: {missing}"


@pytest.mark.parametrize("month_bundle", REGISTERED_MONTHS, ids=MONTH_IDS)
def test_rag_month_chunks_nonempty(rag_metadata, month_bundle: MonthImportBundle):
    """新月份源文件 chunk 数均大于 0"""
    month_records = filter_metadata_by_token(rag_metadata, month_bundle.file_token)
    assert month_records, f"[{month_bundle.token}] 索引中未找到相关 chunk"
    by_file: Counter[str] = Counter()
    for rec in month_records:
        by_file[rec.get("source_file", "")] += 1
    empty_files = [source_file for source_file, count in by_file.items() if count <= 0]
    assert not empty_files, f"[{month_bundle.token}] 存在空 chunk 源文件: {empty_files}"


# ---------------------------------------------------------------------------
# C. 老数据回归（RAG 快速层）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("month_bundle", REGISTERED_MONTHS, ids=MONTH_IDS)
def test_rag_prior_month_files_still_indexed(rag_metadata, month_bundle: MonthImportBundle):
    """历史月份源文件仍存在且 chunk 数大于 0"""
    for token in month_bundle.prior_month_tokens:
        records = filter_metadata_by_token(rag_metadata, token)
        files = {rec.get("source_file", "") for rec in records}
        assert files, f"[{month_bundle.token}] 索引中未找到历史月份 {token} 相关源文件"
        assert len(records) > 0, f"[{month_bundle.token}] 历史月份 {token} 相关 chunk 数为 0"


# ---------------------------------------------------------------------------
# D. MySQL 新数据导入（integration）
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize("month_bundle", REGISTERED_MONTHS, ids=MONTH_IDS)
def test_mysql_month_order_rows_exist(mysql_conn, month_bundle: MonthImportBundle):
    """order_product_item 中新月份订单行数大于 0"""
    with mysql_conn.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*) FROM order_product_item
            WHERE order_date BETWEEN %s AND %s
            """,
            (month_bundle.order_date_start, month_bundle.order_date_end),
        )
        count = cur.fetchone()[0]
    assert count > 0, f"[{month_bundle.token}] MySQL 中无对应月份订单商品行"


@pytest.mark.integration
@pytest.mark.parametrize("month_bundle", REGISTERED_MONTHS, ids=MONTH_IDS)
def test_mysql_month_import_log_success(mysql_conn, month_bundle: MonthImportBundle):
    """data_import_log 存在新月份 success 导入记录"""
    with mysql_conn.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*) FROM data_import_log
            WHERE status = 'success' AND file_name LIKE %s
            """,
            (f"%{month_bundle.file_token}%",),
        )
        count = cur.fetchone()[0]
    assert count > 0, f"[{month_bundle.token}] data_import_log 中无 success 记录"


@pytest.mark.integration
@pytest.mark.parametrize("month_bundle", REGISTERED_MONTHS, ids=MONTH_IDS)
def test_mysql_month_dates_in_range(mysql_conn, month_bundle: MonthImportBundle):
    """新月份导入文件的 order_date 不应越界到其它月份"""
    with mysql_conn.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*) FROM order_product_item
            WHERE source_file LIKE %s
              AND (
                order_date < %s OR order_date > %s
              )
            """,
            (
                f"%{month_bundle.file_token}%",
                month_bundle.order_date_start,
                month_bundle.order_date_end,
            ),
        )
        out_of_range = cur.fetchone()[0]
    assert out_of_range == 0, (
        f"[{month_bundle.token}] source_file 存在 {out_of_range} 条 order_date 超出预期范围"
    )


# ---------------------------------------------------------------------------
# E. MySQL 老数据回归（integration）
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize("month_bundle", REGISTERED_MONTHS, ids=MONTH_IDS)
def test_mysql_prior_months_still_have_rows(mysql_conn, month_bundle: MonthImportBundle):
    """历史月份 order_date 行数均大于 0"""
    for token, (start, end) in month_bundle.prior_mysql_date_ranges.items():
        with mysql_conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) FROM order_product_item
                WHERE order_date BETWEEN %s AND %s
                """,
                (start, end),
            )
            count = cur.fetchone()[0]
        assert count > 0, f"[{month_bundle.token}] MySQL 中历史月份 {token} 订单行数为 0"


@pytest.mark.integration
@pytest.mark.parametrize("month_bundle", REGISTERED_MONTHS, ids=MONTH_IDS)
def test_mysql_prior_month_source_files_intact(mysql_conn, month_bundle: MonthImportBundle):
    """历史月份 source_file 记录仍存在，未被新导入覆盖"""
    for token in month_bundle.prior_month_tokens:
        with mysql_conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) FROM order_product_item
                WHERE source_file LIKE %s
                """,
                (f"%{token}%",),
            )
            count = cur.fetchone()[0]
        assert count > 0, f"[{month_bundle.token}] MySQL 中 source_file 含 {token} 的记录数为 0"


# ---------------------------------------------------------------------------
# F. RAG 检索回归（integration）
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize("month_bundle", REGISTERED_MONTHS, ids=MONTH_IDS)
def test_month_search_cases(rag_qa, require_built_index, month_bundle: MonthImportBundle):
    """新月份全链路 search 召回"""
    for case in month_bundle.search_cases:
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
@pytest.mark.parametrize("month_bundle", REGISTERED_MONTHS, ids=MONTH_IDS)
def test_prior_seed_still_works(rag_qa, require_built_index, month_bundle: MonthImportBundle):
    """历史种子问题仍能命中旧源文件（新月份增量未破坏历史检索）"""
    case = month_bundle.prior_seed_regression_case
    results, _ = rag_qa.search(
        case["question"],
        top_k=5,
        return_trace=True,
    )
    assert_search_case(results, case)
