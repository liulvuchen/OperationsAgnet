# -*- coding: utf-8
"""SQS 质量评估与 PureFallback 单元测试（通用逻辑，非 case_id 硬编码）"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = PROJECT_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

import agentic_search as as_mod  # noqa: E402
from langgraph_search_quality import (  # noqa: E402
    compute_sqs,
    is_pure_fallback_rag,
    is_pure_fallback_sql,
)


@dataclass
class _FakeCase:
    case_id: str = "fake"
    question: str = ""
    expected_intent: str = "rag"
    rag_query_contains: list[str] = field(default_factory=list)
    sql_query_contains: list[str] = field(default_factory=list)
    require_dual_query: bool = False
    min_sqs: int = 70
    forbid_pure_fallback: bool = True
    allow_debt: bool = False


def _trace_with_rag(question: str, rag_query: str, notes: list[str] | None = None):
    trace = as_mod.SearchTrace(question=question, intent="rag")
    trace.structured_rewrite = as_mod.StructuredRewrite(
        intent_hint="rag", rag_query=rag_query
    )
    trace.sub_tasks = [
        as_mod.SubTask("rag_1", as_mod.TaskType.RAG, rag_query or question, question)
    ]
    trace.sub_results = [
        as_mod.SubTaskResult(task=trace.sub_tasks[0], rag_attempts=[as_mod.RagAttemptTrace(1, rag_query, 0.9, 1, True)])
    ]
    if notes:
        trace.notes.extend(notes)
    return trace


class TestPureFallback:
    def test_empty_rag_no_autofill_is_pure_fallback(self):
        q = "SKU TJ13204 的销量"
        trace = _trace_with_rag(q, "")
        trace.structured_rewrite = as_mod.StructuredRewrite(intent_hint="rag", rag_query="")
        assert is_pure_fallback_rag(trace, q, "rag") is True

    def test_entity_autofill_not_pure_fallback(self):
        q = "SKU TJ13204 的销量"
        trace = _trace_with_rag(q, "SKU TJ13204 销量", ["rag_query_autofill:from_entities_sku"])
        assert is_pure_fallback_rag(trace, q, "rag") is False

    def test_raw_question_only_autofill_is_pure_fallback(self):
        q = "4月文具办公一级类目"
        trace = _trace_with_rag(q, q, ["rag_query_autofill:from_raw_question"])
        assert is_pure_fallback_rag(trace, q, "rag") is True


class TestComputeSqs:
    def test_good_rag_scores_high(self):
        q = "SKU TJ13204 的销量"
        case = _FakeCase(
            question=q,
            expected_intent="rag",
            rag_query_contains=["TJ13204"],
            min_sqs=70,
        )
        trace = _trace_with_rag(
            q, "SKU TJ13204 销量", ["rag_query_autofill:from_entities_sku"]
        )
        v = compute_sqs(trace, case, as_mod)
        assert v.sqs >= 70
        assert v.passed is True
        assert v.pure_fallback_rag is False

    def test_intent_mismatch_fails(self):
        case = _FakeCase(expected_intent="sql", min_sqs=70)
        trace = as_mod.SearchTrace(question="q", intent="rag")
        v = compute_sqs(trace, case, as_mod)
        assert v.passed is False
        assert v.sqs < 70

    def test_mixed_duplicate_query_fails_dual_track(self):
        q = "混合"
        case = _FakeCase(
            question=q,
            expected_intent="mixed",
            require_dual_query=True,
            min_sqs=70,
        )
        trace = as_mod.SearchTrace(question=q, intent="mixed")
        trace.structured_rewrite = as_mod.StructuredRewrite(
            intent_hint="mixed", rag_query="same", sql_query="same"
        )
        v = compute_sqs(trace, case, as_mod)
        assert not v.passed
        assert "rag_query" in " ".join(v.failures).lower() or "相同" in " ".join(v.failures)
        assert not v.passed

    def test_forbid_pure_fallback_blocks_pass(self):
        q = "test"
        case = _FakeCase(question=q, expected_intent="rag", min_sqs=50, forbid_pure_fallback=True)
        trace = _trace_with_rag(q, q)
        trace.structured_rewrite = as_mod.StructuredRewrite(intent_hint="rag", rag_query=q)
        v = compute_sqs(trace, case, as_mod)
        assert v.pure_fallback_rag is True
        assert v.passed is False

    def test_sql_query_same_as_question_not_pure_fallback(self):
        q = "统计每个城市的订单商品记录数"
        case = _FakeCase(question=q, expected_intent="sql", sql_query_contains=["城市"], min_sqs=65)
        trace = as_mod.SearchTrace(question=q, intent="sql")
        trace.structured_rewrite = as_mod.StructuredRewrite(
            intent_hint="sql", rag_query="", sql_query=q
        )
        trace.sub_tasks = [
            as_mod.SubTask("sql_1", as_mod.TaskType.SQL, q, q)
        ]
        assert is_pure_fallback_sql(trace, q, "sql") is False
        v = compute_sqs(trace, case, as_mod)
        assert v.passed is True
