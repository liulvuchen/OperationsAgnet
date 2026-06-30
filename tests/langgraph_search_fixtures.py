# -*- coding: utf-8 -*-
"""方案二 LangGraph 测试 fixtures"""

from __future__ import annotations

STRUCTURED_RAG_ONLY = """{
  "intent_hint": "rag",
  "rag_query": "2026年4月 胶带胶水 类目 原价销售额",
  "sql_query": "",
  "keywords": ["胶带胶水", "销售额"],
  "time_range": {"start": "2026-04-01", "end": "2026-04-30"},
  "entities": {"order_no": "", "sku": "", "barcode": ""}
}"""

STRUCTURED_SQL_ONLY = """{
  "intent_hint": "sql",
  "rag_query": "",
  "sql_query": "查询订单号 1902125673135767127 的商品名称、实付销售额、退款原因和问题描述",
  "keywords": [],
  "time_range": null,
  "entities": {"order_no": "1902125673135767127", "sku": "", "barcode": ""}
}"""

STRUCTURED_MIXED = """{
  "intent_hint": "mixed",
  "rag_query": "2026年4月 文具办公 原价销售额",
  "sql_query": "2026年4月 退款成功订单数 统计",
  "keywords": ["文具办公"],
  "time_range": {"start": "2026-04-01", "end": "2026-04-30"},
  "entities": {"order_no": "", "sku": "", "barcode": ""}
}"""

STRUCTURED_BAD_JSON = "{ intent_hint: rag, rag_query: broken"

STRUCTURED_CONFLICT = """{
  "intent_hint": "rag",
  "rag_query": "类目销售",
  "sql_query": "",
  "keywords": [],
  "time_range": null,
  "entities": {"order_no": "1902125673135767127", "sku": "", "barcode": ""}
}"""

STRUCTURED_SKU = """{
  "intent_hint": "rag",
  "rag_query": "SKU TJ13204 销量",
  "sql_query": "",
  "keywords": ["TJ13204"],
  "time_range": null,
  "entities": {"order_no": "", "sku": "TJ13204", "barcode": ""}
}"""

STRUCTURED_FENCE = """```json
{
  "intent_hint": "rag",
  "rag_query": "4月曝光人数趋势",
  "sql_query": "",
  "keywords": [],
  "time_range": null,
  "entities": {"order_no": "", "sku": "", "barcode": ""}
}
```"""
