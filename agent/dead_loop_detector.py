# -*- coding: utf-8 -*-
"""Agent 死循环检测：连续相似 Action 且无新结果时打断并提示换策略；同轮 agentic_search / 外链抓取围栏"""

from __future__ import annotations

import json
import re
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from nanobot.agent.hook import AgentHook, AgentHookContext, AgentRunHookContext
from nanobot.providers.base import ToolCallRequest

# B2：同一 agent_turn 内 agentic_search 调用签名列表
_agentic_search_turn_sigs: ContextVar[list[str] | None] = ContextVar(
    "agentic_search_turn_sigs",
    default=None,
)
# 本轮 agentic_search 已返回有效证据后，禁止 find_files / 读美团报表绕路
_ops_evidence_ready: ContextVar[bool] = ContextVar("ops_evidence_ready", default=False)
# W1：本轮是否为纯天气（由入站 prepare_guarded 置位）
_pure_weather_turn: ContextVar[bool] = ContextVar("pure_weather_turn", default=False)
# W2：同一 agent_turn 内外链抓取（web_fetch / exec curl）目标签名
_external_fetch_turn_sigs: ContextVar[list[str] | None] = ContextVar(
    "external_fetch_turn_sigs",
    default=None,
)

_URL_IN_CMD_RE = re.compile(
    r"(?:https?://[^\s\"'<>]+|wttr\.in/[^\s\"'<>]+|api\.open-meteo\.com/[^\s\"'<>]+)",
    re.IGNORECASE,
)


def _pipeline_trace(event: str, **kwargs: Any) -> None:
    """写流水线日志；单测无 nanobot_config 时静默跳过"""
    try:
        from nanobot_config import pipeline_trace

        pipeline_trace(event, **kwargs)
    except Exception:
        return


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


def _coerce_args_dict(args: Any) -> dict[str, Any]:
    """将 tool arguments 尽量解析为 dict"""
    if isinstance(args, dict):
        return args
    if isinstance(args, str):
        try:
            parsed = json.loads(args)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            return {"_raw": args}
    return {"_raw": args}


def normalize_tool_arguments_for_signature(name: str, arguments: Any) -> str:
    """
    工具参数归一化后再签名。
    agentic_search / search_native_rag / query_operations_db：统一 question/query 键与空白。
    """
    args = _coerce_args_dict(arguments)
    tool = str(name or "").strip()
    if tool in {"agentic_search", "search_native_rag", "query_operations_db"}:
        q = str(args.get("question") or args.get("query") or "").strip()
        payload = {"question": _normalize_text(q)}
        return json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return json.dumps(args, sort_keys=True, ensure_ascii=False)


def action_signature(tool_calls: list[ToolCallRequest]) -> str:
    """将本轮 tool_calls 归一化为可比较字符串（含 question/query 对齐）"""
    parts: list[str] = []
    for call in tool_calls:
        arg_text = normalize_tool_arguments_for_signature(call.name, call.arguments)
        parts.append(f"{call.name}|{_normalize_text(arg_text)}")
    return "||".join(sorted(parts))


def _collapse_result_for_signature(text: str) -> str:
    """护栏/错误类结果归一，避免微差文案打断死循环判定"""
    t = _normalize_text(text)
    if not t:
        return ""
    if "【系统护栏】" in t or "系统提示已执行过相似" in t:
        return "__fence_or_guard__"
    if t.startswith("错误") or "traceback" in t or "exception" in t:
        return "__tool_error__"
    if "未检索到有效证据" in t or "请联系系统管理员" in t:
        return "__empty_or_unavailable__"
    return t


def result_signature(tool_results: list[Any]) -> str:
    """工具返回摘要；相同返回视为无新产出"""
    parts: list[str] = []
    for item in tool_results:
        if item is None:
            parts.append("")
        elif isinstance(item, str):
            parts.append(_collapse_result_for_signature(item))
        else:
            parts.append(
                _collapse_result_for_signature(
                    json.dumps(item, sort_keys=True, ensure_ascii=False)
                )
            )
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


def begin_agentic_search_turn_fence() -> None:
    """开启本轮 agentic_search 签名登记，并清空证据就绪标记"""
    _agentic_search_turn_sigs.set([])
    _ops_evidence_ready.set(False)


