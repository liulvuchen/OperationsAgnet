# -*- coding: utf-8 -*-
"""nanobot 自定义工具：知识库检索与订单库 SQL 查询"""

from __future__ import annotations

import io
import os
import sys

if sys.platform == "win32":
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    for _name in ("stdout", "stderr"):
        _stream = getattr(sys, _name)
        if getattr(_stream, "encoding", "").lower() == "utf-8":
            continue
        if hasattr(_stream, "buffer"):
            setattr(
                sys,
                _name,
                io.TextIOWrapper(
                    _stream.buffer,
                    encoding="utf-8",
                    errors="replace",
                    line_buffering=True,
                    write_through=True,
                ),
            )
        elif hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")

import asyncio
import contextvars
import importlib.util
import json
import re
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from nanobot.agent.tools.base import Tool, tool_parameters
from nanobot_config import pipeline_trace, run_in_traced_thread

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = Path(__file__).resolve().parent
from project_paths import PROMPT_YAML_PATH  # noqa: E402
import intent_rules as _ir  # noqa: E402
RAG_QA_PATH = PROJECT_ROOT / "data" / "rag" / "rag_qa.py"
SQL_VANNA_PATH = PROJECT_ROOT / "data" / "sql" / "sql_vanna.py"

_QUESTION_SCHEMA = {
    "type": "object",
    "properties": {
        "question": {
            "type": "string",
            "description": "用户的自然语言问题",
        },
        "query": {
            "type": "string",
            "description": "用户问题（与 question 同义，任选其一传入）",
        },
    },
    "required": [],
}


