# -*- coding: utf-8 -*-
"""6 月（202606）MySQL 与 RAG 向量库集成验证用例常量"""

from __future__ import annotations

from typing import Any

JUNE_FILE_TOKEN = "202606"
JUNE_DATE_RANGE = "20260601-20260630"
PRIOR_MONTH_TOKENS = ["202604", "202605"]

# RAG：6 月应存在的源文件路径关键词（AND 匹配）
JUNE_RAG_SOURCE_PATTERNS: list[list[str]] = [
    ["商品销售", "202606"],
    ["商品分类销售", "202606"],
    ["门店流量明细", "202606"],
    ["流量渠道明细", "202606"],
    ["门店成交明细", "202606"],
    ["门店财务明细", "202606"],
    ["评价数据", "202606"],
]

# MySQL：6 月订单日期范围
JUNE_ORDER_DATE_START = "2026-06-01"
JUNE_ORDER_DATE_END = "2026-06-30"

PRIOR_MYSQL_DATE_RANGES: dict[str, tuple[str, str]] = {
    "202604": ("2026-04-01", "2026-04-30"),
    "202605": ("2026-05-01", "2026-05-31"),
}

# 6 月 RAG search 用例（integration 全链路）
JUNE_SEARCH_CASES: list[dict[str, Any]] = [
    {
        "id": "june_01",
        "question": "6月门店曝光人数情况",
        "source_file_contains": ["202606"],
        "source_file_contains_any": ["门店流量明细", "流量渠道明细"],
        "text_contains": ["曝光人数"],
    },
    {
        "id": "june_02",
        "question": "6月商品销售明细中诺贝奇收边胶",
        "source_file_contains": ["商品销售", "202606"],
        "text_contains": ["诺贝奇"],
        "top_k": 10,
        "retrieve_k": 30,
    },
    {
        "id": "june_03",
        "question": "6月评价分析明细中商品质量评分",
        "source_file_contains": ["评价数据", "202606"],
        "date_range_contains": ["202606"],
        "text_contains": ["商品质量评分"],
        "top_k": 10,
        "retrieve_k": 30,
    },
]

# 4 月种子回归用例（验证 6 月增量未破坏历史检索）
APRIL_SEED_REGRESSION_CASE: dict[str, Any] = {
    "id": "april_seed_01",
    "question": "4月胶带胶水类目的销售额是多少？",
    "source_file_contains": ["商品分类销售", "202604"],
    "heading_contains": ["胶带胶水"],
}