def end_agentic_search_turn_fence() -> None:
    """结束本轮围栏"""
    _agentic_search_turn_sigs.set(None)
    _ops_evidence_ready.set(False)


def clear_ops_evidence_ready() -> None:
    """清除本轮运营证据就绪标记"""
    _ops_evidence_ready.set(False)


def mark_ops_evidence_ready() -> None:
    """标记本轮 agentic_search 已返回可用证据"""
    _ops_evidence_ready.set(True)


def is_ops_evidence_ready() -> bool:
    """本轮是否已有可用的 agentic_search 证据"""
    return bool(_ops_evidence_ready.get())


def get_ops_evidence_bypass_blocked_message() -> str:
    """读取「有证据后禁止绕路」提示"""
    try:
        from tools import load_operations_agent_prompts

        fence = load_operations_agent_prompts().get("agentic_search_fence") or {}
        text = str(fence.get("ops_bypass_blocked_message", "")).strip()
        if text:
            return text
    except Exception:
        pass
    return (
        "【系统护栏】本轮 agentic_search 已返回有效证据。"
        "请基于已有结果直接回答用户；禁止再调用 find_files / 读取美团报表文件 / list_dir 绕路。"
    )


def looks_like_ops_evidence(output: str) -> bool:
    """判断工具返回是否像有效运营证据（而非空结果/护栏提示）"""
    text = str(output or "").strip()
    if not text or len(text) < 120:
        return False
    if "【系统护栏】" in text:
        return False
    if "未检索到有效证据" in text:
        return False
    if "请联系系统管理员" in text:
        return False
    markers = (
        "参考片段",
        "Agentic Search",
        "untrusted_evidence",
        "【检索充分】",
        "查询结果",
        "门店流量",
        "date_range",
    )
    if any(m in text for m in markers):
        return True
    return len(text) >= 800


def note_ops_evidence_from_tool_output(output: str) -> str:
    """
    若输出含有效证据则打标，并在文首注入【检索充分】提示，
    引导主 Agent 直接作答、禁止找文件绕路。
    """
    text = str(output or "")
    if not looks_like_ops_evidence(text):
        return text
    mark_ops_evidence_ready()
    if text.lstrip().startswith("【检索充分】"):
        return text
    prefix = (
        "【检索充分】本轮 agentic_search 已返回有效证据。"
        "请仅基于下列结果直接回答用户；"
        "禁止再调用 find_files、list_dir，或 read_file 读取美团报表文件绕路。"
        "若含【程序化汇总表】须原样粘贴该 HTML 表，只写开场与结论，禁止自填数字。"
        "可用分日/分指标片段归纳「变化趋势」，不得因「不够完整」声称未找到。"
        "制表时每一行的类目/商品与销售额、销量、占比必须来自同一片段，禁止跨片段挪数字或用历史会话数字填表；"
        "工具未返回的指标（如订单笔数）不得写入。\n\n"
    )
    return prefix + text


def _is_weather_skill_path(path: str) -> bool:
    p = str(path or "").replace("\\", "/").lower()
    return "skills/weather" in p


def _path_looks_like_meituan_ops(path: str) -> bool:
    p = str(path or "").replace("\\", "/")
    if "美团" in p:
        return True
    lower = p.lower()
    return any(
        x in lower
        for x in (
            "流量数据",
            "交易数据",
            "商品数据",
            "服务数据",
            "门店流量",
            "流量渠道",
        )
    )


def check_ops_evidence_bypass_tool(
    tool_name: str,
    arguments: dict[str, Any] | None = None,
) -> str | None:
    """
    本轮已有 agentic_search 有效证据时，拦截用找文件/读报表绕开结果的工具调用。
    weather skill 的 read_file(skills/weather) 放行。
    """
    if not is_ops_evidence_ready():
        return None
    name = str(tool_name or "").strip()
    args = arguments if isinstance(arguments, dict) else {}
    msg = get_ops_evidence_bypass_blocked_message()

    if name == "find_files":
        return msg
    if name == "list_dir":
        path = str(args.get("path") or args.get("directory") or args.get("dir") or "")
        if not path or _path_looks_like_meituan_ops(path):
            return msg
        return None
    if name == "grep":
        path = str(args.get("path") or args.get("directory") or args.get("dir") or "")
        if _path_looks_like_meituan_ops(path):
            return msg
        return None
    if name == "read_file":
        path = str(
            args.get("path")
            or args.get("file_path")
            or args.get("file")
            or args.get("filename")
            or ""
        )
        if _is_weather_skill_path(path):
            return None
        if _path_looks_like_meituan_ops(path):
            return msg
        return None
    if name == "exec":
        cmd = str(args.get("command") or args.get("cmd") or "")
        if _path_looks_like_meituan_ops(cmd):
            return msg
        if re.search(r"(find_files|Get-ChildItem|\bdir\b|\bls\b)", cmd, re.I) and (
            "流量" in cmd or "美团" in cmd or "csv" in cmd.lower()
        ):
            return msg
    return None


