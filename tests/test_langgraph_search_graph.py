# -*- coding: utf-8 -*-
"""方案二：LangGraph 整图与端到端 mock 测试"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = PROJECT_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

import agentic_search as as_mod  # noqa: E402
from langgraph_search_fixtures import (  # noqa: E402
    STRUCTURED_MIXED,
    STRUCTURED_RAG_ONLY,
    STRUCTURED_SQL_ONLY,
)


@dataclass
class FakeRetrievalResult:
    score: float
    is_parent_context: bool = False
    text: str = "片段"
    source_file: str = "美团/商品数据/商品销售/a.csv"
    row_number: int = 2
    heading_path: str | None = None
    parent_chunk_id: str | None = None
    store_name: str = "鲸条甄选超市（大居店）"
    store_id: str = "29800447"
    store_city: str = "上海"
    date_range: str = "20260401-20260430"
    chunk_id: str = "abc"
    vector_score: float = 0.5
    bm25_score: float = 0.3
    hybrid_score: float = 0.4


class TestLangGraphFlow:
    def _make_rag_mock(self):
        rag = MagicMock()
        hit = FakeRetrievalResult(score=0.9, is_parent_context=False)
        rag.search.return_value = ([hit], MagicMock())
        rag.build_context.return_value = "ctx"
        rag.format_citations.return_value = "cite"
        rag.warmup_models.return_value = None
        return rag

    def _make_sql_mock(self):
        sql = MagicMock()
        sql.query_database.return_value = (
            "执行的 SQL:\nSELECT 1\n\n查询结果:\n| n |\n|---|\n| 1 |"
        )
        return sql

    @patch.object(as_mod, "rewrite_decide_query")
    @patch.object(as_mod, "expand_rag_query", side_effect=lambda t, a, r, k="": t.query)
    @patch.object(as_mod, "refine_sql_query", side_effect=lambda t, a, o: t.query)
    def test_graph_01_rag_flow(self, _refine, _expand, mock_rewrite):
        mock_rewrite.return_value = as_mod.RewriteDecideResult(
            rewrite=as_mod.parse_structured_rewrite(
                STRUCTURED_RAG_ONLY, "4月胶带胶水销售额"
            ),
            need_rewrite=True,
            confidence=50.0,
            reason="test",
        )
        rag = self._make_rag_mock()
        _, output, trace = as_mod.agentic_search(
            "4月胶带胶水类目销售额",
            get_rag_qa=lambda: rag,
            get_sql_vanna=lambda: MagicMock(),
            get_vanna=lambda: MagicMock(),
        )
        assert trace.intent == "mixed"
        assert "【Agentic Search 过程】" in output
        assert "结构化改写:" in output
        assert len(trace.trace_steps) >= 6
        rag.search.assert_called()
        assert any(t.task_type == as_mod.TaskType.RAG for t in trace.sub_tasks)
        assert any(t.task_type == as_mod.TaskType.SQL for t in trace.sub_tasks)

    @patch.object(as_mod, "rewrite_decide_query")
    @patch.object(as_mod, "expand_rag_query", side_effect=lambda t, a, r, k="": t.query)
    @patch.object(as_mod, "refine_sql_query", side_effect=lambda t, a, o: t.query)
    def test_graph_02_mixed_parallel(self, _refine, _expand, mock_rewrite):
        mock_rewrite.return_value = as_mod.RewriteDecideResult(
            rewrite=as_mod.parse_structured_rewrite(STRUCTURED_MIXED, "混合"),
            need_rewrite=True,
            confidence=50.0,
            reason="test",
        )
        rag = self._make_rag_mock()
        sql = self._make_sql_mock()
        vn = MagicMock()

        _, output, trace = as_mod.agentic_search(
            "4月文具办公销售额和同期退款订单数",
            get_rag_qa=lambda: rag,
            get_sql_vanna=lambda: sql,
            get_vanna=lambda: vn,
        )

        assert trace.intent == "mixed"
        assert len(trace.sub_results) == 2
        assert "知识库" in output
        assert "订单库" in output
        sql.query_database.assert_called_once()
        rw = trace.structured_rewrite
        assert isinstance(rw, as_mod.StructuredRewrite)
        assert rw.rag_query != rw.sql_query

    @patch.object(as_mod, "rewrite_decide_query")
    @patch.object(as_mod, "expand_rag_query", side_effect=lambda t, a, r, k="": t.query)
    @patch.object(as_mod, "refine_sql_query", side_effect=lambda t, a, o: t.query)
    def test_graph_03_json_fallback(self, _refine, _expand, mock_rewrite):
        mock_rewrite.return_value = as_mod.RewriteDecideResult(
            rewrite=as_mod.FallbackRewrite(rewritten_query="fallback q"),
            need_rewrite=True,
            confidence=0.0,
            reason="test_fallback",
        )
        rag = self._make_rag_mock()
        _, output, trace = as_mod.agentic_search(
            "4月曝光人数",
            get_rag_qa=lambda: rag,
            get_sql_vanna=lambda: MagicMock(),
            get_vanna=lambda: MagicMock(),
        )
        assert "fallback: true" in output
        assert trace.structured_rewrite is not None

    @patch.object(as_mod, "rewrite_decide_query")
    def test_graph_05_empty_question(self, mock_rewrite):
        mock_rewrite.return_value = as_mod.RewriteDecideResult(
            rewrite=as_mod.FallbackRewrite(rewritten_query=""),
            need_rewrite=True,
            confidence=0.0,
            reason="test",
        )
        _, output, trace = as_mod.agentic_search(
            "   ",
            get_rag_qa=lambda: MagicMock(),
            get_sql_vanna=lambda: MagicMock(),
            get_vanna=lambda: MagicMock(),
        )
        assert "问题为空" in trace.notes or "未检索" in output

    @patch.object(as_mod, "rewrite_decide_query")
    @patch.object(as_mod, "expand_rag_query", side_effect=lambda t, a, r, k="": t.query)
    @patch.object(as_mod, "refine_sql_query", side_effect=lambda t, a, o: t.query)
    def test_graph_sql_only(self, _refine, _expand, mock_rewrite):
        mock_rewrite.return_value = as_mod.RewriteDecideResult(
            rewrite=as_mod.parse_structured_rewrite(STRUCTURED_SQL_ONLY, "订单"),
            need_rewrite=True,
            confidence=50.0,
            reason="test",
        )
        sql = self._make_sql_mock()
        rag = self._make_rag_mock()
        _, _, trace = as_mod.agentic_search(
            "查询订单号 1902125673135767127 的退款原因",
            get_rag_qa=lambda: rag,
            get_sql_vanna=lambda: sql,
            get_vanna=lambda: MagicMock(),
        )
        assert trace.intent == "sql"
        rag.search.assert_not_called()
        sql.query_database.assert_called_once()

    def test_build_graph_compiles(self):
        graph = as_mod.build_langgraph_search_graph()
        assert graph is not None

    def test_langgraph_invoke_no_langchain_callback_handler(self, monkeypatch):
        """LangGraph 禁止 LangChain CallbackHandler（worker 线程会阻塞）"""
        from nanobot_config import langgraph_invoke_context

        captured: dict[str, Any] = {}

        def _fake_invoke(_initial, config=None):
            captured["config"] = config or {}
            return {
                "trace": as_mod.SearchTrace(question="test", intent="rag"),
                "tool_output": "ok",
                "context": "",
            }

        graph = MagicMock()
        graph.invoke.side_effect = _fake_invoke
        monkeypatch.setattr(as_mod, "build_langgraph_search_graph", lambda: graph)
        monkeypatch.setattr(
            as_mod,
            "structured_rewrite_query",
            lambda _q: as_mod.FallbackRewrite(rewritten_query="test"),
        )

        as_mod.run_langgraph_search(
            "test",
            rag_qa=MagicMock(),
            sql_vanna=MagicMock(),
            vn=MagicMock(),
            cfg=as_mod.get_agentic_search_config(),
        )
        config = captured.get("config") or {}
        assert not config.get("callbacks")

    def test_capture_langfuse_trace_context_disabled(self):
        from nanobot_config import capture_langfuse_trace_context

        assert capture_langfuse_trace_context() is None
