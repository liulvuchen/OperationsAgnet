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

    def test_build_allowed_chunk_ids_category_and_time(self, rag_qa):
        metadata = {
            "may_flow": {
                "data_category": "流量",
                "data_domain": "门店流量明细",
                "date_range": "20260501-20260530",
                "text": "日期: 2026-05-01 | 曝光",
                "store_id": "29800447",
                "source_file": "美团/流量数据/门店流量明细/may.csv",
            },
            "jun_flow": {
                "data_category": "流量",
                "data_domain": "门店流量明细",
                "date_range": "20260601-20260630",
                "text": "日期: 2026-06-01 | 曝光对比幅度",
                "store_id": "29800447",
                "source_file": "美团/流量数据/门店流量明细/jun.csv",
            },
            "may_goods": {
                "data_category": "商品",
                "data_domain": "商品销售",
                "date_range": "20260501-20260530",
                "text": "日期: 2026-05-01",
                "store_id": "29800447",
                "source_file": "美团/商品数据/商品销售/may.csv",
            },
        }
        out = rag_qa.build_allowed_chunk_ids(
            metadata,
            store_id="29800447",
            data_category="流量",
            time_start="2026-05-01",
            time_end="2026-05-31",
        )
        assert out == ["may_flow"]

    def test_build_allowed_chunk_ids_domain_filters_channel(self, rag_qa):
        metadata = {
            "store_flow": {
                "data_category": "流量",
                "source_file": "美团/流量数据/门店流量明细/may.csv",
                "date_range": "20260501-20260530",
                "text": "日期: 2026-05-01 | 门店曝光",
                "store_id": "29800447",
            },
            "channel_flow": {
                "data_category": "流量",
                "source_file": "美团/流量数据/流量渠道明细/may.csv",
                "date_range": "20260501-20260530",
                "text": "日期: 2026-05-01 | 渠道曝光",
                "store_id": "29800447",
            },
        }
        out = rag_qa.build_allowed_chunk_ids(
            metadata,
            store_id="29800447",
            data_category="流量",
            data_domain="门店流量明细",
            time_start="2026-05-01",
            time_end="2026-05-31",
        )
        assert out == ["store_flow"]