def _load_module(name: str, file_path: Path) -> Any:
    """从文件路径加载 data 目录下的模块"""
    spec = importlib.util.spec_from_file_location(name, file_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载模块: {file_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@lru_cache(maxsize=1)
def get_rag_qa_module() -> Any:
    """rag_qa 模块单例"""
    return _load_module("rag_qa", RAG_QA_PATH)


@lru_cache(maxsize=1)
def get_sql_vanna_module() -> Any:
    """sql_vanna 模块单例"""
    return _load_module("sql_vanna", SQL_VANNA_PATH)


_vanna_instance: Any | None = None


def get_vanna_instance() -> Any:
    """Vanna 实例单例（含 ensure_trained）；订单库不可达时抛出 DatabaseUnavailableError"""
    global _vanna_instance
    if _vanna_instance is None:
        sql_vanna = get_sql_vanna_module()
        _vanna_instance = sql_vanna.build_vanna()
        sql_vanna.ensure_trained(_vanna_instance)
    return _vanna_instance


def clear_vanna_instance() -> None:
    """重置 Vanna 单例（连接断开后供下次重建）"""
    global _vanna_instance
    if _vanna_instance is not None:
        close_fn = getattr(_vanna_instance, "_mysql_close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass
    _vanna_instance = None


def load_operations_agent_prompts() -> dict[str, Any]:
    """读取 prompt.yaml -> operations_agent"""
    with PROMPT_YAML_PATH.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data.get("operations_agent", {})


def _dingtalk_busy_eta_config() -> dict[str, int]:
    """读取钉钉忙时 ETA 配置（秒）"""
    raw = load_operations_agent_prompts().get("dingtalk_busy_eta_seconds") or {}
    if not isinstance(raw, dict):
        return {"default": 25, "agentic_search": 25, "search_native_rag": 20, "query_operations_db": 25, "simple": 15}
    out: dict[str, int] = {}
    for key, value in raw.items():
        try:
            out[str(key)] = max(5, int(value))
        except (TypeError, ValueError):
            continue
    return out or {"default": 25, "agentic_search": 25, "search_native_rag": 20, "query_operations_db": 25, "simple": 15, "amap_mcp": 25, "weather_fast": 10}


# 地图 / 天气 / 运营意图词统一来自 config/intent_rules.yaml（Layer1）

AMAP_MCP_NUDGE = "【系统约束】请按 SOUL 工具路由表执行本轮工具选择（地图类须调用高德 MCP）。"
AMAP_MCP_RETRY_MESSAGE = (
    "【系统约束】你上一轮未调用高德地图 MCP 就回答了地图类问题。"
    "请立即调用 mcp_amap-maps_* 查询真实 POI/路线后再重新回答用户，禁止编造。"
)
OPS_NO_AMAP_NUDGE = "【系统约束】请按 SOUL 工具路由表执行本轮工具选择（纯运营题禁止高德 MCP）。"
WEATHER_SKILL_NUDGE = (
    "【系统约束】纯天气：read_file skills/weather/SKILL.md 后立刻 "
    'exec curl -s "wttr.in/{city}?format=%l:+%c+%t+%h+%w"；'
    "有结果后直接温暖事务风成文；禁止 web_search / web_fetch / maps_weather / 二次 curl。"
)
MAX_AMAP_ENFORCE_RETRIES = 1


def requires_amap_mcp(question: str) -> bool:
    """判断用户问题是否须在本轮调用高德地图 MCP"""
    q = question.strip()
    if not q:
        return False
    has_map_hint = any(h in q for h in _ir.map_hints())
    has_address = bool(_ir.address_pattern().search(q))
    if not has_map_hint and not has_address:
        return False
    has_weather = any(h in q for h in _ir.weather_hints())
    if has_weather and not has_map_hint and not has_address:
        return False
    return True


def has_ops_data_intent(question: str) -> bool:
    """是否需要查运营报表/订单库（非天气影响判断）"""
    q = question.strip()
    if not q:
        return False
    if any(h in q for h in _ir.ops_hard_hints()):
        return True
    if not any(h in q for h in _ir.ops_soft_hints()):
        return False
    # 含天气词时：配送/外卖多为影响判断，不查库；无天气词则仍视为运营意图
    if any(h in q for h in _ir.weather_hints()):
        return False
    return True


def forbids_amap_mcp(question: str) -> bool:
    """纯运营/RAG 问题且无地图意图时，禁止调用高德 MCP"""
    if requires_amap_mcp(question):
        return False
    q = question.strip()
    if not q:
        return False
    return has_ops_data_intent(q)


def is_pure_weather(question: str) -> bool:
    """纯天气：含天气意图，且无地图/地址/运营查数意图（配送影响判断仍算纯天气）"""
    q = question.strip()
    if not q:
        return False
    if not any(h in q for h in _ir.weather_hints()):
        return False
    if requires_amap_mcp(q):
        return False
    if has_ops_data_intent(q):
        return False
    return True


def extract_weather_city(question: str) -> str:
    """从问题提取城市；缺省用门店城市"""
    q = question.strip()
    match = _ir.city_name_pattern().search(q)
    if match:
        city = match.group(1).rstrip("市县区")
        if city:
            return city
    try:
        from nanobot_config import load_project_config

        store = (load_project_config().get("rag_qa") or {}).get("store") or {}
        city = str(store.get("store_city") or "").strip()
        if city:
            return city
    except Exception:
        pass
    return "上海"


def augment_message_for_amap(question: str) -> str:
    """为地图类问题追加高德 MCP 强制调用提示（system_constraint 与 user_query 分离）"""
    from trust_boundary import build_turn_user_message

    q = question.strip()
    if AMAP_MCP_NUDGE in q:
        return q
    return build_turn_user_message(q, system_nudge=AMAP_MCP_NUDGE)


def augment_message_ops_no_amap(question: str) -> str:
    """纯运营报表问题追加禁止高德 MCP 提示（system_constraint 与 user_query 分离）"""
    from trust_boundary import build_turn_user_message

    q = question.strip()
    if OPS_NO_AMAP_NUDGE in q:
        return q
    return build_turn_user_message(q, system_nudge=OPS_NO_AMAP_NUDGE)


def augment_message_for_weather(question: str) -> str:
    """纯天气追加 weather skill 一步模板约束"""
    from trust_boundary import build_turn_user_message

    q = question.strip()
    city = extract_weather_city(q)
    nudge = WEATHER_SKILL_NUDGE.replace("{city}", city)
    if "纯天气" in q and "wttr.in" in q:
        return q
    return build_turn_user_message(q, system_nudge=nudge)


@dataclass
class GuardedInbound:
    """入站 Guard 结果：block 回复文案（若拦截）与送入 Agent 的消息"""

    block_reply: str | None
    pass_message: str
    need_amap_mcp: bool
    need_weather_skill: bool = False
    funnel_layer: str = ""
    funnel_theme: str = ""
    funnel_score: float = 0.0
    skip_as_rewrite: bool = False
    as_intent: str = ""
    enriched_question: str = ""
    query_type: str = ""
    split_queries: list[str] = field(default_factory=list)


def prepare_guarded_inbound_message(
    message: str,
    *,
    session_key: str | None = None,
) -> GuardedInbound:
    """入站 Guard ∥ 查询类型 SubAgent，再意图漏斗 + trust boundary 包裹（Web / Gateway 共用）"""
    from concurrent.futures import ThreadPoolExecutor
    from dead_loop_detector import set_pure_weather_turn
    from intent_rules import (
        build_intent_fc_nudge,
        funnel_resolve,
        get_query_rewrite_config,
        query_type_resolve,
    )
    from nanobot_config import bind_langfuse_link_to_callable, capture_langfuse_trace_context
    from prompt_guard import GuardAction, guard_inbound_message
    from trust_boundary import build_turn_user_message, wrap_user_query

    sk = str(session_key or "default")
    pipeline_trace("inbound.guard.start", question=message, session_key=sk)

    qr_cfg = get_query_rewrite_config()
    qr_enabled = bool(qr_cfg.get("enabled", True))
    timeout_sec = float(qr_cfg.get("parallel_timeout_sec", 25.0))

    inbound = None
    qr_result = None
    if qr_enabled:
        # 捕获主线程 agent_turn link，使意图 SubAgent 挂到同一 trace
        lf_link = capture_langfuse_trace_context()
        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_guard = pool.submit(
                bind_langfuse_link_to_callable(
                    lambda: guard_inbound_message(message, session_key=sk),
                    lf_link,
                )
            )
            fut_qr = pool.submit(
                bind_langfuse_link_to_callable(
                    lambda: query_type_resolve(message, sk),
                    lf_link,
                )
            )
            try:
                inbound = fut_guard.result(timeout=timeout_sec)
            except Exception as exc:
                pipeline_trace("inbound.guard.error", error=str(exc))
                raise
            try:
                qr_result = fut_qr.result(timeout=timeout_sec)
            except Exception as exc:
                pipeline_trace("inbound.query_rewrite.error", error=str(exc))
                from intent_rules import QueryRewriteResult

                qr_result = QueryRewriteResult(
                    query_type="none",
                    rewritten_query=str(message or "").strip(),
                    confidence=0.0,
                    notes=["query_rewrite:timeout_or_error"],
                )
    else:
        inbound = guard_inbound_message(message, session_key=sk)

    if inbound.action == GuardAction.BLOCK:
        set_pure_weather_turn(False)
        pipeline_trace(
            "inbound.guard.blocked",
            question=message,
            reason=getattr(inbound, "reason", "") or inbound.action.value,
        )
        funnel_resolve(message, sk, guard_result=inbound)
        return GuardedInbound(
            block_reply=inbound.message,
            pass_message="",
            need_amap_mcp=False,
            need_weather_skill=False,
            funnel_layer="guard",
            funnel_theme="security",
            funnel_score=1.0,
        )

    # Guard 通过后再采用 SubAgent 改写结果
    work_raw = inbound.message.strip()
    qtype = ""
    splits: list[str] = []
    if qr_result is not None:
        for note in qr_result.notes:
            pipeline_trace("inbound.query_rewrite.note", note=note)
        if qr_result.used_rewrite and (qr_result.rewritten_query or "").strip():
            work_raw = qr_result.rewritten_query.strip()
            qtype = qr_result.query_type
            splits = list(qr_result.split_queries or [])
            pipeline_trace(
                "inbound.query_rewrite.applied",
                query_type=qtype,
                confidence=qr_result.confidence,
                rewritten=work_raw,
            )
        else:
            qtype = qr_result.query_type if qr_result.confidence >= float(
                qr_cfg.get("confidence_threshold", 0.85)
            ) else "none"
            pipeline_trace(
                "inbound.query_rewrite.skipped",
                query_type=qtype or "none",
                confidence=qr_result.confidence,
            )

    funnel = funnel_resolve(
        work_raw, sk, guard_result=inbound, query_type=qtype
    )
    work_q = (funnel.question or work_raw).strip()

    need_amap = requires_amap_mcp(work_q) or ("amap" in (funnel.tools or []))
    need_weather = ((not need_amap) and is_pure_weather(work_q)) or (
        funnel.theme in ("weather", "pure_weather")
        and "weather" in (funnel.tools or [])
    )
    forbid_amap = forbids_amap_mcp(work_q)
    set_pure_weather_turn(need_weather)

    if need_amap:
        pass_message = augment_message_for_amap(work_q)
    elif need_weather:
        pass_message = augment_message_for_weather(work_q)
    elif forbid_amap:
        pass_message = augment_message_ops_no_amap(work_q)
    else:
        pass_message = wrap_user_query(work_q)

    nudge = build_intent_fc_nudge(funnel)
    if nudge and funnel.need_llm_fc:
        if "<system_constraint>" in pass_message:
            pass_message = pass_message.replace(
                "</system_constraint>",
                f"\n{nudge}\n</system_constraint>",
                1,
            )
        else:
            pass_message = build_turn_user_message(work_q, system_nudge=nudge)

    pipeline_trace(
        "inbound.guard.pass",
        question=work_q,
        need_amap_mcp=need_amap,
        need_weather_skill=need_weather,
        forbid_amap=forbid_amap,
        funnel_layer=funnel.layer,
        funnel_theme=funnel.theme,
        funnel_score=funnel.score,
        query_type=qtype or funnel.query_type,
        funnel_notes=funnel.notes,
    )
    return GuardedInbound(
        block_reply=None,
        pass_message=pass_message,
        need_amap_mcp=need_amap,
        need_weather_skill=need_weather,
        funnel_layer=funnel.layer,
        funnel_theme=funnel.theme,
        funnel_score=float(funnel.score),
        skip_as_rewrite=bool(funnel.skip_structured_rewrite),
        as_intent=str(funnel.agentic_intent or ""),
        enriched_question=work_q,
        query_type=str(qtype or funnel.query_type or ""),
        split_queries=splits,
    )


def install_weather_route_guards(registry: Any) -> None:
    """挂载 W1/W2 天气护栏 + 运营证据就绪后禁绕路（prepare_call）"""
    if registry is None or getattr(registry, "_weather_route_guards_installed", False):
        return
    original = registry.prepare_call

    def prepare_call(name: str, params: Any) -> tuple[Any, Any, str | None]:
        from dead_loop_detector import (
            check_external_fetch_turn_fence,
            check_ops_evidence_bypass_tool,
            check_pure_weather_forbidden_tool,
        )

        tool, cast_params, error = original(name, params)
        if error:
            return tool, cast_params, error
        args = cast_params if isinstance(cast_params, dict) else {}
        blocked = check_pure_weather_forbidden_tool(str(name), args)
        if blocked:
            pipeline_trace("tool.weather_route.fenced", tool=str(name))
            return tool, cast_params, blocked
        blocked_fetch = check_external_fetch_turn_fence(str(name), args)
        if blocked_fetch:
            pipeline_trace("tool.external_fetch.fenced", tool=str(name))
            return tool, cast_params, blocked_fetch
        blocked_ops = check_ops_evidence_bypass_tool(str(name), args)
        if blocked_ops:
            pipeline_trace("tool.ops_evidence.fenced", tool=str(name))
            return tool, cast_params, blocked_ops
        return tool, cast_params, None

    registry.prepare_call = prepare_call  # type: ignore[method-assign]
    registry._weather_route_guards_installed = True


def fetch_pure_weather_wttr(city: str, *, timeout_sec: float = 12.0) -> str:
    """服务端拉取 wttr 紧凑天气行（W6）"""
    import urllib.error
    import urllib.parse
    import urllib.request

    loc = urllib.parse.quote(str(city or "上海").strip() or "上海")
    url = f"https://wttr.in/{loc}?format=%l:+%c+%t+%h+%w"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "OperationsAgent/1.0", "Accept": "text/plain"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            body = resp.read().decode("utf-8", errors="replace").strip()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"天气源暂不可用: {exc}") from exc
    if not body:
        raise RuntimeError("天气源返回为空")
    return body


def polish_weather_reply(question: str, wttr_text: str) -> str:
    """一层 LLM 润色天气答复；失败则用温暖事务风直出原始行"""
    prompts = load_operations_agent_prompts()
    system = str(prompts.get("weather_polish_system") or "").strip()
    user_tpl = str(prompts.get("weather_polish_user_template") or "").strip()
    if not system or not user_tpl:
        return (
            f"关于天气，我这边已查到：{wttr_text.strip()}。"
            "您按实况安排出行就好。"
        )
    user = (
        user_tpl.replace("{question}", question.strip())
        .replace("{wttr_text}", wttr_text.strip())
    )
    try:
        from agentic_search import call_llm

        text = call_llm(system, user, profile="weather_polish")
        if text.strip():
            return text.strip()
    except Exception as exc:
        pipeline_trace("weather.fast_path.polish_error", error=str(exc))
    return (
        f"关于天气，我这边已查到：{wttr_text.strip()}。"
        "您按实况安排出行就好。"
    )


async def try_pure_weather_fast_path(question: str) -> str | None:
    """W6：纯天气快路径——跳过多轮 Agent，服务端取 wttr 后一层润色"""
    from nanobot_config import get_nanobot_agent_config

    nb_cfg = get_nanobot_agent_config()
    if not bool(nb_cfg.get("weather_fast_path_enabled", True)):
        return None
    if not is_pure_weather(question):
        return None
    city = extract_weather_city(question)
    started = time.monotonic()
    pipeline_trace("weather.fast_path.start", question=question, city=city)
    try:
        raw = await asyncio.to_thread(fetch_pure_weather_wttr, city)
        reply = await asyncio.to_thread(polish_weather_reply, question, raw)
    except Exception as exc:
        pipeline_trace(
            "weather.fast_path.error",
            question=question,
            city=city,
            error=str(exc),
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )
        return (
            "关于天气，我这边暂时没能查到可靠实况。"
            "请稍后再试，或说明具体城市我再帮您看。"
        )
    pipeline_trace(
        "weather.fast_path.done",
        question=question,
        city=city,
        elapsed_ms=int((time.monotonic() - started) * 1000),
        result_len=len(reply or ""),
    )
    return reply


def build_amap_retry_message() -> str:
    """地图类问题未调 MCP 时的会话内重试提示"""
    from trust_boundary import wrap_system_constraint

    return wrap_system_constraint(AMAP_MCP_RETRY_MESSAGE, kind="amap_retry")


def amap_tool_was_used(tool_names: list[str], tools: list[Any] | None = None) -> bool:
    """检查本轮是否已调用高德 MCP 工具"""
    names = [str(n) for n in tool_names]
    if tools:
        for tool in tools:
            name = str(getattr(tool, "name", tool))
            if name.startswith("mcp_amap-maps_"):
                return True
    for name in names:
        if name.startswith("mcp_amap-maps_"):
            return True
    blob = "\n".join(names).lower()
    return "mcp_amap" in blob or "amap-maps" in blob


def tools_used_in_latest_turn(agent: Any, session_key: str) -> list[str]:
    """从会话最近消息提取本轮工具名（Gateway amap 重试用）"""
    try:
        session = agent.sessions.get_or_create(session_key)
        messages = list(getattr(session, "messages", None) or [])
    except Exception:
        return []

    names: list[str] = []
    for msg in reversed(messages):
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "")
        if role == "user":
            break
        if role != "assistant":
            continue
        for tc in msg.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") or {}
            name = str(fn.get("name") or tc.get("name") or "").strip()
            if name:
                names.append(name)
    return names


def should_retry_amap_enforcement(
    *,
    need_amap: bool,
    tools_used: list[str],
    amap_retries: int,
    tools: Any | None = None,
) -> bool:
    """地图类问题未调 MCP 时是否应重试（Web / Gateway 共用）"""
    if not need_amap:
        return False
    if amap_retries >= MAX_AMAP_ENFORCE_RETRIES:
        return False
    tool_objs: list[Any] | None = None
    if tools is not None and hasattr(tools, "_tools"):
        tool_objs = list(tools._tools.values())
    return not amap_tool_was_used(tools_used, tool_objs)


def estimate_dingtalk_query_seconds(question: str) -> int:
    """根据问题内容估算当前问题总查询耗时（秒）"""
    cfg = _dingtalk_busy_eta_config()
    q = question.strip()
    if not q:
        return cfg.get("default", 25)
    if is_pure_weather(q):
        return cfg.get("weather_fast", cfg.get("simple", 10))
    # 运营问句最终多走 agentic_search（含报表类目），勿再按「纯 RAG=45s」高估
    sql_hints = ("订单", "退款", "售后", "统计", "销售额", "销量", "数量", "订单号", "SKU", "sku")
    ops_hints = (
        "曝光",
        "流量",
        "动销",
        "类目",
        "报表",
        "趋势",
        "转化",
        "入店",
        "评价",
        "成交",
        "销售",
        "热销",
    )
    if requires_amap_mcp(q) and not any(h in q for h in sql_hints + ops_hints):
        return cfg.get("amap_mcp", cfg.get("default", 25))
    if any(h in q for h in sql_hints) or any(h in q for h in ops_hints):
        return cfg.get("agentic_search", cfg.get("default", 25))
    if len(q) <= 12:
        return cfg.get("simple", cfg.get("default", 25))
    return cfg.get("default", 25)


def _refine_dingtalk_eta_from_checkpoint(estimated_total_sec: int, checkpoint: dict[str, Any] | None) -> int:
    """结合会话 checkpoint 中待执行工具，细化总耗时估算"""
    if not checkpoint:
        return estimated_total_sec
    cfg = _dingtalk_busy_eta_config()
    pending = checkpoint.get("pending_tool_calls") or []
    if pending:
        fn = pending[0].get("function") or {}
        tool_name = str(fn.get("name") or "").strip()
        if tool_name and tool_name in cfg:
            return cfg[tool_name]
        if tool_name and tool_name.startswith("mcp_amap-maps_"):
            return cfg.get("amap_mcp", cfg.get("default", 60))
    assistant_msg = checkpoint.get("assistant_message") or {}
    for call in assistant_msg.get("tool_calls") or []:
        fn = call.get("function") or {}
        tool_name = str(fn.get("name") or "").strip()
        if tool_name and tool_name in cfg:
            return cfg[tool_name]
        if tool_name and tool_name.startswith("mcp_amap-maps_"):
            return cfg.get("amap_mcp", cfg.get("default", 60))
    return estimated_total_sec


@dataclass
class _DingTalkActiveTurn:
    started_at: float
    question: str
    estimated_total_sec: int


_dingtalk_active_turns: dict[str, _DingTalkActiveTurn] = {}


def start_dingtalk_turn(session_key: str, question: str) -> None:
    """记录钉钉会话当前进行中的问题，用于忙时回复动态 ETA"""
    _dingtalk_active_turns[session_key] = _DingTalkActiveTurn(
        started_at=time.monotonic(),
        question=question,
        estimated_total_sec=estimate_dingtalk_query_seconds(question),
    )


def clear_dingtalk_turn(session_key: str) -> None:
    """当前问题处理结束后清理 ETA 跟踪"""
    _dingtalk_active_turns.pop(session_key, None)


def dingtalk_busy_remaining_seconds(session_key: str, agent: Any | None = None) -> int:
    """计算当前进行中问题的预计剩余秒数"""
    cfg = _dingtalk_busy_eta_config()
    turn = _dingtalk_active_turns.get(session_key)
    if turn is None:
        return cfg.get("default", 60)

    estimated = turn.estimated_total_sec
    if agent is not None:
        try:
            session = agent.sessions.get_or_create(session_key)
            checkpoint = (session.metadata or {}).get("runtime_checkpoint")
            if isinstance(checkpoint, dict):
                estimated = _refine_dingtalk_eta_from_checkpoint(estimated, checkpoint)
        except Exception:
            pass

    elapsed = time.monotonic() - turn.started_at
    remaining = int(estimated - elapsed)
    remaining = max(5, ((remaining + 4) // 5) * 5)
    return remaining


def load_dingtalk_busy_reply(eta_seconds: int | None = None) -> str:
    """钉钉会话忙时提示语（单聊/群聊共用）；eta_seconds 为当前问题预计剩余秒数"""
    if eta_seconds is None:
        eta_seconds = _dingtalk_busy_eta_config().get("default", 60)
    eta_seconds = max(5, int(eta_seconds))
    default = (
        "别着急，我已经在为你抓紧查询啦！😊 目前进度很稳，预计{eta_seconds}秒左右就能出结果~"
        "这段时间麻烦稍等片刻，等我把答案梳理清楚反馈给你，咱们再无缝衔接下一个问题，"
        "我一直在线陪着你~ 💪"
    )
    template = str(load_operations_agent_prompts().get("dingtalk_busy_reply", "")).strip() or default
    return template.format(eta_seconds=eta_seconds)


def is_dingtalk_group_user_isolation() -> bool:
    """钉钉群聊是否按成员隔离会话（每人独立上下文与忙时锁）"""
    try:
        from nanobot_config import get_nanobot_agent_config

        dingtalk_cfg = get_nanobot_agent_config().get("dingtalk") or {}
        return bool(dingtalk_cfg.get("group_user_isolation"))
    except Exception:
        return False


def is_dingtalk_group_chat(chat_id: str) -> bool:
    """是否为钉钉群聊会话"""
    return str(chat_id).startswith("group:")


def dingtalk_busy_scope_key(channel: str, chat_id: str, sender_id: str) -> str:
    """钉钉忙时锁作用域：群聊按人隔离时为 group+sender，否则整群共享"""
    cid = str(chat_id)
    if channel == "dingtalk" and is_dingtalk_group_chat(cid) and is_dingtalk_group_user_isolation():
        return f"{channel}:{cid}:{sender_id}"
    return f"{channel}:{cid}"


def should_apply_dingtalk_quote_reply(metadata: dict[str, Any] | None) -> bool:
    """是否对出站消息套用群聊引用回复格式（流式片段等跳过）"""
    meta = metadata or {}
    if meta.get("_dingtalk_quote_applied"):
        return False
    if meta.get("_stream_delta") or meta.get("_stream_end") or meta.get("_progress"):
        return False
    if meta.get("_dingtalk_skip_quote"):
        return False
    return True


def _is_markdown_table_separator(line: str) -> bool:
    """判断是否为 Markdown 表分隔行（如 |---|---|）"""
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    if not cells:
        return False
    return all(re.fullmatch(r":?-{3,}:?", c or "") is not None for c in cells)


def _split_markdown_table_row(line: str) -> list[str]:
    """拆分 Markdown 表一行单元格"""
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _markdown_table_to_html(rows: list[str]) -> str:
    """将一组 Markdown 表行转为 HTML table"""
    import html as html_lib

    if len(rows) < 2 or not _is_markdown_table_separator(rows[1]):
        return "\n".join(rows)
    headers = _split_markdown_table_row(rows[0])
    body_rows = [_split_markdown_table_row(r) for r in rows[2:]]
    parts = [
        "<table>",
        "<tr>" + "".join(f"<th>{html_lib.escape(h)}</th>" for h in headers) + "</tr>",
    ]
    for cells in body_rows:
        # 列数不足时补空，超出则截断到表头列数
        n = len(headers)
        padded = (cells + [""] * n)[:n]
        parts.append(
            "<tr>" + "".join(f"<td>{html_lib.escape(c)}</td>" for c in padded) + "</tr>"
        )
    parts.append("</table>")
    return "\n".join(parts)


def convert_markdown_tables_to_html(text: str) -> str:
    """将用户可见回复中的 GFM Markdown 表转为 HTML <table>（钉钉等端更易展示）"""
    if not text or "|" not in text:
        return text
    # 已有 HTML 表则仍转换其余 Markdown 表块
    lines = text.splitlines()
    out: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if line.strip().startswith("|"):
            block = [line]
            j = i + 1
            while j < n and lines[j].strip().startswith("|"):
                block.append(lines[j])
                j += 1
            if len(block) >= 2 and _is_markdown_table_separator(block[1]):
                out.append(_markdown_table_to_html(block))
            else:
                out.extend(block)
            i = j
            continue
        out.append(line)
        i += 1
    return "\n".join(out)


def format_user_visible_reply(body: str) -> str:
    """过滤用户可见回复中的 COT/工具/SQL/canary 泄露（cot_protocol.C1 / agent.C4 / agent.C9）"""
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))
    from prompt_guard import guard_outbound_reply

    cleaned = guard_outbound_reply(body)
    return convert_markdown_tables_to_html(cleaned)


def format_dingtalk_group_quote_reply(sender_name: str, question: str, body: str) -> str:
    """钉钉群聊引用回复：上方为提问人+原问题，下方为机器人正文"""
    prompts = load_operations_agent_prompts()
    sender = sender_name.strip() or "用户"
    q = question.strip()
    if not q:
        return format_user_visible_reply(body.strip())
    header_tpl = str(prompts.get("dingtalk_group_quote_header") or "{sender_name}({sender_name}):").strip()
    quote_tpl = str(prompts.get("dingtalk_group_quote_line") or "> {question}").strip()
    header = header_tpl.format(sender_name=sender, question=q)
    quote = quote_tpl.format(sender_name=sender, question=q)
    return f"{header}\n{quote}\n\n{format_user_visible_reply(body.strip())}"


def wrap_dingtalk_outbound_content(
    body: str,
    *,
    chat_id: str,
    sender_name: str = "",
    question: str = "",
    metadata: dict[str, Any] | None = None,
) -> str:
    """群聊出站消息统一套用引用回复；单聊保持原样"""
    pipeline_trace(
        "outbound.wrap.start",
        chat_id=chat_id,
        body_len=len(body or ""),
        question=question,
    )
    if not is_dingtalk_group_chat(chat_id):
        wrapped = format_user_visible_reply(body)
        pipeline_trace("outbound.wrap.done", chat_id=chat_id, reply_len=len(wrapped), quote=False)
        return wrapped
    if not should_apply_dingtalk_quote_reply(metadata):
        wrapped = format_user_visible_reply(body)
        pipeline_trace("outbound.wrap.done", chat_id=chat_id, reply_len=len(wrapped), quote=False)
        return wrapped
    meta = metadata or {}
    sender = sender_name.strip() or str(meta.get("sender_name") or "").strip()
    q = question.strip() or str(meta.get("dingtalk_quote_question") or "").strip()
    if not sender or not q:
        wrapped = format_user_visible_reply(body)
        pipeline_trace("outbound.wrap.done", chat_id=chat_id, reply_len=len(wrapped), quote=False)
        return wrapped
    wrapped = format_dingtalk_group_quote_reply(sender, q, body)
    pipeline_trace("outbound.wrap.done", chat_id=chat_id, reply_len=len(wrapped), quote=True)
    return wrapped


def build_dingtalk_busy_reply_content(
    eta_seconds: int,
    *,
    chat_id: str,
    sender_name: str = "",
    question: str = "",
) -> str:
    """生成钉钉忙时回复（群聊自动引用提问人与新问题）"""
    body = load_dingtalk_busy_reply(eta_seconds)
    return wrap_dingtalk_outbound_content(
        body,
        chat_id=chat_id,
        sender_name=sender_name,
        question=question,
    )


# ---------------------------------------------------------------------------
# 钉钉阶段进度（方案二：单条进度发新撤旧，终态只留纯答案）
# ---------------------------------------------------------------------------

DINGTALK_PROGRESS_STAGES = ("received", "searching", "summarizing")

_dingtalk_progress_scope: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "dingtalk_progress_scope", default=None
)
_dingtalk_channel_ref: dict[str, Any] = {"ch": None}


