# -*- coding: utf-8 -*-
"""防假通过负向测试：坏 structured 不得静默过关"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = PROJECT_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

import agentic_search as as_mod  # noqa: E402
from langgraph_search_quality import compute_sqs, is_pure_fallback_rag  # noqa: E402


@dataclass
class _FakeCase:
    case_id: str
    question: str
    expected_intent: str = "rag"
    rag_query_contains: list[str] = field(default_factory=list)
    sql_query_contains: list[str] = field(default_factory=list)
    require_dual_query: bool = False
    min_sqs: int = 70
    forbid_pure_fallback: bool = True
    allow_debt: bool = False


class TestAntiFakePassQualityGate:
    def test_neg_empty_rag_structured_fails_sqs(self):
        case = _FakeCase(case_id="neg_01", question="SKU TJ13204 的销量", expected_intent="rag")
        trace = as_mod.SearchTrace(question=case.question, intent="rag")
        trace.structured_rewrite = as_mod.StructuredRewrite(intent_hint="rag", rag_query="")
        trace.sub_tasks = [
            as_mod.SubTask("rag_1", as_mod.TaskType.RAG, case.question, case.question)
        ]
        v = compute_sqs(trace, case, as_mod)
        assert is_pure_fallback_rag(trace, case.question, "rag") is True
        assert v.passed is False

    def test_neg_mixed_duplicate_queries_fails(self):
        case = _FakeCase(
            case_id="neg_02",
            question="混合题",
            expected_intent="mixed",
            require_dual_query=True,
        )
        trace = as_mod.SearchTrace(question=case.question, intent="mixed")
        trace.structured_rewrite = as_mod.StructuredRewrite(
            intent_hint="mixed", rag_query="同一句话", sql_query="同一句话"
        )
        v = compute_sqs(trace, case, as_mod)
        assert v.passed is False

    def test_neg_sql_called_on_pure_rag_fails_l3(self):
        from langgraph_search_quality import evaluate_l3_behavior

        case = _FakeCase(case_id="neg_03", question="4月曝光", expected_intent="rag")
        trace = as_mod.SearchTrace(question=case.question, intent="rag")
        sql_task = as_mod.SubTask("sql_1", as_mod.TaskType.SQL, "x", case.question)
        trace.sub_results = [as_mod.SubTaskResult(task=sql_task)]
        issues = evaluate_l3_behavior(trace, case, as_mod)
        assert any("不应调用 SQL" in i for i in issues)


class TestAntiFakePassPipelineMock:
    @patch.object(as_mod, "rewrite_decide_query")
    @patch.object(as_mod, "expand_rag_query", side_effect=lambda t, a, r, k="": t.query)
    @patch.object(as_mod, "refine_sql_query", side_effect=lambda t, a, o: t.query)
    def test_neg_normalize_disabled_empty_rag_pure_fallback(
        self, _refine, _expand, mock_rewrite
    ):
        """关闭 normalize 时空 rag_query 应被 PureFallback 拦截（质量层）"""
        mock_rewrite.return_value = as_mod.RewriteDecideResult(
            rewrite=as_mod.StructuredRewrite(intent_hint="rag", rag_query=""),
            need_rewrite=True,
            confidence=50.0,
            reason="test",
        )
        rag = MagicMock()
        rag.search.return_value = ([], MagicMock())
        rag.warmup_models.return_value = None
        rag.build_context.return_value = ""
        rag.format_citations.return_value = ""

        cfg = as_mod.get_agentic_search_config()
        cfg = {**cfg, "normalize_rewrite": False}

        with patch.object(as_mod, "get_agentic_search_config", return_value=cfg):
            _, _, trace = as_mod.run_langgraph_search(
                "SKU TJ13204 的销量",
                rag_qa=rag,
                sql_vanna=MagicMock(),
                vn=MagicMock(),
                cfg=cfg,
            )

        case = _FakeCase(case_id="neg_04", question="SKU TJ13204 的销量", expected_intent="rag")
        assert is_pure_fallback_rag(trace, case.question, "rag") is True
        v = compute_sqs(trace, case, as_mod)
        assert v.passed is False

    @patch.object(as_mod, "rewrite_decide_query")
    @patch.object(as_mod, "expand_rag_query", side_effect=lambda t, a, r, k="": t.query)
    @patch.object(as_mod, "refine_sql_query", side_effect=lambda t, a, o: t.query)
    def test_with_normalize_autofill_passes_quality(
        self, _refine, _expand, mock_rewrite
    ):
        mock_rewrite.return_value = as_mod.RewriteDecideResult(
            rewrite=as_mod.StructuredRewrite(intent_hint="rag", rag_query=""),
            need_rewrite=True,
            confidence=50.0,
            reason="test",
        )
        rag = MagicMock()
        hit = MagicMock(score=0.9, is_parent_context=False)
        rag.search.return_value = ([hit], MagicMock())
        rag.warmup_models.return_value = None
        rag.build_context.return_value = "ctx"
        rag.format_citations.return_value = "cite"

        _, _, trace = as_mod.agentic_search(
            "SKU TJ13204 的销量",
            get_rag_qa=lambda: rag,
            get_sql_vanna=lambda: MagicMock(),
            get_vanna=lambda: MagicMock(),
        )

        case = _FakeCase(
            case_id="pos_normalize",
            question="SKU TJ13204 的销量",
            expected_intent="mixed",
            rag_query_contains=["TJ13204"],
            min_sqs=70,
        )
        v = compute_sqs(trace, case, as_mod)
        assert is_pure_fallback_rag(trace, case.question, "mixed") is False
        assert "TJ13204" in trace.structured_rewrite.rag_query  # type: ignore[union-attr]
        assert v.passed is True
