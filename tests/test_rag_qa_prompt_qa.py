# -*- coding: utf-8 -*-
"""TDD：Prompt 与问答输出（spec §7.3 / §9.2）"""

from __future__ import annotations

from datetime import date
from unittest.mock import patch


class TestBuildRagSystemPrompt:
    """§9.2 system prompt 组装与日期注入"""

    def test_contains_anti_hallucination_and_date_rules(self, rag_qa):
        prompt = rag_qa.build_rag_system_prompt()
        assert "反幻觉约束" in prompt
        assert "日期时间规则" in prompt
        assert "输出格式" in prompt

    def test_current_date_injected_not_placeholder(self, rag_qa):
        prompt = rag_qa.build_rag_system_prompt()
        today = date.today()
        assert str(today.year) in prompt
        assert today.isoformat() in prompt
        assert "{current_date}" not in prompt
        assert "{current_year}" not in prompt

    def test_format_prompt_datetime(self, rag_qa):
        tpl = "今天是{current_date}，年份{current_year}"
        out = rag_qa._format_prompt_datetime(tpl)
        assert "{current_date}" not in out


class TestPrintRetrievalOutput:
    """§7.1.2 控制台检索输出"""

    def test_print_retrieval_trace_and_chunks(self, rag_qa, mini_persistence, capsys):
        trace = rag_qa.RetrievalTrace(
            query="流量",
            store_id="29800447",
            retrieve_k=5,
            top_k=2,
            use_bm25=True,
            use_rerank=True,
            alpha=0.5,
            vec_results=[("cid_flow", 0.9)],
            bm25_results=[],
            merged=[("cid_flow", 0.8, 0.9, 0.0)],
            reranked=[("cid_flow", 0.95)],
            parent_ids=[],
            step_ms={"embedding": 1.0, "faiss": 2.0},
            metadata=mini_persistence["metadata"],
        )
        results = [
            rag_qa.RetrievalResult(
                score=0.95, vector_score=0.9, bm25_score=0.0, hybrid_score=0.8,
                is_parent_context=False, text="流量测试文本", source_file="a.csv",
                row_number=2, heading_path=None, parent_chunk_id=None,
                store_name="店", store_id="29800447", store_city="上海",
                date_range="20260401-20260430", chunk_id="cid_flow",
            )
        ]
        rag_qa.print_retrieval_output("流量", results, trace)
        out = capsys.readouterr().out
        assert "【检索过程】" in out
        assert "【检索切片】" in out
        assert "流量测试文本" in out


class TestAskMocked:
    """§7.3 ask 链路（mock LLM）"""

    def test_ask_empty_results_no_llm(self, rag_qa):
        fake_trace = rag_qa.RetrievalTrace(
            query="q", store_id=None, retrieve_k=5, top_k=1,
            use_bm25=True, use_rerank=True, alpha=0.5,
            vec_results=[], bm25_results=[], merged=[], reranked=[],
            parent_ids=[], step_ms={}, metadata={},
        )
        with patch.object(rag_qa, "search", return_value=([], fake_trace)), \
             patch.object(rag_qa, "ask_llm") as mock_llm:
            answer, results, trace = rag_qa.ask("不存在的问题")
        assert "未找到" in answer
        assert results == []
        mock_llm.assert_not_called()

    def test_ask_calls_llm_with_context(self, rag_qa):
        hit = rag_qa.RetrievalResult(
            score=0.9, vector_score=0.8, bm25_score=0.7, hybrid_score=0.85,
            is_parent_context=False, text="销售额 100", source_file="a.csv",
            row_number=2, heading_path=None, parent_chunk_id=None,
            store_name="店", store_id="29800447", store_city="上海",
            date_range="", chunk_id="c1",
        )
        fake_trace = rag_qa.RetrievalTrace(
            query="q", store_id=None, retrieve_k=5, top_k=1,
            use_bm25=True, use_rerank=True, alpha=0.5,
            vec_results=[], bm25_results=[], merged=[], reranked=[],
            parent_ids=[], step_ms={}, metadata={},
        )
        with patch.object(rag_qa, "search", return_value=([hit], fake_trace)), \
             patch.object(rag_qa, "ask_llm", return_value="答案是100") as mock_llm:
            answer, results, _ = rag_qa.ask("销售额多少", print_retrieval=False)
        assert answer == "答案是100"
        mock_llm.assert_called_once()
        ctx_arg = mock_llm.call_args[0][1]
        assert "销售额 100" in ctx_arg


class TestRunCliStats:
    """§8 CLI stats 子命令"""

    def test_stats_no_index_prints_hint(self, rag_qa, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(rag_qa, "PROJECT_ROOT", tmp_path)
        rag_qa.print_stats()
        out = capsys.readouterr().out
        assert "索引尚未构建" in out or "build" in out