@dataclass
class DingTalkProgressState:
    """单个钉钉 turn 的进度气泡状态（最多保留一条可见进度；pending 供终态补撤）"""

    chat_id: str
    stage: str | None = None
    process_query_key: str | None = None
    pending_recall_keys: list[str] = field(default_factory=list)
    sender_name: str = ""
    last_sent_at: float = 0.0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


_dingtalk_progress_states: dict[str, DingTalkProgressState] = {}


def is_dingtalk_progress_enabled() -> bool:
    """是否启用钉钉阶段进度气泡"""
    try:
        from nanobot_config import get_nanobot_agent_config

        dingtalk_cfg = get_nanobot_agent_config().get("dingtalk") or {}
        return bool(dingtalk_cfg.get("progress_enabled", True))
    except Exception:
        return True


def register_dingtalk_channel(channel: Any) -> None:
    """登记钉钉 Channel 实例，供进度发送/撤回直连 OpenAPI"""
    if channel is not None:
        _dingtalk_channel_ref["ch"] = channel


def get_dingtalk_channel() -> Any | None:
    """当前已登记的钉钉 Channel"""
    return _dingtalk_channel_ref.get("ch")


def bind_dingtalk_progress_scope(session_key: str) -> contextvars.Token:
    """绑定当前协程的钉钉进度作用域（最终出站前据此撤回进度）"""
    return _dingtalk_progress_scope.set(session_key)


