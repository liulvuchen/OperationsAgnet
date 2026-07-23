# -*- coding: utf-8 -*-
"""TDD：混合检索与索引（spec §5 / §7）"""

from __future__ import annotations

import pickle
from unittest.mock import patch

import numpy as np
import pytest


class TestHybridMerge:
    """§5.5 / §7.1 混合融合"""

    def test_union_dedup_and_alpha_weight(self, rag_qa):
        vec = [("a", 0.9), ("b", 0.5)]
        bm25 = [("b", 10.0), ("c", 5.0)]
        merged = rag_qa.hybrid_merge(vec, bm25, alpha=0.5)
        ids = [m[0] for m in merged]
        assert set(ids) == {"a", "b", "c"}
        assert merged[0][1] >= merged[-1][1]

    def test_empty_inputs(self, rag_qa):
        assert rag_qa.hybrid_merge([], [], 0.5) == []


class TestFilterByStoreId:
    """§2.7 / §7.1 门店过滤"""

    def test_filter_by_store(self, rag_qa):
        metadata = {
            "a": {"store_id": "29800447"},
            "b": {"store_id": "99999999"},
        }
        out = rag_qa.filter_by_store_id(["a", "b"], metadata, "29800447")
        assert out == ["a"]

    def test_no_filter_when_store_id_none(self, rag_qa):
        metadata = {"a": {"store_id": "29800447"}}
        assert rag_qa.filter_by_store_id(["a"], metadata, None) == ["a"]


class TestTimeOverlap:
    """分类命中后时间过滤 / 加权"""

    def test_parse_metadata_date_range(self, rag_qa):
        span = rag_qa.parse_metadata_date_range("20260501-20260530")
        assert span is not None
        assert str(span[0]) == "2026-05-01"
        assert str(span[1]) == "2026-05-30"

    def test_body_date_in_range_scores_one(self, rag_qa):
        score = rag_qa.time_overlap_score(
            "2026-05-01",
            "2026-05-30",
            "20260501-20260530",
            "日期: 2026-05-01 | 渠道: 搜索",
        )
        assert score == 1.0

    def test_june_file_zero_overlap_for_may_query(self, rag_qa):
        score = rag_qa.time_overlap_score(
            "2026-05-01",
            "2026-05-30",
            "20260601-20260630",
            "日期: 2026-06-01 | 渠道: 搜索",
        )
        assert score == 0.0

    def test_time_boost_prefers_matching_month(self, rag_qa):
        metadata = {
            "may": {
                "date_range": "20260501-20260530",
                "text": "日期: 2026-05-10 | 曝光人数: 100",
            },
            "jun": {
                "date_range": "20260601-20260630",
                "text": "日期: 2026-06-10 | 曝光人数对比幅度: 0.2",
            },
        }
        # 故意让 6 月 hybrid 更高，加权后 5 月应排前
        merged = [
            ("jun", 0.95, 0.9, 0.1),
            ("may", 0.55, 0.5, 0.1),
        ]
        boosted = rag_qa.apply_time_overlap_boost(
            merged,
            metadata,
            "2026-05-01",
            "2026-05-30",
            lambda_time=0.45,
        )
        assert boosted[0][0] == "may"

    def test_filter_by_time_range(self, rag_qa):
        metadata = {
            "may": {"date_range": "20260501-20260530", "text": "日期: 2026-05-01"},
            "jun": {"date_range": "20260601-20260630", "text": "日期: 2026-06-01"},
        }
        out = rag_qa.filter_by_time_range(
            ["may", "jun"], metadata, "2026-05-01", "2026-05-30"
        )
        assert out == ["may"]


class TestFaissBm25Search:
    """§5.4 / §5.5 向量与 BM25 检索"""

    def test_search_faiss_returns_chunk_ids(self, rag_qa, mini_persistence):
        q = np.zeros(1024, dtype=np.float32)
        q[0] = 1.0
        results = rag_qa.search_faiss(q, retrieve_k=2, persistence=mini_persistence)
        assert len(results) >= 1
        assert results[0][0] in ("cid_flow", "cid_glue", "cid_parent", "cid_other")

    def test_search_bm25_keyword_hit(self, rag_qa, mini_persistence):
        results = rag_qa.search_bm25("胶带胶水 销售额", retrieve_k=5, persistence=mini_persistence)
        chunk_ids = [cid for cid, _ in results]
        assert "cid_glue" in chunk_ids or "cid_parent" in chunk_ids


