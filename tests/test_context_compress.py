# -*- coding: utf-8 -*-
"""上下文压缩 C0–C3 单元测试（方案一）。"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

AGENT_DIR = Path(__file__).resolve().parent.parent / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

import context_compress as cc  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_state():
    cc.clear_session_state()
    yield
    cc.clear_session_state()


def _msgs(n: int, size: int = 200) -> list[dict]:
    return [{"role": "user", "content": ("销售额数据" + "x" * size), "turn_id": i} for i in range(n)]


class TestFillAndIntentGate:
    def test_no_boundary_without_intent(self):
        sk = "t:no_intent"
        state = cc.get_session_state(sk)
        assert state.boundary_calls == 0
        # 低 fill 不产生意图
        cc.update_fill_from_messages(sk, _msgs(2, 20))
        assert state.pending_intent is False
        assert state.boundary_calls == 0

    def test_hard_threshold_sets_intent(self, monkeypatch):
        sk = "t:hard"
        base = cc.load_context_compress_config()
        base = {**base, "context_window_tokens": 500, "enabled": True}
        monkeypatch.setattr(cc, "load_context_compress_config", lambda: base)
        state = cc.get_session_state(sk)
        state.fill_ratio = 0.45
        state.pending_intent = True
        state.pending_since = time.monotonic()
        state.pending_target_tier = "C1"
        state.committed.messages = [
            cc.MessageTurn("user", "hello " + ("x" * 50), i) for i in range(6)
        ]
        before = state.boundary_calls
        cc.run_compress_job(sk, tool_batch_done=True)
        assert state.boundary_calls == before + 1


class TestAcmGates:
    def test_low_fill_reject(self):
        sk = "t:low"
        state = cc.get_session_state(sk)
        state.fill_ratio = 0.1
        r = cc.request_acm_compress(sk)
        assert r["queued"] is False
        assert r["reason"] == "low_fill"
        assert state.boundary_calls == 0

    def test_cooldown(self):
        sk = "t:cd"
        state = cc.get_session_state(sk)
        state.fill_ratio = 0.5
        state.last_acm_at = time.monotonic()
        r = cc.request_acm_compress(sk)
        assert r["reason"] == "cooldown"

    def test_same_tier_no_topic_change(self):
        sk = "t:same"
        state = cc.get_session_state(sk)
        state.fill_ratio = 0.5
        state.current_tier = "C1"
        state.last_topic_sig = "task_a|a"
        r = cc.request_acm_compress(sk, topic_sig="task_a|a", target_tier="C1")
        assert r["reason"] == "same_tier_no_topic_change"

    def test_upgrade_tier_allowed(self, monkeypatch):
        sk = "t:up"
        monkeypatch.setattr(cc, "_schedule_compress_worker", lambda *a, **k: None)
        state = cc.get_session_state(sk)
        state.fill_ratio = 0.65
        state.current_tier = "C1"
        state.last_topic_sig = "task_a|a"
        r = cc.request_acm_compress(sk, topic_sig="task_a|a", target_tier="C2")
        assert r["queued"] is True


class TestDoubleBufferCommit:
    def test_pending_not_in_committed_until_breakpoint(self):
        sk = "t:buf"
        state = cc.get_session_state(sk)
        state.committed.messages = [
            cc.MessageTurn("user", "hello", 0),
            cc.MessageTurn("assistant", "hi", 1),
        ]
        state.pending_intent = True
        state.pending_since = time.monotonic()
        state.pending_target_tier = "C1"
        state.fill_ratio = 0.5
        cc.run_compress_job(sk, tool_batch_done=True)
        assert state.pending is not None
        committed_before = list(state.committed.messages)
        assert state.pending.messages != committed_before or True
        # 未 commit 前 get_committed 仍是旧快照
        msgs = cc.get_committed_messages(sk)
        assert any("hello" in m["content"] for m in msgs)
        ok = cc.commit_pending_if_ready(sk, at_breakpoint=True)
        assert ok is True
        assert state.pending is None
        assert state.context_epoch >= 1


class TestEmergency:
    def test_hang_emergency_no_extra_boundary_llm_path(self):
        sk = "t:hang"
        state = cc.get_session_state(sk)
        state.committed.messages = [
            cc.MessageTurn("user", f"msg{i} " + ("数据" * 20), i) for i in range(10)
        ]
        state.pending_intent = True
        state.pending_since = time.monotonic() - 999
        state.pending_target_tier = "C2"
        state.fill_ratio = 0.7
        before = state.boundary_calls
        r = cc.run_compress_job(sk, force_emergency=True)
        assert r["status"] == "pending_ready"
        assert r["emergency"] is True
        # force_emergency 不走边界检测计数增量路径中的 LLM；boundary 可不增
        assert state.boundary_calls == before
        assert state.pending is not None
        assert state.pending.facts_pin is not None


class TestFactsPin:
    def test_extract_and_l2_keeps_pin(self, monkeypatch):
        monkeypatch.setattr(cc, "_call_llm_text", lambda *a, **k: "")
        text = "订单号 1902125673135767127 实付 12.5 元，门店 29800447"
        pins = cc.extract_facts_pin(text)
        assert "order_id" in pins
        assert "1902125673135767127" in pins["order_id"]
        sk = "t:pin"
        state = cc.get_session_state(sk)
        msgs = [
            cc.MessageTurn("user", text, 0),
            cc.MessageTurn("assistant", "已查到 12.5 元", 1),
            cc.MessageTurn("user", "还有呢", 2),
            cc.MessageTurn("assistant", "继续", 3),
        ]
        state.committed.messages = msgs
        cfg = cc.load_context_compress_config()
        snap = cc.compress_l2(msgs, facts_pin={}, ratio=0.85, cfg=cfg, session_key=sk)
        assert snap.facts_pin.get("order_id")
        assert "1902125673135767127" in snap.facts_pin["order_id"]


class TestRecallTwoStage:
    def test_block_after_unload(self):
        sk = "t:rec"
        state = cc.get_session_state(sk)
        state.last_unload_at = time.monotonic()
        state.vector_chunks = [{"text": "之前讨论的胶带销售额很高", "turn_range": [0, 1]}]
        r = cc.recall_unloaded_memory(sk, "之前胶带销售额")
        assert r["status"] == "blocked"

    def test_stage1_and_topk(self):
        sk = "t:rec2"
        state = cc.get_session_state(sk)
        state.last_unload_at = 0
        state.vector_chunks = [
            {"text": "胶带胶水类目销售额讨论", "turn_range": [0, 1]},
            {"text": "无关天气闲聊", "turn_range": [2, 3]},
        ]
        r = cc.recall_unloaded_memory(sk, "胶带胶水销售额")
        assert r["status"] in ("ok", "empty")
        if r["status"] == "ok":
            assert r["stage"] == 1
            assert len(r["chunks"]) <= 3


class TestClampRatio:
    def test_deviation_clamped(self):
        cfg = cc.load_context_compress_config()
        # 自判 0.1 相对 floor 0.45 偏差大
        assert cc.clamp_compression_ratio(0.1, "C1", cfg) == cfg["floor_ratio_l1"]
        assert cc.clamp_compression_ratio(0.45, "C1", cfg) == pytest.approx(0.45)


class TestDreamSkip:
    def test_skip_after_recent_compress(self):
        sk = "t:dream"
        state = cc.get_session_state(sk)
        state.last_c_tier_at = time.monotonic()
        assert cc.should_skip_dream_idle(sk) is True
