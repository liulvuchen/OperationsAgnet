# -*- coding: utf-8 -*-
"""prompt_runtime 压缩 profile 与红线 substring 单测"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = PROJECT_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

from nanobot_config import build_system_prompt  # noqa: E402
from prompt_runtime import (  # noqa: E402
    PROFILE_CLASSIFY,
    PROFILE_MAIN_TOOL_LOOP,
    PROFILE_MAIN_TURN1,
    PROFILE_RAG,
    PROFILE_REWRITE,
    PROFILE_SQL,
    REDLINE_SUBSTRINGS,
    apply_prompt_runtime_to_runner,
    assert_redlines,
    compress_system_text,
    is_enabled,
    pick_prompt_block,
    resolve_main_agent_profile,
)


class TestPromptRuntimeProfiles:
    def test_enabled_default_true(self):
        assert is_enabled() is True

    def test_classify_compact_block(self):
        text = pick_prompt_block("agentic_search", "classify_prompt", compact=True)
        assert "rag" in text
        assert "mixed" in text

    def test_rewrite_compact_has_json_fields(self):
        text = pick_prompt_block("agentic_search", "rewrite_structured_prompt", compact=True)
        for needle in REDLINE_SUBSTRINGS[PROFILE_REWRITE]:
            assert needle in text

    def test_main_agent_turn1_redlines(self):
        text = build_system_prompt("tool_loop")
        compressed = compress_system_text(text, PROFILE_MAIN_TURN1)
        missing = assert_redlines(compressed, PROFILE_MAIN_TURN1)
        assert missing == [], f"missing redlines: {missing}"

    def test_main_agent_tool_loop_omits_step5(self):
        text = build_system_prompt("tool_loop")
        assert "Step 5" not in text
        assert "agentic_search" in text
        missing = assert_redlines(text, PROFILE_MAIN_TOOL_LOOP)
        assert missing == [], f"missing redlines: {missing}"

    def test_rag_compact_redlines(self):
        sys.path.insert(0, str(PROJECT_ROOT))
        from data.rag.rag_qa import build_rag_system_prompt

        text = build_rag_system_prompt(compact=True)
        compressed = compress_system_text(text, PROFILE_RAG)
        missing = assert_redlines(compressed, PROFILE_RAG)
        assert missing == [], f"missing redlines: {missing}"

    def test_sql_compact_redlines(self):
        sys.path.insert(0, str(PROJECT_ROOT))
        from data.sql.sql_vanna import build_sql_system_prompt

        text = build_sql_system_prompt(compact=True)
        compressed = compress_system_text(text, PROFILE_SQL)
        missing = assert_redlines(compressed, PROFILE_SQL)
        assert missing == [], f"missing redlines: {missing}"

    def test_prompt_yaml_line_reduction(self):
        lines = len((PROJECT_ROOT / "prompt.yaml").read_text(encoding="utf-8").splitlines())
        assert lines <= 400, f"prompt.yaml still {lines} lines, expected <=400 after dedup"

    def test_no_hardcoded_store_id_in_prompt_yaml(self):
        text = (PROJECT_ROOT / "prompt.yaml").read_text(encoding="utf-8")
        assert "29800447" not in text

    def test_cot_four_steps(self):
        with (PROJECT_ROOT / "prompt.yaml").open(encoding="utf-8") as f:
            data = yaml.safe_load(f)
        cot = data.get("operations_agent", {}).get("cot_protocol", "")
        assert "Step 1" in cot and "Step 4" in cot
        assert "Step 5" not in cot
        assert "Step 8" not in cot

    def test_resolve_main_agent_profile(self):
        assert resolve_main_agent_profile(0) == PROFILE_MAIN_TURN1
        assert resolve_main_agent_profile(1) == PROFILE_MAIN_TOOL_LOOP
        assert resolve_main_agent_profile(3) == PROFILE_MAIN_TOOL_LOOP

    def test_runner_prompt_runtime_patch(self):
        from nanobot.agent.runner import AgentRunner

        apply_prompt_runtime_to_runner()
        assert getattr(AgentRunner, "_prompt_runtime_patched", False) is True

    def test_soul_md_uses_tool_loop_variant(self):
        from nanobot_config import prepare_nanobot_runtime, build_system_prompt

        prepare_nanobot_runtime()
        soul = (PROJECT_ROOT / "agent" / "nanobot_workspace" / "SOUL.md").read_text(
            encoding="utf-8"
        )
        expected = build_system_prompt("tool_loop")
        assert soul.strip() == expected.strip()
        assert "Step 5" not in soul
        assert "温暖事务风" in soul
