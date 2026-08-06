# -*- coding: utf-8 -*-
"""Agentic Search 编排器单元测试（mock RAG/SQL 后端）"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = PROJECT_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

import agentic_search as as_mod  # noqa: E402
from langgraph_search_fixtures import STRUCTURED_MIXED, STRUCTURED_RAG_ONLY  # noqa: E402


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


class TestClassifyIntent:
    def test_rag_keywords(self):
        # 类目命中 data_category=商品 → 双轨 mixed
        assert as_mod.classify_intent("4月胶带胶水类目销售额") == as_mod.Intent.MIXED

    def test_sql_order_no(self):
        q = "查询订单号 1902125673135767127 的退款原因"
        assert as_mod.classify_intent(q) == as_mod.Intent.SQL

    def test_mixed(self):
        q = "4月文具办公销售额和同期退款订单数统计"
        assert as_mod.classify_intent(q) == as_mod.Intent.MIXED


class TestEvaluateRag:
    def test_sufficient_when_score_high(self):
        results = [FakeRetrievalResult(score=0.8, is_parent_context=False)]
        ok, top, count, reason = as_mod.evaluate_rag(results, None, {"rerank_threshold": 0.35})
        assert ok is True
        assert count == 1
        assert reason == ""

    def test_insufficient_when_low_score(self):
        results = [FakeRetrievalResult(score=0.1, is_parent_context=False)]
        ok, _, _, reason = as_mod.evaluate_rag(results, None, {"rerank_threshold": 0.35})
        assert ok is False
        assert "rerank" in reason


class TestEvaluateSql:
    def test_success_output(self):
        out = "执行的 SQL:\nSELECT 1\n\n查询结果:\n| a |\n|---|\n| 1 |"
        assert as_mod.evaluate_sql(out) is True

    def test_fail_markers(self):
        assert as_mod.evaluate_sql("查询无结果。") is False
        assert as_mod.evaluate_sql("无法生成有效 SQL") is False


class TestDecomposeQuestion:
    def test_rag_single_task(self):
        tasks = as_mod.decompose_question("4月曝光人数", as_mod.Intent.RAG)
        assert len(tasks) == 1
        assert tasks[0].task_type == as_mod.TaskType.RAG

    def test_sql_single_task(self):
        tasks = as_mod.decompose_question("统计退款订单", as_mod.Intent.SQL)
        assert len(tasks) == 1
        assert tasks[0].task_type == as_mod.TaskType.SQL

    @patch.object(as_mod, "call_llm")
    def test_mixed_llm_decompose(self, mock_llm):
        mock_llm.return_value = '[{"type":"rag","query":"4月文具销售额"},{"type":"sql","query":"退款订单数"}]'
        tasks = as_mod.decompose_question("混合问题", as_mod.Intent.MIXED)
        assert len(tasks) == 2
        assert tasks[0].task_type == as_mod.TaskType.RAG
        assert tasks[1].task_type == as_mod.TaskType.SQL


class TestAgenticSearchIntegrationMock:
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
    def test_rag_only_flow(self, _rw_sql, _rw_rag, mock_structured):
        mock_structured.return_value = as_mod.RewriteDecideResult(
            rewrite=as_mod.parse_structured_rewrite(
                STRUCTURED_RAG_ONLY, "4月胶带胶水销售额"
            ),
            need_rewrite=True,
            confidence=50.0,
            reason="test",
        )
        rag = self._make_rag_mock()
        _, output, trace = as_mod.agentic_search(
            "4月胶带胶水销售额",
            get_rag_qa=lambda: rag,
            get_sql_vanna=lambda: MagicMock(),
            get_vanna=lambda: MagicMock(),
        )
        assert trace.intent == "rag"
        assert "【Agentic Search 过程】" in output
        assert "ctx" in output
        rag.search.assert_called()

    @patch.object(as_mod, "rewrite_decide_query")
    @patch.object(as_mod, "expand_rag_query", side_effect=lambda t, a, r, k="": t.query)
    @patch.object(as_mod, "refine_sql_query", side_effect=lambda t, a, o: t.query)
    def test_mixed_parallel_flow(self, _rw_sql, _rw_rag, mock_structured):
        mock_structured.return_value = as_mod.RewriteDecideResult(
            rewrite=as_mod.parse_structured_rewrite(STRUCTURED_MIXED, "混合问题"),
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


class TestAgenticFlashModelRouting:
    def test_flash_profiles_use_agentic_llm_model(self):
        assert as_mod.get_agentic_llm_model() == "qwen3.5-35b-a3b"
        assert as_mod.resolve_llm_model_for_profile("agentic_classify") == "qwen3.5-35b-a3b"
        assert as_mod.resolve_llm_model_for_profile("agentic_rewrite") == "qwen3.5-35b-a3b"
        assert as_mod.resolve_llm_model_for_profile("guard_classify") == "qwen3.5-35b-a3b"

    def test_non_flash_profile_keeps_plus(self):
        assert as_mod.resolve_llm_model_for_profile("rag_answer") == "qwen3.7-plus"


class TestRewriteLlmConstraints:
    """方案 A：rewrite 路径 max_tokens / enable_thinking（对齐 SQL）"""

    def test_rewrite_max_tokens_from_config(self):
        assert as_mod.get_rewrite_max_tokens() == 512

    def test_rewrite_enable_thinking_default_false(self):
        assert as_mod.get_rewrite_enable_thinking() is False

    def test_build_rewrite_llm_create_kwargs(self):
        kwargs = as_mod.build_rewrite_llm_create_kwargs()
        assert kwargs["max_tokens"] == 512
        assert kwargs["extra_body"]["enable_thinking"] is False


class TestNormalizeSqlQueryGuard:
    def test_reject_raw_sql_query(self):
        q = "查询订单号 1902125673135767127 的商品名称、实付销售额、退款原因和问题描述"
        rw = as_mod.StructuredRewrite(
            intent_hint="sql",
            rag_query="",
            sql_query=(
                "SELECT order_id, sku_name FROM orders "
                "WHERE order_id = '1902125673135767127'"
            ),
            keywords=[],
            time_range=None,
            entities=as_mod.Entities(order_no="1902125673135767127"),
        )
        out, notes = as_mod.normalize_structured_rewrite(q, rw, as_mod.Intent.SQL)
        assert isinstance(out, as_mod.StructuredRewrite)
        assert out.sql_query == q
        assert "sql_query_sanitized:reject_raw_sql" in notes

    def test_order_no_primary_forces_raw_question(self):
        q = "查询订单号 1902125673135767127 的退款原因"
        rw = as_mod.StructuredRewrite(
            intent_hint="rag",
            rag_query="退款",
            sql_query="退款原因",
            keywords=[],
            time_range=None,
            entities=as_mod.Entities(order_no="1902125673135767127"),
        )
        out, notes = as_mod.normalize_structured_rewrite(q, rw, as_mod.Intent.SQL)
        assert isinstance(out, as_mod.StructuredRewrite)
        assert out.sql_query == q
        assert "sql_query_autofill:order_no_primary_force" in notes


class TestFlashRewriteRiskAudit:
    def test_order_no_missing(self):
        q = "查询订单号 1902125673135767127 的退款"
        rw = as_mod.parse_structured_rewrite(
            '{"intent_hint":"sql","rag_query":"","sql_query":"退款原因",'
            '"keywords":[],"time_range":null,'
            '"entities":{"order_no":"","sku":"","barcode":""}}',
            q,
        )
        notes = as_mod.audit_structured_rewrite_risks(q, rw)
        assert any(n.startswith("order_no_missing:") for n in notes)

    def test_rag_sql_identical(self):
        q = "4月销售额和退款"
        rw = as_mod.parse_structured_rewrite(
            '{"intent_hint":"mixed","rag_query":"同一句","sql_query":"同一句",'
            '"keywords":[],"time_range":null,'
            '"entities":{"order_no":"","sku":"","barcode":""}}',
            q,
        )
        notes = as_mod.audit_structured_rewrite_risks(q, rw)
        assert "rag_sql_query_identical" in notes

    def test_order_but_hint_rag(self):
        q = "订单号 1902125673135767127 退款原因"
        rw = as_mod.parse_structured_rewrite(
            '{"intent_hint":"rag","rag_query":"退款","sql_query":"",'
            '"keywords":[],"time_range":null,'
            '"entities":{"order_no":"1902125673135767127","sku":"","barcode":""}}',
            q,
        )
        notes = as_mod.audit_structured_rewrite_risks(q, rw)
        assert "mixed_risk:order_but_hint_rag" in notes


_SAMPLE_CATEGORY_CONTEXT = """
===父块上下文（来源: 美团/商品数据/商品分类销售/x.md, 标题: 一级类目:文具办公）===
# 一级类目：文具办公
（父块汇总忽略）