def reset_dingtalk_progress_scope(token: contextvars.Token) -> None:
    """复位进度作用域 ContextVar"""
    _dingtalk_progress_scope.reset(token)


def get_dingtalk_progress_scope() -> str | None:
    """读取当前协程绑定的进度 session_key"""
    return _dingtalk_progress_scope.get()


def resolve_dingtalk_progress_session_key(
    chat_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> str | None:
    """解析进度作用域：优先 ContextVar，其次按 chat_id / sender 反查（出站协程可能丢 ContextVar）"""
    scope = get_dingtalk_progress_scope()
    if scope:
        return scope
    cid = str(chat_id or "").strip()
    if not cid:
        return None
    matches = [sk for sk, st in _dingtalk_progress_states.items() if st.chat_id == cid]
    if not matches:
        return None
    if len(matches) == 1:
        return matches[0]
    meta = metadata or {}
    sender_id = str(meta.get("sender_id") or "").strip()
    if sender_id:
        for sk in matches:
            if sk.endswith(f":{sender_id}") or sk.endswith(sender_id):
                return sk
    return matches[-1]


def dingtalk_chat_id_from_session_key(session_key: str) -> str | None:
    """从 dingtalk session_key 解析出站用的 chat_id"""
    key = str(session_key or "")
    if not key.startswith("dingtalk:"):
        return None
    rest = key[len("dingtalk:") :]
    if rest.startswith("group:"):
        parts = rest.split(":")
        if len(parts) >= 2:
            return f"group:{parts[1]}"
        return rest
    return rest or None


def load_dingtalk_progress_templates() -> dict[str, str]:
    """读取钉钉进度阶段文案模板"""
    raw = load_operations_agent_prompts().get("dingtalk_progress") or {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v).strip() for k, v in raw.items() if str(v).strip()}


