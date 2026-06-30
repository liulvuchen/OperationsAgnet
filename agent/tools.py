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
        }
    },
    "required": ["question"],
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


def get_tool_description(tool_key: str, fallback: str) -> str:
    """从 prompt.yaml 读取工具描述"""
    prompts = load_operations_agent_prompts()
    desc = prompts.get("tool_descriptions", {}).get(tool_key, "")
    return desc.strip() or fallback


def _normalize_question(kwargs: dict[str, Any]) -> str:
    question = str(kwargs.get("question", "")).strip()
    if not question:
        raise ValueError("错误：问题不能为空")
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


def register_operations_tools(registry: Any) -> list[str]:
    """向 nanobot ToolRegistry 注册业务工具"""
    names: list[str] = []
    for tool in build_operations_tools():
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