def agentic_search_question_signature(question: str) -> str:
    """与 action_signature 对齐的单问题签名（已归一化 question）"""
    arg_text = normalize_tool_arguments_for_signature(
        "agentic_search", {"question": question}
    )
    return f"agentic_search|{_normalize_text(arg_text)}"


def get_dead_loop_user_abort_message() -> str:
    """读取死循环终止时对用户的提示"""
    try:
        from tools import load_operations_agent_prompts

        dl = load_operations_agent_prompts().get("dead_loop") or {}
        text = str(dl.get("user_abort_message", "")).strip()
        if text:
            return text
    except Exception:
        pass
    return "请用更简短明了的语言描述您的问题。"


def get_agentic_search_fence_blocked_message() -> str:
    """读取 prompt 中的围栏提示"""
    try:
        from tools import load_operations_agent_prompts

        fence = load_operations_agent_prompts().get("agentic_search_fence") or {}
        text = str(fence.get("blocked_message", "")).strip()
        if text:
            return text
    except Exception:
        pass
    return (
        "【系统护栏】本轮已执行过相似的 agentic_search。"
        "请基于已有工具结果直接回答用户，禁止再次调用 agentic_search。"
    )


def check_agentic_search_turn_fence(
    question: str,
    *,
    similarity_threshold: float = 0.85,
    blocked_message: str = "",
) -> str | None:
    """若本轮已有相似 agentic_search，返回拦截提示；否则登记并返回 None"""
    sigs = _agentic_search_turn_sigs.get()
    if sigs is None:
        return None
    pending = agentic_search_question_signature(question)
    for prev in sigs:
        if action_similarity(prev, pending) >= similarity_threshold:
            return blocked_message or get_agentic_search_fence_blocked_message()
    sigs.append(pending)
    return None


class AgenticSearchTurnFenceHook(AgentHook):
    """B2：同一 agent_turn 内拦截第二次相似 agentic_search"""

    def __init__(
        self,
        *,
        enabled: bool = True,
        similarity_threshold: float = 0.85,
        blocked_message: str = "",
    ) -> None:
        super().__init__(reraise=True)
        self.enabled = enabled
        self.similarity_threshold = float(similarity_threshold)
        self.blocked_message = (blocked_message or "").strip()

    async def before_run(self, context: AgentRunHookContext) -> None:
        if self.enabled:
            begin_agentic_search_turn_fence()
        else:
            end_agentic_search_turn_fence()

    async def after_run(self, context: AgentRunHookContext) -> None:
        end_agentic_search_turn_fence()


def set_pure_weather_turn(enabled: bool) -> None:
    """标记本轮是否为纯天气路由"""
    _pure_weather_turn.set(bool(enabled))


def is_pure_weather_turn() -> bool:
    """当前 Context 是否处于纯天气轮次"""
    return bool(_pure_weather_turn.get())


def begin_external_fetch_turn_fence() -> None:
    """开启本轮外链抓取签名登记"""
    _external_fetch_turn_sigs.set([])


def end_external_fetch_turn_fence() -> None:
    """结束本轮外链抓取围栏并清理纯天气标记"""
    _external_fetch_turn_sigs.set(None)
    _pure_weather_turn.set(False)


def _normalize_fetch_url(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if text.lower().startswith("wttr.in/") or text.lower().startswith("api.open-meteo.com/"):
        text = "https://" + text
    parts = urlsplit(text)
    if not parts.scheme and not parts.netloc:
        return _normalize_text(text.rstrip("/?"))
    path = parts.path or ""
    query = parts.query or ""
    # 忽略多余斜杠差异
    return _normalize_text(
        urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path.rstrip("/"), query, ""))
    )