def load_dingtalk_progress_text(
    stage: str,
    *,
    sender_name: str = "",
    eta_seconds: int | None = None,
) -> str:
    """按阶段生成进度文案（禁止拼进最终答案）；带 @用户名"""
    display_name = str(sender_name or "").strip() or "用户"
    defaults = {
        "received": "@{sender_name}，请稍等，当前进程：已收到，开始处理…",
        "searching": "@{sender_name}，请稍等，当前进程：正在检索运营数据…",
        "summarizing": "@{sender_name}，请稍等，当前进程：正在整理答复…",
    }
    templates = load_dingtalk_progress_templates()
    template = templates.get(stage) or defaults.get(stage) or ""
    if not template:
        return ""
    if eta_seconds is None:
        eta_seconds = _dingtalk_busy_eta_config().get("default", 60)
    eta_seconds = max(5, int(eta_seconds))
    try:
        return template.format(sender_name=display_name, eta_seconds=eta_seconds)
    except (KeyError, ValueError):
        return template


def dingtalk_progress_template_snippets() -> list[str]:
    """进度模板中的特征短句（用于断言最终正文不含进度句）"""
    snippets: list[str] = []
    for stage in DINGTALK_PROGRESS_STAGES:
        text = load_dingtalk_progress_text(stage, sender_name="测", eta_seconds=60)
        if not text:
            continue
        # 去掉可变 ETA / @名后取稳定子串
        stable = re.sub(r"@\S+", "", text)
        stable = re.sub(r"\d+", "", stable)
        stable = re.sub(r"\s+", "", stable)
        if len(stable) >= 4:
            snippets.append(stable[:16])
        snippets.append(text.split("（")[0].strip() or text[:8])
    # 固定关键词兜底
    snippets.extend(
        [
            "正在检索运营数据",
            "正在整理答复",
            "已收到，开始处理",
            "请稍等，当前进程",
        ]
    )
    return [s for s in dict.fromkeys(snippets) if s]


