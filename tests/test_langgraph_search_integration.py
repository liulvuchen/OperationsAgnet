# -*- coding: utf-8 -*-
"""方案三 @pytest.mark.integration 全链路 + SQS 质量断言"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = PROJECT_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

import agentic_search as as_mod  # noqa: E402
from langgraph_search_integration_cases import ALL_INTEGRATION_CASES  # noqa: E402
from langgraph_search_quality import (  # noqa: E402
    assert_integration_quality,
    evaluate_l3_behavior,
)


def _llm_available() -> bool:
    return bool(os.getenv("DEV_AGI_API_KEY") and os.getenv("DEV_AGI_URL"))


def _index_available() -> bool:
    cfg = as_mod.load_config().get("rag_qa", {})
    faiss = PROJECT_ROOT / str(cfg.get("faiss_index_path", "data/rag/faiss_index"))
    return faiss.exists()


@pytest.mark.integration
class TestStructuredRewriteIntegration:
    @pytest.mark.parametrize("case", ALL_INTEGRATION_CASES, ids=lambda c: c.case_id)
    def test_langgraph_case(self, case):
        if not _llm_available():
            pytest.skip("缺少 DEV_AGI_API_KEY / DEV_AGI_URL")
        if not _index_available():
            pytest.skip("RAG 索引未 build")

        from tools import get_rag_qa_module, get_sql_vanna_module, get_vanna_instance

        try:
            get_vanna_instance()
        except Exception as exc:
            if case.expected_intent in ("sql", "mixed"):
                pytest.skip(f"MySQL/Vanna 未就绪: {exc}")

        _, output, trace = as_mod.agentic_search(
            case.question,
            get_rag_qa=get_rag_qa_module,
            get_sql_vanna=get_sql_vanna_module,
            get_vanna=get_vanna_instance,
        )

        assert "【Agentic Search 过程】" in output
        assert "结构化改写:" in output

        verdict = assert_integration_quality(trace, case, as_mod)
        l3_issues = evaluate_l3_behavior(trace, case, as_mod)
        assert not l3_issues, f"L3 行为: {'; '.join(l3_issues)}"
        assert verdict.sqs >= case.min_sqs
