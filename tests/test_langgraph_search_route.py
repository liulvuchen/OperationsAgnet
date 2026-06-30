# -*- coding: utf-8 -*-
"""方案二：双轨路由与子任务构建单元测试"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = PROJECT_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

import agentic_search as as_mod  # noqa: E402
from langgraph_search_fixtures import STRUCTURED_MIXED, STRUCTURED_RAG_ONLY, STRUCTURED_SQL_ONLY  # noqa: E402


class TestBuildSubTasksFromStructured:
    def test_route_01_rag_only(self):
        rw = as_mod.parse_structured_rewrite(STRUCTURED_RAG_ONLY, "原题")
        notes: list[str] = []
        tasks = as_mod.build_subtasks_from_structured(
            "原题", as_mod.Intent.RAG, rw, notes
        )
        assert len(tasks) == 1
        assert tasks[0].task_type == as_mod.TaskType.RAG
        assert "胶带胶水" in tasks[0].query

    def test_route_02_sql_only(self):
        rw = as_mod.parse_structured_rewrite(STRUCTURED_SQL_ONLY, "原题")
        notes: list[str] = []
        tasks = as_mod.build_subtasks_from_structured(
            "原题", as_mod.Intent.SQL, rw, notes
        )
        assert len(tasks) == 1
        assert tasks[0].task_type == as_mod.TaskType.SQL
        assert "1902125673135767127" in tasks[0].query

    def test_route_03_mixed_no_decompose(self):
        rw = as_mod.parse_structured_rewrite(STRUCTURED_MIXED, "混合题")
        notes: list[str] = []
        tasks = as_mod.build_subtasks_from_structured(
            "混合题", as_mod.Intent.MIXED, rw, notes
        )
        assert len(tasks) == 2
        assert tasks[0].task_type == as_mod.TaskType.RAG
        assert tasks[1].task_type == as_mod.TaskType.SQL
        assert tasks[0].query != tasks[1].query

    def test_route_05_rag_ignores_sql_query(self):
        rw = as_mod.parse_structured_rewrite(STRUCTURED_MIXED, "原题")
        notes: list[str] = []
        tasks = as_mod.build_subtasks_from_structured(
            "原题", as_mod.Intent.RAG, rw, notes
        )
        assert len(tasks) == 1
        assert tasks[0].task_type == as_mod.TaskType.RAG

    def test_route_fallback_mixed(self):
        fb = as_mod.FallbackRewrite(rewritten_query="混合fallback")
        notes: list[str] = []
        tasks = as_mod.build_subtasks_from_structured(
            "混合fallback", as_mod.Intent.MIXED, fb, notes
        )
        assert len(tasks) == 2