def final_reply_contains_progress_phrase(content: str) -> bool:
    """最终用户可见正文是否误含进度模板句"""
    body = str(content or "")
    if not body:
        return False
    for phrase in (
        "正在检索运营数据",
        "正在整理答复",
        "已收到，开始处理",
        "请稍等，当前进程",
    ):
        if phrase in body:
            return True
    return False


def clear_dingtalk_progress_state(session_key: str | None = None) -> None:
    """清理进度状态（测试或 turn 结束兜底）"""
    if session_key is None:
        _dingtalk_progress_states.clear()
        return
    _dingtalk_progress_states.pop(session_key, None)


async def dingtalk_send_progress_message(chat_id: str, content: str) -> str | None:
    """发送进度 Markdown，返回 processQueryKey；失败返回 None"""
    channel = get_dingtalk_channel()
    if channel is None or not content.strip():
        return None
    send_fn = getattr(channel, "send_markdown_returning_key", None)
    if send_fn is None:
        return None
    try:
        key = await send_fn(chat_id, content.strip())
        return str(key) if key else None
    except Exception:
        pipeline_trace(
            "dingtalk.progress.send_error",
            chat_id=chat_id,
            content_len=len(content),
        )
        return None


async def dingtalk_recall_messages(chat_id: str, process_query_keys: list[str]) -> bool:
    """撤回钉钉机器人消息（群聊/单聊按 chat_id 分流）"""
    keys = [k for k in process_query_keys if k]
    if not keys:
        return True
    channel = get_dingtalk_channel()
    if channel is None:
        return False
    recall_fn = getattr(channel, "recall_robot_messages", None)
    if recall_fn is None:
        return False
    try:
        return bool(await recall_fn(chat_id, keys))
    except Exception:
        pipeline_trace(
            "dingtalk.progress.recall_error",
            chat_id=chat_id,
            keys=",".join(keys),
        )
        return False


async def dingtalk_recall_messages_with_retry(
    chat_id: str,
    process_query_keys: list[str],
    *,
    delays_sec: tuple[float, ...] = (0.6, 1.2, 2.0),
    min_age_sec: float = 0.8,
    sent_at: float = 0.0,
) -> bool:
    """
    撤回消息；刚发出的进度气泡钉钉侧可能尚未可撤（报「不是消息的发送者」），
    故先等满 min_age，再按 delays 退避重试。
    """
    keys = [k for k in process_query_keys if k]
    if not keys:
        return True
    if sent_at > 0:
        wait = min_age_sec - (time.monotonic() - sent_at)
        if wait > 0:
            await asyncio.sleep(wait)
    ok = await dingtalk_recall_messages(chat_id, keys)
    if ok:
        return True
    for i, delay in enumerate(delays_sec, start=1):
        pipeline_trace(
            "dingtalk.progress.recall_retry",
            chat_id=chat_id,
            attempt=i,
            delay_sec=delay,
            key_count=len(keys),
        )
        await asyncio.sleep(delay)
        ok = await dingtalk_recall_messages(chat_id, keys)
        if ok:
            return True
    return False


