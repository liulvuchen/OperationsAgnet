# -*- coding: utf-8 -*-
"""agentic_search 约束验证：C1 双轨分离、C2 意图非空、C3 实体保留"""

from __future__ import annotations

import re
from typing import Any

ORDER_NO_RE = re.compile(r"\d{15,20}")
SKU_RE = re.compile(r"\b[A-Z]{0,3}\d{4,12}\b", re.I)


def validate_dual_track(intent: str, rag_query: str, sql_query: str) -> list[str]:
    """C1: mixed 时 rag_query 与 sql_query 须分离且不得相同"""
    errors: list[str] = []
    if intent != "mixed":
        return errors
    rq = (rag_query or "").strip()
    sq = (sql_query or "").strip()
    if not rq or not sq:
        errors.append("[agentic_search.C2] mixed 意图时 rag_query 与 sql_query 均不得为空")
    if rq and sq and rq == sq:
        errors.append(
            "[agentic_search.C1] mixed 意图时 rag_query 与 sql_query 不得相同；"
            "请拆分为报表问句与订单库问句"
        )
    return errors


def validate_intent_queries(intent: str, rag_query: str, sql_query: str) -> list[str]:
    """C2: 按 intent 检查 query 非空"""
    errors: list[str] = []
    if intent == "rag" and not (rag_query or "").strip():
        errors.append("[agentic_search.C2] intent=rag 时 rag_query 不得为空")
    if intent == "sql" and not (sql_query or "").strip():
        errors.append("[agentic_search.C2] intent=sql 时 sql_query 不得为空")
    if intent == "mixed":
        if not (rag_query or "").strip():
            errors.append("[agentic_search.C2] intent=mixed 时 rag_query 不得为空")
        if not (sql_query or "").strip():
            errors.append("[agentic_search.C2] intent=mixed 时 sql_query 不得为空")
    return errors


def validate_entity_preserved(original: str, rewritten: str, constraint_id: str = "agentic_search.C3") -> list[str]:
    """C3: 订单号、SKU 等实体须保留在改写结果中"""
    errors: list[str] = []
    combined = f"{rewritten}"
    for m in ORDER_NO_RE.finditer(original):
        token = m.group(0)
        if token not in combined:
            errors.append(f"[{constraint_id}] 订单号 {token} 未保留在改写结果中")
    for m in SKU_RE.finditer(original):
        token = m.group(0)
        if len(token) >= 5 and token not in combined:
            errors.append(f"[{constraint_id}] SKU/编码 {token} 未保留在改写结果中")
    return errors


def validate_trace_has_cot_fields(trace: Any) -> list[str]:
    """C6: Trace 须含 cot_summary / answer_hints 字段（有 structured_rewrite 时）"""
    errors: list[str] = []
    rw = getattr(trace, "structured_rewrite", None)
    if rw is None:
        return errors
    if not getattr(rw, "cot_summary", ""):
        errors.append("[agentic_search.C6] structured_rewrite 缺少 cot_summary，Trace 不可追溯")
    return errors
