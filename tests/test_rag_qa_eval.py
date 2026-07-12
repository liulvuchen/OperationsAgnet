# -*- coding: utf-8 -*-
"""RAG 检索评测指标单元测试（不加载 bge 模型）"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from rag_integration_helpers import (
    check_search_case,
    reciprocal_rank_for_case,
    run_retrieval_eval,
)
from rag_qa_integration_cases import INTEGRATION_SEARCH_CASES


@dataclass
class _FakeResult:
    source_file: str
    text: str
    date_range: str = ""
    heading_path: str = ""
    is_parent_context: bool = False


class TestRetrievalEvalMetrics:
    """Hit Rate / MRR 计算逻辑"""

    def test_check_search_case_seed_01_hit(self):
        case = next(c for c in INTEGRATION_SEARCH_CASES if c["id"] == "seed_01")
        results = [
            _FakeResult(
                source_file="美团/商品数据/商品分类销售/202604.md",
                heading_path="一级类目:文具办公 > 二级类目:胶带胶水",
                text="459.46 元",
            ),
        ]
        assert check_search_case(results, case)

    def test_check_search_case_miss_without_direct(self):
        case = next(c for c in INTEGRATION_SEARCH_CASES if c["id"] == "seed_03")
        results = [
            _FakeResult(
                source_file="美团/商品数据/商品销售/x.csv",
                text="无关内容",
                is_parent_context=True,
            ),
        ]
        assert not check_search_case(results, case)

    def test_reciprocal_rank_cumulative_prefix(self):
        case = {
            "id": "demo",
            "question": "demo",
            "source_file_contains": ["商品销售"],
            "text_contains": ["TJ13204"],
        }
        results = [
            _FakeResult(source_file="美团/商品数据/商品分类销售/x.md", text="其他"),
            _FakeResult(source_file="美团/商品数据/商品销售/x.csv", text="TJ13204 销量"),
        ]
        assert reciprocal_rank_for_case(results, case) == pytest.approx(0.5)

    def test_run_retrieval_eval_mock_search(self):
        case = INTEGRATION_SEARCH_CASES[0]

        def fake_search(question: str, *, top_k: int, retrieve_k: int) -> list[Any]:
            assert question == case["question"]
            return [
                _FakeResult(
                    source_file="美团/商品数据/商品分类销售/202604.md",
                    heading_path="二级类目:胶带胶水",
                    text="459.46",
                ),
            ]

        report = run_retrieval_eval([case], fake_search)
        assert report.total == 1
        assert report.hits == 1
        assert report.hit_rate == 1.0
        assert report.mrr == 1.0
        assert report.cases[0].case_id == case["id"]