async def dingtalk_progress_set_stage(
    session_key: str,
    chat_id: str,
    stage: str,
    *,
    eta_seconds: int | None = None,
    sender_name: str | None = None,
) -> None:
    """切换进度阶段：先撤旧进度再发新文案，全程最多一条进度气泡"""
    if not is_dingtalk_progress_enabled():
        return
    if stage not in DINGTALK_PROGRESS_STAGES:
        return
    sk = str(session_key or "").strip()
    cid = str(chat_id or "").strip()
    if not sk or not cid:
        return

    state = _dingtalk_progress_states.get(sk)
    if state is None:
        state = DingTalkProgressState(chat_id=cid)
        _dingtalk_progress_states[sk] = state
    else:
        state.chat_id = cid
    if sender_name is not None and str(sender_name).strip():
        state.sender_name = str(sender_name).strip()

    async with state.lock:
        if state.stage == stage:
            return
        text = load_dingtalk_progress_text(
            stage,
            sender_name=state.sender_name,
            eta_seconds=eta_seconds,
        )
        if not text:
            return

        old_key = state.process_query_key
        if old_key:
            ok = await dingtalk_recall_messages_with_retry(
                cid,
                [old_key],
                delays_sec=(0.5, 1.0),
                min_age_sec=0.5,
                sent_at=state.last_sent_at,
            )
            pipeline_trace(
                "dingtalk.progress.recall_old",
                session_key=sk,
                progress_stage=stage,
                ok=ok,
            )
            if not ok and old_key not in state.pending_recall_keys:
                # 撤旧失败时保留 key，终态一并撤回
                state.pending_recall_keys.append(old_key)
            state.process_query_key = None

        new_key = await dingtalk_send_progress_message(cid, text)
        state.stage = stage
        state.process_query_key = new_key
        state.last_sent_at = time.monotonic()
        pipeline_trace(
            "dingtalk.progress.stage",
            session_key=sk,
            chat_id=cid,
            progress_stage=stage,
            has_key=bool(new_key),
            sender_name=state.sender_name or "",
        )


async def dingtalk_progress_finalize(session_key: str) -> None:
    """终态：撤回当前及未成功撤回的进度气泡并清理状态（不发送答案）"""
    sk = str(session_key or "").strip()
    if not sk:
        return
    state = _dingtalk_progress_states.get(sk)
    if state is None:
        return

    async with state.lock:
        cid = state.chat_id
        keys: list[str] = []
        for k in state.pending_recall_keys:
            if k and k not in keys:
                keys.append(k)
        if state.process_query_key and state.process_query_key not in keys:
            keys.append(state.process_query_key)
        sent_at = state.last_sent_at
        if keys:
            ok = await dingtalk_recall_messages_with_retry(
                cid,
                keys,
                delays_sec=(0.6, 1.2, 2.0),
                min_age_sec=0.8,
                sent_at=sent_at,
            )
            pipeline_trace(
                "dingtalk.progress.finalize",
                session_key=sk,
                chat_id=cid,
                ok=ok,
                key_count=len(keys),
            )
            if not ok:
                # 撤回失败仍继续发最终答案；可能残留进度气泡
                pipeline_trace(
                    "dingtalk.progress.finalize_warn",
                    session_key=sk,
                    note="recall_failed_keep_answer",
                )
        state.process_query_key = None
        state.stage = None
        state.pending_recall_keys.clear()
        state.last_sent_at = 0.0
    _dingtalk_progress_states.pop(sk, None)


def get_tool_description(tool_key: str, fallback: str) -> str:
    """从 prompt.yaml 读取工具描述"""
    prompts = load_operations_agent_prompts()
    desc = prompts.get("tool_descriptions", {}).get(tool_key, "")
    return desc.strip() or fallback


def _normalize_question(kwargs: dict[str, Any]) -> str:
    question = str(kwargs.get("question") or kwargs.get("query") or "").strip()
    if not question:
        raise ValueError("错误：问题不能为空（参数 question 或 query）")
    return question


@tool_parameters(_QUESTION_SCHEMA)
class AgenticSearchTool(Tool):
    """Agentic Search 智能检索与跨源编排"""

    @property
    def name(self) -> str:
        return "agentic_search"

    @property
    def description(self) -> str:
        return get_tool_description(
            "agentic_search",
            "Agentic Search：自动规划、多轮检索、RAG+SQL 跨源查询与证据汇总。",
        )

    @property
    def read_only(self) -> bool:
        return True

    async def execute(self, **kwargs: Any) -> str:
        question = _normalize_question(kwargs)
        started = time.monotonic()
        # B2：同轮相似 agentic_search 硬拦截
        from dead_loop_detector import check_agentic_search_turn_fence
        from nanobot_config import get_nanobot_agent_config

        nb_cfg = get_nanobot_agent_config()
        if not bool(nb_cfg.get("agentic_search_once_per_turn", True)):
            blocked = None
        else:
            threshold = float(nb_cfg.get("agentic_search_once_similarity", 0.85))
            blocked = check_agentic_search_turn_fence(
                question,
                similarity_threshold=threshold,
            )
        if blocked:
            pipeline_trace(
                "tool.agentic_search.fenced",
                question=question,
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
            # 同轮重复相似检索：直接 Abort，避免模型吞护栏文案后继续空转
            from dead_loop_detector import DeadLoopAbort, get_dead_loop_user_abort_message

            raise DeadLoopAbort(get_dead_loop_user_abort_message())

        pipeline_trace("tool.agentic_search.start", question=question)

        def _run() -> str:
            from agentic_search import agentic_search
            from dead_loop_detector import note_ops_evidence_from_tool_output

            _, tool_output, _ = agentic_search(question)
            # 有效证据打标 +【检索充分】前缀，供同轮禁绕路护栏使用
            return note_ops_evidence_from_tool_output(tool_output)

        try:
            result = await run_in_traced_thread(_run, create_span=False)
        except Exception as exc:
            pipeline_trace(
                "tool.agentic_search.error",
                question=question,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                error=str(exc),
            )
            raise
        pipeline_trace(
            "tool.agentic_search.done",
            question=question,
            elapsed_ms=int((time.monotonic() - started) * 1000),
            result_len=len(result or ""),
        )
        return result


@tool_parameters(_QUESTION_SCHEMA)
class SearchNativeRagTool(Tool):
    """美团运营知识库检索"""

    @property
    def name(self) -> str:
        return "search_native_rag"

    @property
    def description(self) -> str:
        return get_tool_description(
            "search_native_rag",
            "检索美团运营知识库报表数据，适用于商品、流量、交易、服务类导出问题。",
        )

    @property
    def read_only(self) -> bool:
        return True

    async def execute(self, **kwargs: Any) -> str:
        question = _normalize_question(kwargs)

        def _run() -> str:
            rag_qa = get_rag_qa_module()
            rag_qa.warmup_models(include_rerank=True)
            results = rag_qa.search(question, return_trace=False)
            if not results:
                return "知识库未检索到与问题相关的片段。"
            context = rag_qa.build_context(results)
            citations = rag_qa.format_citations(results)
            return (
                f"===知识库参考片段===\n{context}\n\n"
                f"===引用来源===\n{citations}"
            )

        return await asyncio.to_thread(_run)


@tool_parameters(_QUESTION_SCHEMA)
class QueryOperationsDbTool(Tool):
    """operationsdb 订单库 SQL 查询"""

    @property
    def name(self) -> str:
        return "query_operations_db"

    @property
    def description(self) -> str:
        return get_tool_description(
            "query_operations_db",
            "查询 operationsdb MySQL 订单库，适用于订单号、退款、售后、聚合统计。",
        )

    @property
    def read_only(self) -> bool:
        return True

    async def execute(self, **kwargs: Any) -> str:
        question = _normalize_question(kwargs)

        def _run() -> str:
            sql_vanna = get_sql_vanna_module()
            try:
                vn = get_vanna_instance()
                output = sql_vanna.query_database(vn, question)
            except sql_vanna.DatabaseUnavailableError as exc:
                return exc.user_message
            except Exception as exc:
                if sql_vanna.is_mysql_connection_error(exc):
                    return sql_vanna.get_db_unavailable_reply()
                raise
            if sql_vanna.is_db_unavailable_output(output) is True:
                return output
            return f"===订单库查询结果===\n{output}"

        return await asyncio.to_thread(_run)


_COMPRESS_SCHEMA = {
    "type": "object",
    "properties": {
        "suggested_ratio": {
            "type": "number",
            "description": "建议压缩率 0~1；与兜底偏差过大时按兜底执行",
        },
        "target_tier": {
            "type": "string",
            "description": "目标档 C1/C2/C3，可选",
        },
        "session_key": {
            "type": "string",
            "description": "会话键；默认由运行时注入",
        },
    },
    "required": [],
}

_RECALL_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "需要回溯的当前问题或线索",
        },
        "question": {
            "type": "string",
            "description": "与 query 同义",
        },
        "session_key": {
            "type": "string",
            "description": "会话键；默认由运行时注入",
        },
    },
    "required": [],
}