===参考片段 1（门店: 鲸条甄选超市（大居店）, 来源: x.md, 行号/标题: 一级类目:文具办公 > 二级类目:胶带胶水, Rerank: 0.912）===
# 一级类目：文具办公
## 二级类目：胶带胶水
| 指标 | 值 |
|------|-----|
| 原价销售额（元） | 459.46 |
| 实际销售额（元） | 330.24 |
| 实际销售额占比(%) | 0.3 |
| 总销量 | 53 |
| 总销量占比 | 0.18 |

===参考片段 2（门店: 鲸条甄选超市（大居店）, 来源: x.md, 行号/标题: 一级类目:文具办公 > 二级类目:办公用品, Rerank: 0.897）===
# 一级类目：文具办公
## 二级类目：办公用品
| 指标 | 值 |
|------|-----|
| 原价销售额（元） | 754.83 |
| 实际销售额（元） | 519.07 |
| 实际销售额占比(%) | 0.47 |
| 总销量 | 114 |

===参考片段 3（门店: 鲸条甄选超市（大居店）, 来源: x.md, 行号/标题: 一级类目:文具办公 > 二级类目:学习用品, Rerank: 0.894）===
# 一级类目：文具办公
## 二级类目：学习用品
| 指标 | 值 |
|------|-----|
| 实际销售额（元） | 248.86 |
| 实际销售额占比(%) | 0.22 |
| 总销量 | 46 |

