# -*- coding: utf-8 -*-
"""死循环检测器单元测试"""

from __future__ import annotations

import pytest

from agent.dead_loop_detector import (
    DeadLoopDetector,
    DeadLoopDetectorHook,
    action_similarity,
    action_signature,
    begin_agentic_search_turn_fence,
    begin_external_fetch_turn_fence,
    check_agentic_search_turn_fence,
    check_external_fetch_turn_fence,
    check_pure_weather_forbidden_tool,
    end_agentic_search_turn_fence,
    end_external_fetch_turn_fence,
    result_signature,
    set_pure_weather_turn,
)


class _FakeCall:
    def __init__(self, name: str, arguments: dict) -> None:
        self.name = name
        self.arguments = arguments


class TestActionSimilarity:
    def test_identical_actions_high_similarity(self):
        a = action_signature([_FakeCall("agentic_search", {"question": "4月销售额"})])
        b = action_signature([_FakeCall("agentic_search", {"question": "4月销售额"})])
        assert action_similarity(a, b) == 1.0

    def test_question_and_query_keys_normalize_equal(self):
        a = action_signature(
            [_FakeCall("agentic_search", {"question": "4月胶带胶水类目的销售额是多少？"})]
        )
        b = action_signature(
            [_FakeCall("agentic_search", {"query": "4月胶带胶水类目的销售额是多少？"})]
        )
        assert a == b
        assert action_similarity(a, b) == 1.0

    def test_whitespace_normalized_for_agentic_search(self):
        a = action_signature([_FakeCall("agentic_search", {"question": "4月  销售额"})])
        b = action_signature([_FakeCall("agentic_search", {"query": "4月 销售额"})])
        assert a == b

    def test_different_actions_low_similarity(self):
        a = action_signature([_FakeCall("agentic_search", {"question": "4月销售额"})])
        b = action_signature([_FakeCall("read_file", {"path": "/tmp/x"})])
        assert action_similarity(a, b) < 0.5


class TestResultSignatureCollapse:
    def test_fence_messages_collapse_equal(self):
        a = result_signature(["【系统护栏】本轮已执行过相似 agentic_search，请基于已有结果作答"])
        b = result_signature(["【系统护栏】禁止再次调用 agentic_search"])
        assert a == b

    def test_error_messages_collapse_equal(self):
        a = result_signature(["错误：连接超时"])
        b = result_signature(["错误：后端不可用"])
        assert a == b


class TestDeadLoopDetector:
    def test_not_stuck_with_insufficient_history(self):
        det = DeadLoopDetector(window=3, similarity_threshold=0.85)
        assert det.is_stuck() is False

    def test_stuck_on_repeated_similar_actions_same_result(self):
        det = DeadLoopDetector(window=3, similarity_threshold=0.85)
        sig = action_signature([_FakeCall("agentic_search", {"question": "6月订单"})])
        res = result_signature(["无数据"])
        for _ in range(3):
            det.record(sig, res)
        assert det.is_stuck() is True

    def test_not_stuck_when_results_differ(self):
        det = DeadLoopDetector(window=3, similarity_threshold=0.85)
        sig = action_signature([_FakeCall("agentic_search", {"question": "6月订单"})])
        det.record(sig, result_signature(["结果A"]))
        det.record(sig, result_signature(["结果B"]))
        det.record(sig, result_signature(["结果C"]))
        assert det.is_stuck() is False

    def test_pending_action_triggers_stuck(self):
        det = DeadLoopDetector(window=3, similarity_threshold=0.85)
        sig = action_signature([_FakeCall("agentic_search", {"question": "6月订单"})])
        res = result_signature(["相同"])
        det.record(sig, res)
        det.record(sig, res)
        det.record(sig, res)
        pending = action_signature([_FakeCall("agentic_search", {"question": "6月 订单"})])
        assert det.is_stuck(pending_action=pending) is True

    def test_reset_clears_state(self):
        det = DeadLoopDetector(window=3)
        sig = action_signature([_FakeCall("t", {"q": "1"})])
        det.record(sig, result_signature(["x"]))
        det.warned = True
        det.reset()
        assert det.is_stuck() is False
        assert det.warned is False


class TestDeadLoopDetectorHook:
    def test_before_run_resets_detector(self):
        import asyncio

        hook = DeadLoopDetectorHook(enabled=True, window=3)
        sig = action_signature([_FakeCall("agentic_search", {"question": "6月订单"})])
        res = result_signature(["相同"])
        for _ in range(3):
            hook.detector.record(sig, res)
        assert hook.detector.is_stuck() is True

        from nanobot.agent.hook import AgentRunHookContext

        asyncio.run(hook.before_run(AgentRunHookContext(messages=[])))
        assert hook.detector.is_stuck() is False

    def test_max_iterations_raises_abort(self):
        import asyncio

        from agent.dead_loop_detector import DeadLoopAbort

        hook = DeadLoopDetectorHook(enabled=True, max_iterations=3, window=3)

        class _Ctx:
            iteration = 3
            session_key = "test"
            messages = []
            tool_calls = []
            tool_results = []

        with pytest.raises(DeadLoopAbort):
            asyncio.run(hook.before_iteration(_Ctx()))  # type: ignore[arg-type]