_session_key_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "ops_session_key", default=""
)


def set_current_session_key(session_key: str) -> contextvars.Token:
    """设置当前会话键（主路径注入）。"""
    return _session_key_var.set(session_key or "")


def reset_current_session_key(token: contextvars.Token) -> None:
    """重置会话键。"""
    _session_key_var.reset(token)


def _current_session_key() -> str:
    return _session_key_var.get() or ""


@tool_parameters(_COMPRESS_SCHEMA)
class CompressContextTool(Tool):
    """ACM 主动上下文压缩：立即 ack 排队，不阻塞业务工具。"""

    @property
    def name(self) -> str:
        return "compress_context"

    @property
    def description(self) -> str:
        return get_tool_description(
            "compress_context",
            "主动上下文压缩（ACM）。立即返回已排队，不阻塞本轮业务工具。",
        )

    @property
    def read_only(self) -> bool:
        return False

    async def execute(self, **kwargs: Any) -> str:
        import context_compress as cc

        session_key = str(kwargs.get("session_key") or _current_session_key() or "default")
        ratio = kwargs.get("suggested_ratio")
        tier = kwargs.get("target_tier")
        topic_sig = ""
        try:
            state = _ir.get_dialogue_state(session_key)
            topic_sig = cc.build_topic_signature(
                getattr(state, "active_task", "") or getattr(state, "last_question", "") or "",
                getattr(state, "slots", None) or {},
            )
            intent_type = str(getattr(state, "active_intent", "") or "")
        except Exception:
            intent_type = ""
        result = cc.request_acm_compress(
            session_key,
            suggested_ratio=float(ratio) if ratio is not None else None,
            topic_sig=topic_sig,
            intent_type=intent_type,
            target_tier=str(tier) if tier else None,
        )
        pipeline_trace(
            "tool.compress_context",
            status=result.get("status"),
            queued=result.get("queued"),
            reason=result.get("reason"),
        )
        return json.dumps(result, ensure_ascii=False)


@tool_parameters(_RECALL_SCHEMA)
class RecallUnloadedMemoryTool(Tool):
    """按需召回已卸载会话记忆（两段协议）。"""

    @property
    def name(self) -> str:
        return "recall_unloaded_memory"

    @property
    def description(self) -> str:
        return get_tool_description(
            "recall_unloaded_memory",
            "按需召回已卸载的会话记忆；限条限 token；禁止卸后立刻全量召回。",
        )

    @property
    def read_only(self) -> bool:
        return True

    async def execute(self, **kwargs: Any) -> str:
        import context_compress as cc

        session_key = str(kwargs.get("session_key") or _current_session_key() or "default")
        query = str(kwargs.get("query") or kwargs.get("question") or "").strip()
        result = cc.recall_unloaded_memory(session_key, query)
        pipeline_trace(
            "tool.recall_unloaded_memory",
            status=result.get("status"),
            stage=result.get("stage"),
            n=len(result.get("chunks") or []),
        )
        return json.dumps(result, ensure_ascii=False)


def build_operations_tools() -> list[Tool]:
    """构建业务工具实例（含上下文压缩）"""
    return [
        AgenticSearchTool(),
        SearchNativeRagTool(),
        QueryOperationsDbTool(),
        CompressContextTool(),
        RecallUnloadedMemoryTool(),
    ]


def register_operations_tools(registry: Any, *, agent_mode: bool = True) -> list[str]:
    """向 nanobot ToolRegistry 注册业务工具

    agent_mode=True（默认）时注册 agentic_search + 上下文压缩工具。
    agent_mode=False 时注册全部工具，供调试与单元测试直连后端。
    """
    if agent_mode:
        tools: list[Tool] = [
            AgenticSearchTool(),
            CompressContextTool(),
            RecallUnloadedMemoryTool(),
        ]
    else:
        tools = build_operations_tools()
    names: list[str] = []
    for tool in tools:
        registry.register(tool)
        names.append(tool.name)
    install_weather_route_guards(registry)
    return names


def warmup_backends(include_rerank: bool = True, warmup_sql: bool = True) -> None:
    """启动时预热 RAG（模型+索引）与 SQL（连接+共享 rerank），避免首问冷启动"""
    rag_qa = get_rag_qa_module()
    rag_qa.warmup_models(include_rerank=include_rerank, include_index=True)
    if not warmup_sql:
        print("已跳过订单库/SQL 预热（首次 SQL 查询时再加载）", flush=True)
        return
    try:
        # 预热：建连 + ensure_trained + 复用 rag embedding 单例
        get_vanna_instance()
        sql_vanna = get_sql_vanna_module()
        # Schema Linking CrossEncoder（路径相同时即 RAG rerank 单例）
        if include_rerank and hasattr(sql_vanna, "get_schema_reranker"):
            sql_vanna.get_schema_reranker()
        print("订单库/SQL 后端预热完成", flush=True)
    except Exception as exc:
        sql_vanna = get_sql_vanna_module()
        if hasattr(sql_vanna, "DatabaseUnavailableError") and isinstance(
            exc, sql_vanna.DatabaseUnavailableError
        ):
            print(f"警告: {exc.user_message}", flush=True)
        else:
            print(f"警告: 订单库后端未就绪，SQL 工具暂不可用: {exc}")