def external_fetch_target_signature(tool_name: str, arguments: dict[str, Any] | None) -> str | None:
    """web_fetch / web_search / exec(curl) 外链目标签名"""
    name = str(tool_name or "").strip()
    args = arguments if isinstance(arguments, dict) else {}
    if name == "web_fetch":
        url = _normalize_fetch_url(str(args.get("url") or ""))
        return f"web_fetch|{url}" if url else None
    if name == "web_search":
        query = _normalize_text(str(args.get("query") or args.get("search_term") or ""))
        return f"web_search|{query}" if query else None
    if name == "exec":
        cmd = str(args.get("command") or args.get("cmd") or "")
        match = _URL_IN_CMD_RE.search(cmd)
        if not match:
            return None
        url = _normalize_fetch_url(match.group(0))
        return f"exec|{url}" if url else None
    return None


def get_external_fetch_fence_blocked_message() -> str:
    """读取 prompt 中外链重复抓取护栏文案"""
    try:
        from tools import load_operations_agent_prompts

        fence = load_operations_agent_prompts().get("weather_fetch_fence") or {}
        text = str(fence.get("blocked_message", "")).strip()
        if text:
            return text
    except Exception:
        pass
    return "【系统护栏】本轮已抓取相同天气/网页源，请基于已有结果直接作答，禁止再次抓取。"


def get_weather_route_blocked_message() -> str:
    """纯天气误路由拦截文案"""
    try:
        from tools import load_operations_agent_prompts

        fence = load_operations_agent_prompts().get("weather_route_fence") or {}
        text = str(fence.get("blocked_message", "")).strip()
        if text:
            return text
    except Exception:
        pass
    return (
        "【系统护栏】纯天气问题请使用 weather skill（read_file skills/weather + exec curl），"
        "禁止 web_search / web_fetch / 高德 maps_weather。"
    )


def check_pure_weather_forbidden_tool(tool_name: str, arguments: dict[str, Any] | None = None) -> str | None:
    """W1：纯天气轮次禁止 web_fetch / web_search / maps_weather"""
    if not is_pure_weather_turn():
        return None
    name = str(tool_name or "").strip()
    if name in {"web_fetch", "web_search"}:
        return get_weather_route_blocked_message()
    if name.startswith("mcp_amap-maps_") and "weather" in name.lower():
        return get_weather_route_blocked_message()
    return None


def check_external_fetch_turn_fence(
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    *,
    similarity_threshold: float = 0.92,
    blocked_message: str = "",
) -> str | None:
    """W2：同轮相同/高相似外链目标只允许一次；首次登记并返回 None"""
    sigs = _external_fetch_turn_sigs.get()
    if sigs is None:
        return None
    pending = external_fetch_target_signature(tool_name, arguments)
    if not pending:
        return None
    for prev in sigs:
        if action_similarity(prev, pending) >= similarity_threshold:
            return blocked_message or get_external_fetch_fence_blocked_message()
    sigs.append(pending)
    return None


def messages_have_weather_evidence(messages: list[dict[str, Any]] | None) -> bool:
    """会话中是否已有可成文的天气工具结果"""
    if not messages:
        return False
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") != "tool":
            continue
        content = str(msg.get("content") or "")
        low = content.lower()
        if "wttr.in" in low or "°c" in low or "℃" in content or "降水" in content:
            return True
        # 紧凑一行如 Shanghai: ⛅️ +8°C
        if re.search(r"[+\-]?\d+\s*°\s*[cf]", low):
            return True
    return False


