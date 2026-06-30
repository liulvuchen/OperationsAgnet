# -*- coding: utf-8 -*-
"""方案二：Search Trace 格式单元测试"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = PROJECT_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

import agentic_search as as_mod  # noqa: E402
from langgraph_search_fixtures import STRUCTURED_MIXED  # noqa: E402


class TestFormatSearchTraceV2:
    def test_trace_01_structured_block(self):
        rw = as_mod.parse_structured_rewrite(STRUCTURED_MIXED, "混合题")
        trace = as_mod.SearchTrace(question="混合题", intent="mixed")
        trace.structured_rewrite = rw
        trace.intent_hint = rw.intent_hint
        text = as_mod.format_search_trace(trace)
        assert "结构化改写:" in text
        assert "rag_query:" in text
        assert "sql_query:" in text

    def test_trace_02_override_note(self):
        trace = as_mod.SearchTrace(question="q", intent="sql")
        trace.intent_override_note = "intent_override: rule_wins (sql vs hint rag)"
        text = as_mod.format_search_trace(trace)
        assert "intent_override" in text

    def test_trace_03_header_preserved(self):
        trace = as_mod.SearchTrace(question="q", intent="rag")
        text = as_mod.format_search_trace(trace)
        assert "【Agentic Search 过程】" in text
