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
import importlib.util
import re
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from nanobot.agent.tools.base import Tool, tool_parameters

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROMPT_YAML_PATH = PROJECT_ROOT / "prompt.yaml"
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
    """Vanna 实例单例（含 ensure_trained）"""
    global _vanna_instance
    if _vanna_instance is None:
        sql_vanna = get_sql_vanna_module()
        _vanna_instance = sql_vanna.build_vanna()
        sql_vanna.ensure_trained(_vanna_instance)
    return _vanna_instance


def load_operations_agent_prompts() -> dict[str, Any]:
    """读取 prompt.yaml -> operations_agent"""
    with PROMPT_YAML_PATH.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data.get("operations_agent", {})


def _dingtalk_busy_eta_config() -> dict[str, int]:
    """读取钉钉忙时 ETA 配置（秒）"""
    raw = load_operations_agent_prompts().get("dingtalk_busy_eta_seconds") or {}
    if not isinstance(raw, dict):
        return {"default": 60, "agentic_search": 90, "search_native_rag": 45, "query_operations_db": 50, "simple": 30}
    out: dict[str, int] = {}
    for key, value in raw.items():
        try:
            out[str(key)] = max(5, int(value))
        except (TypeError, ValueError):
            continue
    return out or {"default": 60, "agentic_search": 90, "search_native_rag": 45, "query_operations_db": 50, "simple": 30, "amap_mcp": 45}


# 地图类问题意图识别（须调用高德 MCP）
_MAP_QUERY_HINTS = (
    "地图",
    "路线",
    "导航",
    "步行",
    "骑行",
    "驾车",
    "公交",
    "地铁",
    "POI",
    "地址",
    "周边",
    "附近",
    "店铺",
    "便利店",
    "怎么走",
    "多久",
    "距离",
    "景点",
    "旅游",
    "攻略",
    "一日游",
    "竞品",
    "坐标",
    "公里",
    "位置",
    "在哪里",
    "在什么地方",
    "在哪边",
    "什么地方",
    "换乘",
    "打车",
    "配送路线",
    "到店",
    "外滩",
    "豫园",
    "迪士尼",
)
_WEATHER_ONLY_HINTS = (
    "天气",
    "降雨",
    "下雨",
    "带伞",
    "温度",
    "风力",
    "降温",
    "高温",
    "预报",
)
_ADDRESS_PATTERN = re.compile(
    r"(?:\d+号|[\u4e00-\u9fff]{1,12}(?:路|街|巷|弄|公路|大道))"
)

AMAP_MCP_NUDGE = (
    "【系统约束】本题涉及地图/位置/POI/路线/周边店铺，你必须在本轮先调用高德地图 MCP"
    "（mcp_amap-maps_*，如 maps_geo、maps_around_search、maps_text_search、"
    "maps_direction_* 等）获取真实数据后再回答，禁止凭记忆编造地址、店名或路线。"
)
AMAP_MCP_RETRY_MESSAGE = (
    "【系统约束】你上一轮未调用高德地图 MCP 就回答了地图类问题。"
    "请立即调用 mcp_amap-maps_* 查询真实 POI/路线后再重新回答用户，禁止编造。"
)
OPS_NO_AMAP_NUDGE = (
    "【系统约束】本题仅查运营报表/服务/评价/流量/类目等数据，未涉及地理位置、"
    "POI、周边、路线或导航，禁止调用高德地图 MCP（mcp_amap-maps_*），"
    "只调用 agentic_search 获取证据后再回答。"
)
MAX_AMAP_ENFORCE_RETRIES = 1


def requires_amap_mcp(question: str) -> bool:
    """判断用户问题是否须在本轮调用高德地图 MCP"""
    q = question.strip()
    if not q:
        return False
    has_map_hint = any(h in q for h in _MAP_QUERY_HINTS)
    has_address = bool(_ADDRESS_PATTERN.search(q))
    if not has_map_hint and not has_address:
        return False
    has_weather = any(h in q for h in _WEATHER_ONLY_HINTS)
    if has_weather and not has_map_hint and not has_address:
        return False
    return True


def forbids_amap_mcp(question: str) -> bool:
    """纯运营/RAG 问题且无地图意图时，禁止调用高德 MCP"""
    if requires_amap_mcp(question):
        return False
    q = question.strip()
    if not q:
        return False
    ops_hints = (
        "报表",
        "服务",
        "评价",
        "流量",
        "类目",
        "SKU",
        "销售额",
        "订单",
        "曝光",
        "转化",
        "动销",
        "退款",
        "售后",
        "热销",
        "成交",
        "客单价",
        "访客",
        "入店",
        "差评",
        "好评",
        "配送",
        "问题订单",
        "商品销售",
        "门店成交",
    )
    return any(h in q for h in ops_hints)