class TestAgenticSearchTurnFence:
    def test_second_similar_call_blocked(self):
        begin_agentic_search_turn_fence()
        try:
            assert (
                check_agentic_search_turn_fence(
                    "查询订单号 1902125673135767127 的商品名称",
                    similarity_threshold=0.85,
                )
                is None
            )
            blocked = check_agentic_search_turn_fence(
                "查询订单号1902125673135767127对应的商品信息",
                similarity_threshold=0.85,
            )
            assert blocked is not None
            assert "禁止再次调用" in blocked or "系统护栏" in blocked
        finally:
            end_agentic_search_turn_fence()

    def test_disabled_when_fence_not_begun(self):
        end_agentic_search_turn_fence()
        assert check_agentic_search_turn_fence("任意问题") is None


class TestOpsEvidenceBypassFence:
    """agentic_search 有效证据后禁止 find_files / 读美团报表绕路"""

    def test_note_marks_ready_and_prefixes(self):
        begin_agentic_search_turn_fence()
        try:
            from agent.dead_loop_detector import (
                is_ops_evidence_ready,
                note_ops_evidence_from_tool_output,
            )

            raw = (
                "【Agentic Search 过程】intent=mixed\n"
                "===参考片段===\n"
                "日期: 2026-05-01 | 门店流量明细 曝光人数 100\n" * 5
            )
            out = note_ops_evidence_from_tool_output(raw)
            assert out.startswith("【检索充分】")
            assert is_ops_evidence_ready() is True
        finally:
            end_agentic_search_turn_fence()

    def test_find_files_blocked_when_ready(self):
        begin_agentic_search_turn_fence()
        try:
            from agent.dead_loop_detector import (
                check_ops_evidence_bypass_tool,
                mark_ops_evidence_ready,
            )

            assert check_ops_evidence_bypass_tool("find_files", {"query": "流量"}) is None
            mark_ops_evidence_ready()
            blocked = check_ops_evidence_bypass_tool(
                "find_files", {"query": "流量明细数据_分天_", "type": "csv"}
            )
            assert blocked is not None
            assert "护栏" in blocked or "证据" in blocked
        finally:
            end_agentic_search_turn_fence()

    def test_read_meituan_blocked_weather_allowed(self):
        begin_agentic_search_turn_fence()
        try:
            from agent.dead_loop_detector import (
                check_ops_evidence_bypass_tool,
                mark_ops_evidence_ready,
            )

            mark_ops_evidence_ready()
            blocked = check_ops_evidence_bypass_tool(
                "read_file",
                {
                    "path": "美团/流量数据/门店流量明细/流量明细数据_分天_x.csv",
                },
            )
            assert blocked is not None
            assert (
                check_ops_evidence_bypass_tool(
                    "read_file", {"path": "skills/weather/SKILL.md"}
                )
                is None
            )
        finally:
            end_agentic_search_turn_fence()

    def test_empty_evidence_does_not_block(self):
        begin_agentic_search_turn_fence()
        try:
            from agent.dead_loop_detector import (
                check_ops_evidence_bypass_tool,
                note_ops_evidence_from_tool_output,
            )

            note_ops_evidence_from_tool_output("未检索到有效证据。")
            assert (
                check_ops_evidence_bypass_tool("find_files", {"query": "流量"}) is None
            )
        finally:
            end_agentic_search_turn_fence()


class TestWeatherAndExternalFetchFence:
    def test_pure_weather_blocks_web_fetch(self):
        set_pure_weather_turn(True)
        try:
            blocked = check_pure_weather_forbidden_tool("web_fetch", {"url": "https://wttr.in/Shanghai"})
            assert blocked is not None
            assert "weather" in blocked.lower() or "护栏" in blocked
            assert check_pure_weather_forbidden_tool("exec", {"command": 'curl -s "wttr.in/Shanghai?format=3"'}) is None
        finally:
            set_pure_weather_turn(False)

    def test_external_fetch_second_same_url_blocked(self):
        begin_external_fetch_turn_fence()
        try:
            assert (
                check_external_fetch_turn_fence(
                    "web_fetch",
                    {"url": "https://wttr.in/Shanghai?format=j1"},
                )
                is None
            )
            blocked = check_external_fetch_turn_fence(
                "web_fetch",
                {"url": "https://wttr.in/Shanghai?format=j1"},
            )
            assert blocked is not None
            assert "护栏" in blocked or "禁止" in blocked
        finally:
            end_external_fetch_turn_fence()

    def test_exec_same_wttr_url_blocked(self):
        begin_external_fetch_turn_fence()
        try:
            cmd = 'curl -s "wttr.in/Shanghai?format=%l:+%c+%t+%h+%w"'
            assert check_external_fetch_turn_fence("exec", {"command": cmd}) is None
            assert check_external_fetch_turn_fence("exec", {"command": cmd}) is not None
        finally:
            end_external_fetch_turn_fence()
