# -*- coding: utf-8 -*-
"""方案二：证据融合单元测试"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = PROJECT_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

import agentic_search as as_mod  # noqa: E402


class TestFuseEvidence:
    def _rag_result(self, query: str = "rag q") -> as_mod.SubTaskResult:
        task = as_mod.SubTask("rag_1", as_mod.TaskType.RAG, query, query)
        return as_mod.SubTaskResult(task=task, context="rag ctx", citations="rag cite")

    def _sql_result(self, query: str = "sql q") -> as_mod.SubTaskResult:
        task = as_mod.SubTask("sql_1", as_mod.TaskType.SQL, query, query)
        return as_mod.SubTaskResult(
            task=task, context="sql ctx", sql_output="查询结果", citations=""
        )

    def test_fuse_01_rag_only(self):
        ctx, cites = as_mod.fuse_evidence([self._rag_result()])
        assert "[知识库]" in ctx
        assert "[订单库]" not in ctx
        assert "rag cite" in cites

    def test_fuse_02_sql_only(self):
        ctx, cites = as_mod.fuse_evidence([self._sql_result()])
        assert "[订单库]" in ctx
        assert "订单库查询结果" in cites or cites

    def test_fuse_03_mixed(self):
        ctx, cites = as_mod.fuse_evidence([self._rag_result(), self._sql_result()])
        assert "[知识库]" in ctx
        assert "[订单库]" in ctx
        assert "rag ctx" in ctx
        assert "sql ctx" in ctx