def augment_message_for_amap(question: str) -> str:
    """为地图类问题追加高德 MCP 强制调用提示"""
    q = question.strip()
    if AMAP_MCP_NUDGE in q:
        return q
    return f"{q}\n\n{AMAP_MCP_NUDGE}"


def augment_message_ops_no_amap(question: str) -> str:
    """纯运营报表问题追加禁止高德 MCP 提示"""
    q = question.strip()
    if OPS_NO_AMAP_NUDGE in q:
        return q
    return f"{q}\n\n{OPS_NO_AMAP_NUDGE}"


def build_amap_retry_message() -> str:
    """地图类问题未调 MCP 时的会话内重试提示"""
    return AMAP_MCP_RETRY_MESSAGE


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


def estimate_dingtalk_query_seconds(question: str) -> int:
    """根据问题内容估算当前问题总查询耗时（秒）"""
    cfg = _dingtalk_busy_eta_config()
    q = question.strip()
    if not q:
        return cfg.get("default", 60)
    sql_hints = ("订单", "退款", "售后", "统计", "销售额", "销量", "数量", "订单号", "SKU")
    rag_hints = ("曝光", "流量", "动销", "类目", "报表", "趋势", "转化", "入店")
    if requires_amap_mcp(q) and not any(h in q for h in sql_hints + rag_hints):
        return cfg.get("amap_mcp", cfg.get("default", 60))
    if any(h in q for h in sql_hints):
        return cfg.get("agentic_search", cfg.get("default", 60))
    if any(h in q for h in rag_hints):
        return cfg.get("search_native_rag", cfg.get("default", 60))
    if len(q) <= 12:
        return cfg.get("simple", cfg.get("default", 60))
    return cfg.get("default", 60)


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


def format_user_visible_reply(body: str) -> str:
    """过滤用户可见回复中的 COT/工具/SQL 泄露（cot_protocol.C1 / agent.C4）"""
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from harness.verify.cot_agent import sanitize_user_reply

    return sanitize_user_reply(body)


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
    if not is_dingtalk_group_chat(chat_id):
        return format_user_visible_reply(body)
    if not should_apply_dingtalk_quote_reply(metadata):
        return format_user_visible_reply(body)
    meta = metadata or {}
    sender = sender_name.strip() or str(meta.get("sender_name") or "").strip()
    q = question.strip() or str(meta.get("dingtalk_quote_question") or "").strip()
    if not sender or not q:
        return format_user_visible_reply(body)
    return format_dingtalk_group_quote_reply(sender, q, body)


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
        from agentic_search import agentic_search

        _, tool_output, _ = await asyncio.to_thread(agentic_search, question)
        return tool_output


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
            vn = get_vanna_instance()
            output = sql_vanna.query_database(vn, question)
            return f"===订单库查询结果===\n{output}"

        return await asyncio.to_thread(_run)


def build_operations_tools() -> list[Tool]:
    """构建三业务工具实例"""
    return [
        AgenticSearchTool(),
        SearchNativeRagTool(),
        QueryOperationsDbTool(),
    ]


def register_operations_tools(registry: Any, *, agent_mode: bool = True) -> list[str]:
    """向 nanobot ToolRegistry 注册业务工具

    agent_mode=True（默认）时仅注册 agentic_search，避免 LLM 绕过跨源编排直连底层工具。
    agent_mode=False 时注册全部三工具，供调试与单元测试直连后端。
    """
    tools = [AgenticSearchTool()] if agent_mode else build_operations_tools()
    names: list[str] = []
    for tool in tools:
        registry.register(tool)
        names.append(tool.name)
    return names


def warmup_backends(include_rerank: bool = True, warmup_sql: bool = True) -> None:
    """启动时预热 RAG；SQL 可选预热（连接失败时不阻塞助手启动）"""
    rag_qa = get_rag_qa_module()
    rag_qa.warmup_models(include_rerank=include_rerank)
    if not warmup_sql:
        return
    try:
        get_vanna_instance()
    except Exception as exc:
        print(f"警告: 订单库后端未就绪，SQL 工具暂不可用: {exc}")