class ExternalFetchTurnFenceHook(AgentHook):
    """W2：开启同轮外链抓取围栏；W4：已有天气证据时提示停工具"""

    def __init__(
        self,
        *,
        enabled: bool = True,
        evidence_stop_hint: str = "",
    ) -> None:
        super().__init__(reraise=True)
        self.enabled = enabled
        self.evidence_stop_hint = (evidence_stop_hint or "").strip()

    async def before_run(self, context: AgentRunHookContext) -> None:
        if self.enabled:
            begin_external_fetch_turn_fence()
        else:
            end_external_fetch_turn_fence()

    async def after_run(self, context: AgentRunHookContext) -> None:
        end_external_fetch_turn_fence()

    async def before_execute_tools(self, context: AgentHookContext) -> None:
        if not self.enabled or not context.tool_calls:
            return
        if not messages_have_weather_evidence(context.messages):
            return
        pending_fetch = False
        for call in context.tool_calls:
            name = str(getattr(call, "name", "") or "")
            args = getattr(call, "arguments", None)
            if not isinstance(args, dict):
                args = {}
            if name in {"web_fetch", "web_search"}:
                pending_fetch = True
                break
            if name == "exec" and external_fetch_target_signature(name, args):
                pending_fetch = True
                break
            if name.startswith("mcp_amap-maps_") and "weather" in name.lower():
                pending_fetch = True
                break
        if not pending_fetch or not self.evidence_stop_hint:
            return
        _pipeline_trace(
            "agent.weather.evidence_stop_hint",
            iteration=context.iteration,
            session_key=context.session_key,
        )
        hint = self.evidence_stop_hint
        already = any(
            isinstance(m, dict)
            and m.get("role") == "system"
            and hint[:24] in str(m.get("content") or "")
            for m in (context.messages or [])
        )
        if not already:
            context.messages.append({"role": "system", "content": hint})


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
    """nanobot 生命周期 Hook：行动前检测死循环；超 max_iterations 硬顶终止"""

    def __init__(
        self,
        *,
        enabled: bool = True,
        similarity_threshold: float = 0.85,
        window: int = 3,
        max_iterations: int = 8,
        stuck_hint: str = "",
        user_abort_message: str = "",
    ) -> None:
        super().__init__(reraise=True)
        self.enabled = enabled
        self.stuck_hint = stuck_hint.strip()
        self.user_abort_message = (
            user_abort_message.strip() or get_dead_loop_user_abort_message()
        )
        self.max_iterations = max(0, int(max_iterations))
        self.detector = DeadLoopDetector(
            similarity_threshold=similarity_threshold,
            window=window,
        )

    def _abort_message(self) -> str:
        return self.user_abort_message or get_dead_loop_user_abort_message()

    async def before_run(self, context: AgentRunHookContext) -> None:
        if self.enabled:
            self.detector.reset()

    async def before_iteration(self, context: AgentHookContext) -> None:
        if not self.enabled:
            return
        # 硬顶：iteration 从 0 计，达到 max_iterations 即终止（含首轮后的工具空转）
        if self.max_iterations > 0 and context.iteration >= self.max_iterations:
            _pipeline_trace(
                "agent.dead_loop.max_iterations",
                iteration=context.iteration,
                max_iterations=self.max_iterations,
                session_key=context.session_key,
            )
            raise DeadLoopAbort(self._abort_message())
        if context.iteration == 0:
            return
        if not self.detector.is_stuck():
            return
        if not self.detector.warned:
            self.detector.warned = True
            _pipeline_trace(
                "agent.dead_loop.hint",
                iteration=context.iteration,
                session_key=context.session_key,
            )
            if self.stuck_hint:
                context.messages.append({"role": "system", "content": self.stuck_hint})
            return
        _pipeline_trace(
            "agent.dead_loop.abort",
            iteration=context.iteration,
            session_key=context.session_key,
        )
        raise DeadLoopAbort(self._abort_message())

    async def before_execute_tools(self, context: AgentHookContext) -> None:
        if not self.enabled or not context.tool_calls:
            return
        pending = action_signature(context.tool_calls)
        if not self.detector.is_stuck(pending_action=pending):
            return
        if not self.detector.warned:
            self.detector.warned = True
            _pipeline_trace(
                "agent.dead_loop.hint",
                iteration=context.iteration,
                session_key=context.session_key,
                phase="before_tools",
            )
            if self.stuck_hint and not self._hint_already_in_messages(context.messages):
                context.messages.append({"role": "system", "content": self.stuck_hint})
            return
        _pipeline_trace(
            "agent.dead_loop.abort",
            iteration=context.iteration,
            session_key=context.session_key,
            phase="before_tools",
        )
        raise DeadLoopAbort(self._abort_message())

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
