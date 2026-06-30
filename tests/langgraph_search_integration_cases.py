# -*- coding: utf-8 -*-
"""方案二集成测试用例表（seed + ext + 质量门槛）"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class LangGraphIntegrationCase:
    case_id: str
    question: str
    expected_intent: str
    rag_query_contains: list[str] = field(default_factory=list)
    sql_query_contains: list[str] = field(default_factory=list)
    require_dual_query: bool = False
    min_sqs: int = 70
    forbid_pure_fallback: bool = True
    allow_debt: bool = False
    skip_without_llm: bool = True


SEED_CASES: list[LangGraphIntegrationCase] = [
    LangGraphIntegrationCase(
        case_id="seed_01",
        question="4月胶带胶水类目的销售额是多少？",
        expected_intent="rag",
        rag_query_contains=["胶带胶水", "销售"],
        min_sqs=65,
    ),
    LangGraphIntegrationCase(
        case_id="seed_02",
        question="SKU TJ13204 的销量",
        expected_intent="rag",
        rag_query_contains=["TJ13204"],
        min_sqs=70,
    ),
    LangGraphIntegrationCase(
        case_id="seed_03",
        question="查询订单号 1902125673135767127 的商品名称、实付销售额、退款原因和问题描述",
        expected_intent="sql",
        sql_query_contains=["1902125673135767127"],
        min_sqs=75,
    ),
    LangGraphIntegrationCase(
        case_id="seed_04",
        question="4月文具办公销售额和同期退款订单数",
        expected_intent="mixed",
        rag_query_contains=["文具", "销售"],
        sql_query_contains=["退款"],
        require_dual_query=True,
        min_sqs=70,
    ),
]

EXT_CASES: list[LangGraphIntegrationCase] = [
    LangGraphIntegrationCase(
        case_id="ext_01",
        question="4月文具办公一级类目的销售汇总情况",
        expected_intent="rag",
        rag_query_contains=["文具办公"],
        min_sqs=70,
    ),
    LangGraphIntegrationCase(
        case_id="ext_02",
        question="统计每个城市的订单商品记录数",
        expected_intent="sql",
        sql_query_contains=["城市"],
        min_sqs=65,
    ),
    LangGraphIntegrationCase(
        case_id="ext_12",
        question="胶带胶水卖了多少，退款多不多",
        expected_intent="mixed",
        require_dual_query=True,
        min_sqs=70,
    ),
]

ALL_INTEGRATION_CASES = SEED_CASES + EXT_CASES