class TestPersistenceRoundtrip:
    """§5.2 持久化读写"""

    def test_save_and_load_metadata(self, rag_qa, mini_persistence, tmp_path):
        paths = mini_persistence["paths"]
        loaded = rag_qa.load_persistence(paths)
        assert "cid_flow" in loaded["metadata"]
        assert loaded["metadata"]["cid_flow"]["store_id"] == "29800447"
        with paths["metadata"].open("rb") as f:
            on_disk = pickle.load(f)
        assert on_disk["cid_flow"]["text"]


class TestBuildContext:
    """§7.2 上下文组装"""

    def test_parent_before_direct_and_score_order(self, rag_qa):
        parent = rag_qa.RetrievalResult(
            score=0.0, vector_score=0.0, bm25_score=0.0, hybrid_score=0.0,
            is_parent_context=True, text="父块内容", source_file="a.md",
            row_number=None, heading_path="一级类目:A", parent_chunk_id=None,
            store_name="店", store_id="1", store_city="上海", date_range="",
            chunk_id="p",
        )
        direct = rag_qa.RetrievalResult(
            score=0.9, vector_score=0.8, bm25_score=0.7, hybrid_score=0.85,
            is_parent_context=False, text="子块内容", source_file="a.md",
            row_number=None, heading_path="二级:B", parent_chunk_id="p",
            store_name="店", store_id="1", store_city="上海", date_range="",
            chunk_id="c",
        )
        ctx = rag_qa.build_context([direct, parent])
        assert ctx.index("父块上下文") < ctx.index("参考片段")
        assert "父块内容" in ctx
        assert "子块内容" in ctx


class TestFormatCitations:
    """§7.3 引用来源"""

    def test_parent_tag_in_citation(self, rag_qa):
        r = rag_qa.RetrievalResult(
            score=0.0, vector_score=0.0, bm25_score=0.0, hybrid_score=0.0,
            is_parent_context=True, text="t", source_file="a.md",
            row_number=None, heading_path="一级:A", parent_chunk_id=None,
            store_name="鲸条甄选超市（大居店）", store_id="29800447",
            store_city="上海", date_range="", chunk_id="p",
        )
        line = rag_qa.format_citations([r])
        assert "[父块]" in line
        assert "一级:A" in line


class TestSearchPipelineMocked:
    """§7.1 检索链路（mock Embedding / Rerank，不加载模型）"""

    def test_search_with_trace_and_parent_recall(self, rag_qa, mini_persistence):
        q_vec = np.zeros(1024, dtype=np.float32)
        q_vec[0] = 1.0

        def fake_rerank(query, candidates, top_k):
            return [(cid, 0.95 - i * 0.1, meta) for i, (cid, meta) in enumerate(candidates[:top_k])]

        with patch.object(rag_qa, "load_persistence", return_value=mini_persistence), \
             patch.object(rag_qa, "generate_embedding", return_value=q_vec), \
             patch.object(rag_qa, "rerank", side_effect=fake_rerank):
            results, trace = rag_qa.search(
                "胶带胶水 销售额",
                top_k=2,
                retrieve_k=5,
                store_id="29800447",
                return_trace=True,
            )

        assert trace.query == "胶带胶水 销售额"
        assert trace.use_bm25 is True
        assert "embedding" in trace.step_ms
        direct = [r for r in results if not r.is_parent_context]
        assert len(direct) >= 1
        assert all(r.store_id == "29800447" for r in direct)

    def test_search_no_bm25_skips_bm25_stage(self, rag_qa, mini_persistence):
        q_vec = np.zeros(1024, dtype=np.float32)
        q_vec[0] = 1.0
        with patch.object(rag_qa, "load_persistence", return_value=mini_persistence), \
             patch.object(rag_qa, "generate_embedding", return_value=q_vec), \
             patch.object(rag_qa, "rerank", return_value=[]):
            _, trace = rag_qa.search("流量", use_bm25=False, return_trace=True)
        assert trace.bm25_results == []
