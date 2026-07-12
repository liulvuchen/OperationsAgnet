# -*- coding: utf-8 -*-
"""死循环检测器单元测试"""

from __future__ import annotations

import pytest

from agent.dead_loop_detector import (
    DeadLoopDetector,
    action_similarity,
    action_signature,
    result_signature,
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

    def test_different_actions_low_similarity(self):
        a = action_signature([_FakeCall("agentic_search", {"question": "4月销售额"})])
        b = action_signature([_FakeCall("read_file", {"path": "/tmp/x"})])
        assert action_similarity(a, b) < 0.5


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