class TestCategoryTimeSubsetSearch:
    """分类∩时间子集内检索：不得因语义分高而召回错月"""

    def _flow_may_jun_persistence(self, rag_qa, tmp_path):
        """同属流量类：5 月向量分故意更低，6 月更高"""
        chunks = [
            rag_qa.ChunkRecord(
                chunk_id="cid_may",
                source_file="美团/流量数据/门店流量明细/may.csv",
                file_type="csv",
                row_number=2,
                heading_path=None,
                data_category="流量",
                date_range="20260501-20260530",
                text="日期: 2026-05-10 | 门店流量明细 曝光人数 100",
                file_mtime=1.0,
                char_offset=None,
                heading_level=None,
                parent_chunk_id=None,
                store_name="鲸条甄选超市（大居店）",
                store_id="29800447",
                store_city="上海",
            ),
            rag_qa.ChunkRecord(
                chunk_id="cid_jun",
                source_file="美团/流量数据/门店流量明细/jun.csv",
                file_type="csv",
                row_number=2,
                heading_path=None,
                data_category="流量",
                date_range="20260601-20260630",
                text="日期: 2026-06-10 | 门店流量明细 曝光人数对比幅度 0.2",
                file_mtime=1.0,
                char_offset=None,
                heading_level=None,
                parent_chunk_id=None,
                store_name="鲸条甄选超市（大居店）",
                store_id="29800447",
                store_city="上海",
            ),
        ]
        # 第 0 维给 6 月，第 1 维给 5 月：query 偏向第 0 维时 6 月语义更高
        vectors = np.zeros((2, 1024), dtype=np.float32)
        vectors[0, 1] = 1.0  # may
        vectors[1, 0] = 1.0  # jun
        metadata, page_info = rag_qa._build_metadata_and_page_info(chunks)
        bm25_data = rag_qa.build_bm25_index(chunks)
        stores = rag_qa.build_stores_summary(chunks)
        index = rag_qa.build_faiss_index(vectors)
        base = tmp_path / "faiss_may_jun"
        base.mkdir(parents=True)
        paths = {
            "base": base,
            "index": base / "index.faiss",
            "metadata": base / "metadata.pkl",
            "page_info": base / "page_info.pkl",
            "bm25": base / "bm25_index.pkl",
            "stores": base / "stores.pkl",
            "build_meta": base / "build_meta.json",
        }
        rag_qa.save_persistence(index, metadata, page_info, bm25_data, stores, paths)
        rag_qa._persistence_cache = None
        return rag_qa.load_persistence(paths)

    def test_search_faiss_in_allowed_only_may(self, rag_qa, tmp_path):
        persistence = self._flow_may_jun_persistence(rag_qa, tmp_path)
        q = np.zeros(1024, dtype=np.float32)
        q[0] = 1.0  # 更贴近 jun
        # 全库 ANN 会优先 jun
        all_hits = rag_qa.search_faiss(q, retrieve_k=2, persistence=persistence)
        assert all_hits[0][0] == "cid_jun"
        # 子集仅 may 时只能出 may
        subset = rag_qa.search_faiss_in_allowed(
            q, {"cid_may"}, retrieve_k=2, persistence=persistence
        )
        assert [cid for cid, _ in subset] == ["cid_may"]

    def test_search_may_query_excludes_june(self, rag_qa, tmp_path):
        persistence = self._flow_may_jun_persistence(rag_qa, tmp_path)
        q_vec = np.zeros(1024, dtype=np.float32)
        q_vec[0] = 1.0  # 语义偏向 6 月
        base_cfg = dict(rag_qa.get_rag_qa_config())
        base_cfg.update(
            {
                "time_hard_filter_with_category": True,
                "time_fallback_relax_category": False,
                "time_overlap_lambda_with_category": 0.45,
                "default_store_id": "29800447",
                "parent_recall_enabled": False,
                "score_threshold": 0.0,
            }
        )

        def fake_rerank(query, candidates, top_k):
            return [
                (cid, 0.9 - i * 0.1, meta)
                for i, (cid, meta) in enumerate(candidates[:top_k])
            ]

        with patch.object(rag_qa, "load_persistence", return_value=persistence), \
             patch.object(rag_qa, "generate_embedding", return_value=q_vec), \
             patch.object(rag_qa, "rerank", side_effect=fake_rerank), \
             patch.object(rag_qa, "get_rag_qa_config", return_value=base_cfg):
            results = rag_qa.search(
                "5月流量数据中门店曝光量变化趋势？",
                top_k=5,
                retrieve_k=5,
                store_id="29800447",
                use_rerank=True,
                use_bm25=False,
                data_category="流量",
                time_start="2026-05-01",
                time_end="2026-05-31",
            )
        direct = [r for r in results if not r.is_parent_context]
        assert direct
        assert all("202605" in (r.date_range or "") for r in direct)
        assert all("202606" not in (r.date_range or "") for r in direct)

    def test_empty_subset_no_category_fallback(self, rag_qa, tmp_path):
        persistence = self._flow_may_jun_persistence(rag_qa, tmp_path)
        q_vec = np.zeros(1024, dtype=np.float32)
        q_vec[0] = 1.0
        base_cfg = dict(rag_qa.get_rag_qa_config())
        base_cfg.update(
            {
                "time_hard_filter_with_category": True,
                "time_fallback_relax_category": False,
                "default_store_id": "29800447",
                "parent_recall_enabled": False,
                "score_threshold": 0.0,
            }
        )

        with patch.object(rag_qa, "load_persistence", return_value=persistence), \
             patch.object(rag_qa, "generate_embedding", return_value=q_vec), \
             patch.object(rag_qa, "get_rag_qa_config", return_value=base_cfg):
            # 4 月：索引里无重合切片 → 空，不得回退到 5/6 月
            results = rag_qa.search(
                "4月流量曝光",
                top_k=5,
                retrieve_k=5,
                store_id="29800447",
                use_rerank=False,
                use_bm25=False,
                data_category="流量",
                time_start="2026-04-01",
                time_end="2026-04-30",
            )
        assert results == []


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

    def test_score_threshold_drops_low_rerank_not_pad_top_k(self, rag_qa, mini_persistence):
        """Rerank 绝对门槛：低分切片丢弃，不凑满 top_k"""
        q_vec = np.zeros(1024, dtype=np.float32)
        q_vec[0] = 1.0
        base_cfg = dict(rag_qa.get_rag_qa_config())
        base_cfg.update(
            {
                "score_threshold": 0.35,
                "parent_recall_enabled": False,
                "default_store_id": "29800447",
            }
        )

        def fake_rerank(query, candidates, top_k):
            # 末位模拟低分噪声（如护发素 0.244）；前部高分保留
            out = []
            for i, (cid, meta) in enumerate(candidates[:top_k]):
                score = 0.244 if i == len(candidates[:top_k]) - 1 else 0.90 - i * 0.01
                out.append((cid, score, meta))
            return out

        with patch.object(rag_qa, "load_persistence", return_value=mini_persistence), \
             patch.object(rag_qa, "generate_embedding", return_value=q_vec), \
             patch.object(rag_qa, "rerank", side_effect=fake_rerank), \
             patch.object(rag_qa, "get_rag_qa_config", return_value=base_cfg):
            results = rag_qa.search(
                "4月文具办公一级类目",
                top_k=5,
                retrieve_k=5,
                store_id="29800447",
                use_rerank=True,
                use_bm25=False,
            )
        direct = [r for r in results if not r.is_parent_context]
        assert direct
        assert all(r.score >= 0.35 for r in direct)
        assert all(r.score > 0.5 for r in direct)
        # 低分噪声被丢弃后条数少于 top_k，不凑满
        assert len(direct) < 5
        assert len(direct) >= 1