===参考片段 4（门店: 鲸条甄选超市（大居店）, 来源: x.md, 行号/标题: 一级类目:文具办公 > 二级类目:绘画书法, Rerank: 0.877）===
# 一级类目：文具办公
## 二级类目：绘画书法
| 指标 | 值 |
|------|-----|
| 原价销售额（元） | 15.74 |
| 实际销售额（元） | 13.24 |
| 实际销售额占比(%) | 0.01 |
| 总销量 | 2 |
"""


class TestProgrammaticEvidenceTable:
    """finalize 程序化汇总表：类目→指标抽表"""

    def test_extract_four_categories(self):
        rows = as_mod.extract_category_metric_rows(_SAMPLE_CATEGORY_CONTEXT)
        assert [r["category"] for r in rows] == [
            "胶带胶水",
            "办公用品",
            "学习用品",
            "绘画书法",
        ]
        by = {r["category"]: r for r in rows}
        assert by["胶带胶水"]["sales"] == "330.24"
        assert by["胶带胶水"]["qty"] == "53"
        assert by["胶带胶水"]["share"] == "0.3"
        assert by["办公用品"]["sales"] == "519.07"
        assert by["办公用品"]["qty"] == "114"
        assert by["办公用品"]["share"] == "0.47"
        assert by["学习用品"]["sales"] == "248.86"
        assert by["绘画书法"]["sales"] == "13.24"
        assert by["绘画书法"]["qty"] == "2"

    def test_inject_html_table_prefix(self):
        out = as_mod.inject_programmatic_evidence_table(_SAMPLE_CATEGORY_CONTEXT)
        assert out.startswith("【程序化汇总表】")
        assert "<table>" in out
        assert "<td>胶带胶水</td><td>330.24</td><td>53</td><td>0.3</td>" in out
        assert "<td>办公用品</td><td>519.07</td><td>114</td><td>0.47</td>" in out
        assert out.count("<tr>") == 5  # header + 4 rows
        # 幂等：再次注入不重复
        out2 = as_mod.inject_programmatic_evidence_table(out)
        assert out2.count("【程序化汇总表】") == 1

    def test_no_inject_without_fragments(self):
        raw = "未检索到有效证据。"
        assert as_mod.inject_programmatic_evidence_table(raw) == raw


class TestCompactRagSearchQuery:
    """方案4：元数据已过滤时压缩 RAG 检索问句"""

    def test_strip_time_and_path_noise(self):
        q = (
            "胶带胶水类目 2026年4月 销售额 销量 订单量 日均数据 日数据 "
            "商品数据 商品分类销售 202604 20260401-20260430"
        )
        out = as_mod.compact_rag_search_query(
            q,
            data_category="商品",
            data_domain="商品分类销售",
            time_start="2026-04-01",
            time_end="2026-04-30",
        )
        assert "胶带胶水" in out
        assert "销售额" in out
        assert "商品分类销售" not in out
        assert "20260401" not in out
        assert "日数据" not in out
        assert len(out) < len(q)

    def test_keep_original_when_too_short(self):
        q = "2026年4月"
        out = as_mod.compact_rag_search_query(
            q, time_start="2026-04-01", time_end="2026-04-30"
        )
        assert out == q
