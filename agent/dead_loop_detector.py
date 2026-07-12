# -*- coding: utf-8 -*-
"""Agent 死循环检测：连续相似 Action 且无新结果时打断并提示换策略"""

from __future__ import annotations

import json
import re
from collections import deque
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

from nanobot.agent.hook import AgentHook, AgentHookContext
from nanobot.providers.base import ToolCallRequest


class DeadLoopAbort(Exception):
    """二次死循环：终止本轮并向用户返回简短提示"""

    def __init__(self, user_message: str) -> None:
        super().__init__(user_message)
        self.user_message = user_message


@dataclass
class ActionRecord:
    """单次工具调用回合摘要"""

    action_sig: str
    result_sig: str


def _normalize_text(text: str) -> str:
    t = re.sub(r"\s+", " ", str(text or "")).strip().lower()
    return t


def action_signature(tool_calls: list[ToolCallRequest]) -> str:
    """将本轮 tool_calls 归一化为可比较字符串"""
    parts: list[str] = []
    for call in tool_calls:
        args = call.arguments
        if isinstance(args, str):
            arg_text = args
        else:
            arg_text = json.dumps(args, sort_keys=True, ensure_ascii=False)
        parts.append(f"{call.name}|{_normalize_text(arg_text)}")
    return "||".join(sorted(parts))


def result_signature(tool_results: list[Any]) -> str:
    """工具返回摘要；相同返回视为无新产出"""
    parts: list[str] = []
    for item in tool_results:
        if item is None:
            parts.append("")
        elif isinstance(item, str):
            parts.append(_normalize_text(item))
        else:
            parts.append(_normalize_text(json.dumps(item, sort_keys=True, ensure_ascii=False)))
    combined = "\n---\n".join(parts)
    if len(combined) > 4000:
        combined = combined[:4000]
    return combined


def action_similarity(a: str, b: str) -> float:
    """Action 语义相似度（归一化字符串序列比）"""
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


@dataclass
class DeadLoopDetector:
    """连续 window 次相似 Action 且结果不变则判定为死循环"""

    similarity_threshold: float = 0.85
    window: int = 3
    warned: bool = False

    def __post_init__(self) -> None:
        self._history: deque[ActionRecord] = deque(maxlen=20)

    def record(self, action_sig: str, result_sig: str) -> None:
        if not action_sig:
            return
        self._history.append(ActionRecord(action_sig=action_sig, result_sig=result_sig))

    def reset(self) -> None:
        self._history.clear()
        self.warned = False

    def is_stuck(self, pending_action: str | None = None) -> bool:
        """最近 window 次操作彼此相似且结果相同；可选纳入即将执行的 pending_action"""
        if len(self._history) < self.window:
            return False
        recent = list(self._history)[-self.window :]
        actions = [r.action_sig for r in recent]
        if pending_action:
            actions.append(pending_action)
            if len(actions) < self.window + 1:
                return False
            compare_actions = actions[-(self.window + 1) :]
        else:
            compare_actions = actions
            if len(compare_actions) < self.window:
                return False

        base = compare_actions[0]
        if not all(
            action_similarity(base, act) >= self.similarity_threshold for act in compare_actions[1:]
        ):
            return False

        result_set = {r.result_sig for r in recent}
        if len(result_set) != 1:
            return False
        if not recent[0].result_sig.strip():
            return True
        return True


class DeadLoopDetectorHook(AgentHook):
    """nanobot 生命周期 Hook：行动前检测死循环"""

    def __init__(
        self,
        *,
        enabled: bool = True,
        similarity_threshold: float = 0.85,
        window: int = 3,
        stuck_hint: str = "",
        user_abort_message: str = "",
    ) -> None:
        super().__init__(reraise=True)
        self.enabled = enabled
        self.stuck_hint = stuck_hint.strip()
        self.user_abort_message = user_abort_message.strip()
        self.detector = DeadLoopDetector(
            similarity_threshold=similarity_threshold,
            window=window,
        )

    async def before_iteration(self, context: AgentHookContext) -> None:
        if not self.enabled or context.iteration == 0:
            return
        if not self.detector.is_stuck():
            return
        if not self.detector.warned:
            self.detector.warned = True
            if self.stuck_hint:
                context.messages.append({"role": "user", "content": self.stuck_hint})
            return
        raise DeadLoopAbort(self.user_abort_message or "请用更简短明了的语言描述您的问题。")

    async def before_execute_tools(self, context: AgentHookContext) -> None:
        if not self.enabled or not context.tool_calls:
            return
        pending = action_signature(context.tool_calls)
        if not self.detector.is_stuck(pending_action=pending):
            return
        if not self.detector.warned:
            self.detector.warned = True
            if self.stuck_hint and not self._hint_already_in_messages(context.messages):
                context.messages.append({"role": "user", "content": self.stuck_hint})
            return
        raise DeadLoopAbort(self.user_abort_message or "请用更简短明了的语言描述您的问题。")

    async def after_iteration(self, context: AgentHookContext) -> None:
        if not self.enabled or not context.tool_calls:
            return
        self.detector.record(
            action_signature(context.tool_calls),
            result_signature(context.tool_results),
        )

    @staticmethod
    def _hint_already_in_messages(messages: list[dict[str, Any]]) -> bool:
        if not messages:
            return False
        last = messages[-1]
        content = str(last.get("content", ""))
        return "你似乎卡住了" in content or "换一种策略" in content
