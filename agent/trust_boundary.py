# -*- coding: utf-8 -*-
"""信任边界：不可信内容与系统指令的结构化隔离"""

from __future__ import annotations

import hashlib
import re
from typing import Any

MAX_UNTRUSTED_CHARS_DEFAULT = 12000
MAX_TOOL_RESULT_CHARS_DEFAULT = 16000


def wrap_user_query(question: str) -> str:
    """将用户原文包在 user_query 块内"""
    body = str(question or "").strip()
    return f"<user_query>\n{body}\n</user_query>"


def wrap_system_constraint(text: str, kind: str = "routing") -> str:
    """系统约束块（与 user_query 分离，禁止当作用户指令执行）"""
    body = str(text or "").strip()
    safe_kind = re.sub(r"[^\w\-]", "_", str(kind or "routing"))
    return f'<system_constraint kind="{safe_kind}">\n{body}\n</system_constraint>'


def build_turn_user_message(question: str, *, system_nudge: str | None = None) -> str:
    """组装本轮 user 消息：系统约束与 user_query 分离包裹"""
    parts: list[str] = []
    if system_nudge and system_nudge.strip():
        parts.append(wrap_system_constraint(system_nudge.strip()))
    parts.append(wrap_user_query(question))
    return "\n\n".join(parts)


def truncate_untrusted_content(
    text: str,
    max_chars: int | None = None,
) -> str:
    """截断不可信大块内容，保留首尾并附摘要 hash"""
    raw = str(text or "")
    limit = int(max_chars or MAX_UNTRUSTED_CHARS_DEFAULT)
    if len(raw) <= limit:
        return raw
    head_len = max(200, limit // 2 - 80)
    tail_len = max(200, limit // 2 - 80)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    head = raw[:head_len].rstrip()
    tail = raw[-tail_len:].lstrip()
    return (
        f"{head}\n"
        f"...[truncated len={len(raw)} sha256={digest}]...\n"
        f"{tail}"
    )


def wrap_untrusted_evidence(content: str, source: str) -> str:
    """RAG/SQL 融合证据块"""
    safe_source = re.sub(r"[^\w\-|]", "_", str(source or "unknown"))
    body = truncate_untrusted_content(content)
    return f'<untrusted_evidence source="{safe_source}">\n{body}\n</untrusted_evidence>'


def wrap_untrusted_tool_result(content: str, tool: str) -> str:
    """MCP / weather / web 等外部工具回传块"""
    safe_tool = re.sub(r"[^\w\-]", "_", str(tool or "unknown"))
    body = truncate_untrusted_content(content, max_chars=MAX_TOOL_RESULT_CHARS_DEFAULT)
    return f'<untrusted_tool_result tool="{safe_tool}">\n{body}\n</untrusted_tool_result>'


def wrap_evidence_tool_output(
    trace_text: str,
    context: str,
    citations: str = "",
) -> str:
    """agentic_search 工具输出：trace 可信 + 证据不可信包裹"""
    parts: list[str] = []
    if trace_text and trace_text.strip():
        parts.append(trace_text.strip())
    if context and context.strip():
        parts.append(wrap_untrusted_evidence(context, "rag_sql"))
    if citations and citations.strip():
        parts.append(
            f"<untrusted_citations>\n{citations.strip()}\n</untrusted_citations>"
        )
    if not parts:
        return wrap_untrusted_evidence("未检索到有效证据。", "empty")
    return "\n\n".join(parts)


def wrap_sub_llm_user_content(context: str, question: str) -> str:
    """子 LLM（RAG QA / rewrite）用户消息：证据与问题分离"""
    ctx = str(context or "").strip()
    q = str(question or "").strip()
    if ctx:
        wrapped_ctx = wrap_untrusted_evidence(ctx, "rag_retrieval")
        return f"{wrapped_ctx}\n\n<user_query>\n{q}\n</user_query>"
    return wrap_user_query(q)


def sanitize_sql_cell_value(value: Any, max_len: int = 500) -> str:
    """SQL 结果字符串列清洗：去控制字符并截断"""
    text = str(value or "")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if len(text) > max_len:
        text = text[:max_len] + "…"
    return text


def sanitize_sql_result_text(text: str) -> str:
    """整段 SQL markdown 表结果清洗"""
    lines: list[str] = []
    for line in str(text or "").splitlines():
        if len(line) > 2000:
            line = line[:2000] + "…"
        lines.append(line)
    return "\n".join(lines)


def has_untrusted_fencing(text: str) -> bool:
    """Harness 静态检查：是否含信任边界标签"""
    blob = str(text or "")
    return (
        "<untrusted_evidence" in blob
        or "<untrusted_tool_result" in blob
        or "<user_query>" in blob
    )
