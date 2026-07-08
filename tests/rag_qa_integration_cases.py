# -*- coding: utf-8 -*-
"""rag_qa 切片准确性集成验证用例（与 spec/rag_qa.md §16.4 同步）"""

from __future__ import annotations

from typing import Any

# 每条用例：
# - question: 用户问题
# - source_file_contains: 至少一条 hit 的 source_file 须包含全部子串（AND）
# - source_file_contains_any: 至少一条 hit 的 source_file 须包含任一子串（OR，用于成交/财务等多源）
# - date_range_contains: 至少一条 hit 的 date_range 须包含全部子串（AND，锁定月份）
# - heading_contains: 至少一条 hit 的 heading_path 或 text 须包含其一（OR）
# - text_contains: 至少一条 hit 的 text 须同时包含全部子串（AND）
# - text_must_not_contain: 所有直接命中切片的 text 均不得包含任一子串（可选）
# - top_k / retrieve_k: 覆盖默认检索参数（可选，日期/细粒度行切片场景可适当加大）
# - require_parent: 是否必须召回 MD 父块（可选）
# - seed: 是否为 4 条种子问题

INTEGRATION_SEARCH_CASES: list[dict[str, Any]] = [
    # --- 4 条种子问题 ---
    {
        "id": "seed_01",
        "seed": True,
        "question": "4月胶带胶水类目的销售额是多少？",
        "source_file_contains": ["商品分类销售", "202604"],
        "heading_contains": ["胶带胶水"],
        "text_contains": ["459.46"],
        "require_parent": False,
    },
    {
        "id": "seed_02",
        "seed": True,
        "question": "门店曝光人数趋势",
        "source_file_contains_any": ["门店流量明细", "流量渠道明细"],
        "text_contains": ["曝光人数"],
    },
    {
        "id": "seed_03",
        "seed": True,
        "question": "SKU TJ13204 的销量",
        "source_file_contains": ["商品销售"],
        "text_contains": ["TJ13204"],
    },
    {
        "id": "seed_04",
        "seed": True,
        "question": "4月评价分析明细中商品质量评分1.0的用户评价",
        "source_file_contains": ["评价数据"],
        "date_range_contains": ["202604"],
        "text_contains": ["商品质量评分: 1.0"],
        "top_k": 20,
        "retrieve_k": 50,
    },
    # --- 由种子扩展的 20 条 ---
    {
        "id": "ext_01",
        "seed": False,
        "question": "4月文具办公一级类目的销售汇总情况",
        "source_file_contains": ["商品分类销售", "202604"],
        "heading_contains": ["文具办公"],
    },
    {
        "id": "ext_02",
        "seed": False,
        "question": "花生二级类目4月销量和实际销售额",
        "source_file_contains": ["商品分类销售", "202604"],
        "heading_contains": ["花生"],
        "text_contains": ["总销量"],
    },
    {
        "id": "ext_03",
        "seed": False,
        "question": "4月乐事二级类目实际销售额是多少",
        "source_file_contains": ["商品分类销售", "202604"],
        "heading_contains": ["乐事"],
    },
    {
        "id": "ext_04",
        "seed": False,
        "question": "袋装泡面类目总销量占比",
        "source_file_contains": ["商品分类销售"],
        "heading_contains": ["袋装泡面"],
        "text_contains": ["总销量占比"],
    },
    {
        "id": "ext_05",
        "seed": False,
        "question": "6月1日门店曝光人数是多少",
        "source_file_contains_any": ["门店流量明细", "流量渠道明细"],
        "date_range_contains": ["202606"],
        "text_contains": ["曝光人数"],
        "top_k": 20,
        "retrieve_k": 50,
    },
    {
        "id": "ext_06",
        "seed": False,
        "question": "4月搜索渠道下单人数",
        "source_file_contains": ["流量渠道明细"],
        "date_range_contains": ["202604"],
        "text_contains": ["搜索", "下单人数"],
        "top_k": 20,
        "retrieve_k": 50,
    },
    {
        "id": "ext_07",
        "seed": False,
        "question": "6月曝光入店转化率",
        "source_file_contains_any": ["门店流量明细", "流量渠道明细"],
        "date_range_contains": ["202606"],
        "text_contains": ["曝光-入店率"],
        "top_k": 20,
        "retrieve_k": 50,
    },
    {
        "id": "ext_08",
        "seed": False,
        "question": "4月1日推单数和有效订单数",
        "source_file_contains": ["门店成交明细", "202604"],
        "text_contains": ["推单数"],
    },
    {
        "id": "ext_09",
        "seed": False,
        "question": "4月2日推单数和原价交易额",
        "source_file_contains": ["门店成交明细", "202604"],
        "text_contains": ["推单数"],
        "top_k": 10,
        "retrieve_k": 30,
    },
    {
        "id": "ext_10",
        "seed": False,
        "question": "4月商家补贴金额情况",
        "source_file_contains_any": ["门店成交明细", "门店财务明细"],
        "date_range_contains": ["202604"],
        "text_contains": ["商家补贴"],
        "top_k": 20,
        "retrieve_k": 50,
    },
    {
        "id": "ext_11",
        "seed": False,
        "question": "4月差评订单数统计",
        "source_file_contains": ["门店成交明细", "202604"],
        "text_contains": ["差评订单数"],
    },
    {
        "id": "ext_12",
        "seed": False,
        "question": "4月平均配送评分",
        "source_file_contains": ["门店成交明细", "202604"],
        "text_contains": ["平均配送评分"],
    },
    {
        "id": "ext_13",
        "seed": False,
        "question": "4月评价分析明细中商品质量评分1.0的差评记录",
        "source_file_contains": ["评价数据"],
        "date_range_contains": ["202604"],
        "text_contains": ["商品质量评分: 1.0"],
        "top_k": 20,
        "retrieve_k": 50,
    },
    {
        "id": "ext_14",
        "seed": False,
        "question": "用户评价提到收纳盒与图片不符",
        "source_file_contains": ["评价数据"],
        "text_contains": ["收纳盒", "图片不符"],
    },
    {
        "id": "ext_15",
        "seed": False,
        "question": "FaSoLa玻璃胶4月实际销售额",
        "source_file_contains": ["商品销售", "202604"],
        "text_contains": ["FaSoLa", "玻璃胶"],
    },
    {
        "id": "ext_16",
        "seed": False,
        "question": "商品条码6931481223296的销售额",
        "source_file_contains": ["商品销售"],
        "text_contains": ["6931481223296"],
    },
    {
        "id": "ext_17",
        "seed": False,
        "question": "4月1日门店财务佣金是多少",
        "source_file_contains": ["门店财务明细", "202604"],
        "text_contains": ["佣金"],
        "top_k": 10,
        "retrieve_k": 30,
    },
    {
        "id": "ext_18",
        "seed": False,
        "question": "4月推荐活动渠道曝光人数",
        "source_file_contains": ["流量渠道明细"],
        "date_range_contains": ["202604"],
        "text_contains": ["推荐", "曝光人数"],
        "top_k": 20,
        "retrieve_k": 50,
    },
    {
        "id": "ext_19",
        "seed": False,
        "question": "自热火锅类目原价销售额",
        "source_file_contains": ["商品分类销售"],
        "heading_contains": ["自热火锅"],
        "text_contains": ["原价销售额"],
    },
    {
        "id": "ext_20",
        "seed": False,
        "question": "家居收纳二级类目4月销售指标",
        "source_file_contains": ["商品分类销售", "202604"],
        "heading_contains": ["家居收纳"],
    },
]
