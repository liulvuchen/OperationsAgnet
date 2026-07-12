# -*- coding: utf-8 -*-
"""美团运营 AI 助手：nanobot 编排 RAG 知识库 + SQL 订单库，Gradio Web / CLI"""

from __future__ import annotations

import io
import os
import sys


def _ensure_utf8_console() -> None:
    """Windows 控制台使用 UTF-8，避免 nanobot / print 中文乱码"""
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    if sys.platform == "win32":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            kernel32.SetConsoleOutputCP(65001)
            kernel32.SetConsoleCP(65001)
        except Exception:
            pass
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if getattr(stream, "encoding", "").lower() == "utf-8":
            continue
        if hasattr(stream, "buffer"):
            setattr(
                sys,
                name,
                io.TextIOWrapper(
                    stream.buffer,
                    encoding="utf-8",
                    errors="replace",
                    line_buffering=True,
                    write_through=True,
                ),
            )
        elif hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _configure_loguru_utf8() -> None:
    """loguru 须在 nanobot 导入前配置，否则 Windows 默认 GBK 导致中文乱码"""
    try:
        from loguru import logger

        logger.remove()
        logger.add(
            sys.stderr,
            format="{time:YYYY-MM-DD HH:mm:ss.SSS} | {level:<8} | {name}:{function}:{line} - {message}",
            level="DEBUG",
            enqueue=False,
        )
    except Exception:
        pass


_ensure_utf8_console()
_configure_loguru_utf8()

import argparse
import asyncio
import html
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = Path(__file__).resolve().parent
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

import tools as agent_tools  # noqa: E402
from nanobot_config import (  # noqa: E402
    get_nanobot_agent_config,
    prepare_nanobot_runtime,
    validate_llm_credentials,
)

SESSION_KEY_CLI = "cli:default"
SESSION_KEY_WEB = "web:default"

# 工具展示名称
TOOL_LABELS: dict[str, str] = {
    "agentic_search": "Agentic Search 智能检索",
    "search_native_rag": "知识库检索",
    "query_operations_db": "订单库 SQL 查询",
    "web_search": "联网搜索",
    "web_fetch": "网页抓取",
    "read_file": "读取文件",
    "grep": "文本搜索",
    "list_dir": "列出目录",
    "exec": "执行命令",
}


def _tool_label(name: str) -> str:
    if name.startswith("mcp_amap-maps_"):
        return "高德地图 MCP"
    return TOOL_LABELS.get(name, name)


def _escape(text: str) -> str:
    return html.escape(text, quote=True)


def _extract_evidence_cards(text: str) -> list[tuple[str, str]]:
    """从工具返回中抽取证据卡片（标题, 来源）"""
    cards: list[tuple[str, str]] = []
    if not text:
        return cards

    if "===引用来源===" in text:
        section = text.split("===引用来源===", 1)[1]
        for line in section.splitlines():
            line = line.strip()
            if not line or line.startswith("---") or line.startswith("==="):
                continue
            title = line.split("/")[-1] if "/" in line else line
            cards.append((title[:80], line[:160]))

    if not cards and "===检索与查询证据===" in text:
        section = text.split("===检索与查询证据===", 1)[1].split("===引用来源===", 1)[0]
        blocks = [b.strip() for b in re.split(r"\n===\[", section) if b.strip()]
        for block in blocks[:6]:
            first_line = block.split("\n", 1)[0].strip()
            preview = block[:200].replace("\n", " ")
            cards.append((first_line[:80], preview[:160]))

    return cards[:8]


_TRACE_CSS = """
<style>
.exec-trace { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; font-size: 13px; color: #4b5563; line-height: 1.45; }
.exec-timeline { border-left: 2px solid #e5e7eb; margin-left: 4px; padding-left: 14px; }
.exec-item { position: relative; margin-bottom: 12px; }
.exec-item:last-child { margin-bottom: 0; }
.exec-item::before { content: ""; position: absolute; left: -21px; top: 5px; width: 8px; height: 8px; border-radius: 50%; background: #fff; border: 2px solid #9ca3af; box-sizing: border-box; }
.exec-plan { color: #6b7280; white-space: pre-wrap; margin: 0; line-height: 1.45; }
.exec-plan ol { margin: 4px 0 0 18px; padding: 0; line-height: 1.45; }
.exec-reasoning { color: #6b7280; white-space: pre-wrap; background: #f9fafb; border-radius: 6px; padding: 8px 10px; margin: 0; line-height: 1.45; word-break: break-word; }
.exec-tool { margin: 0; }
.exec-tool summary { cursor: pointer; color: #374151; font-weight: 500; list-style: none; line-height: 1.4; padding: 2px 0; }
.exec-tool summary::-webkit-details-marker { display: none; }
.exec-tool summary::before { content: "▸ "; color: #9ca3af; }
.exec-tool[open] summary::before { content: "▾ "; }
.exec-tool-body { margin-top: 6px; }
.exec-ms { color: #9ca3af; font-weight: 400; font-size: 11px; margin-left: 4px; }
.exec-cards { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin: 8px 0 0; }
.exec-card { border: 1px solid #e5e7eb; border-radius: 8px; padding: 8px 10px; background: #fff; }
.exec-card-title { color: #111827; font-weight: 600; font-size: 12px; margin: 0 0 2px; line-height: 1.35; word-break: break-all; }
.exec-card-sub { color: #9ca3af; font-size: 11px; line-height: 1.35; margin: 0; word-break: break-all; }
.exec-detail { background: #f9fafb; border: 1px solid #e5e7eb; border-radius: 6px; padding: 8px; font-size: 11px; color: #4b5563; white-space: pre-wrap; line-height: 1.4; max-height: 280px; overflow: auto; margin: 8px 0 0; }
.exec-status { color: #9ca3af; font-style: italic; line-height: 1.4; margin: 0; }
.exec-error { color: #b91c1c; line-height: 1.4; margin: 0; }
.exec-subtools { margin: 8px 0 0; padding-left: 10px; border-left: 2px solid #e5e7eb; }
.exec-subitem { margin-bottom: 8px; }
.exec-subitem:last-child { margin-bottom: 0; }
.exec-subitem::before { border-color: #d1d5db; width: 6px; height: 6px; left: -19px; }
.exec-meta { color: #6b7280; font-size: 12px; margin: 4px 0 0; line-height: 1.45; }
.exec-step { color: #6b7280; font-size: 11px; line-height: 1.45; margin: 2px 0 0; white-space: pre-wrap; word-break: break-word; }
.exec-as-trace { background: #f9fafb; border: 1px solid #e5e7eb; border-radius: 8px; padding: 10px 12px; margin: 0; }
.exec-as-title { color: #111827; font-weight: 600; font-size: 13px; margin: 0 0 6px; }
.exec-as-meta { color: #6b7280; font-size: 12px; margin: 0 0 8px; line-height: 1.45; }
.exec-as-subtask { margin: 8px 0 0; padding-top: 8px; border-top: 1px dashed #e5e7eb; }
.exec-as-subtask:first-of-type { margin-top: 0; padding-top: 0; border-top: none; }
.exec-as-subtask-head { color: #374151; font-weight: 600; font-size: 12px; margin: 0 0 2px; }
.exec-as-query { color: #6b7280; font-size: 11px; margin: 0 0 4px; line-height: 1.4; word-break: break-word; }
.exec-as-round { font-family: ui-monospace, "Cascadia Code", Consolas, monospace; font-size: 11px; color: #4b5563; background: #fff; border: 1px solid #e5e7eb; border-radius: 4px; padding: 4px 6px; margin: 3px 0 0; line-height: 1.4; word-break: break-word; }
.exec-as-round-ok { border-color: #bbf7d0; background: #f0fdf4; color: #166534; }
.exec-as-round-warn { border-color: #fde68a; background: #fffbeb; color: #92400e; }
.exec-as-round-fail { border-color: #fecaca; background: #fef2f2; color: #991b1b; }
.exec-trace-full { margin-top: 8px; }
.exec-trace-full summary { cursor: pointer; color: #374151; font-weight: 500; font-size: 12px; padding: 4px 0; }
.exec-detail-full { max-height: none; margin-top: 6px; }
.exec-trace-raw { font-size: 11px; color: #4b5563; white-space: pre-wrap; line-height: 1.45; margin: 0; word-break: break-word; }
</style>
"""

# Agentic Search 子任务类型展示名称
SUBTASK_LABELS: dict[str, str] = {
    "rag": "知识库检索",
    "sql": "订单库 SQL 查询",
}

_SUBTASK_HEADER_RE = re.compile(
    r"^---\s*子任务\s*\[(?P<task_id>[^\]]+)\]\s*(?P<task_type>\w+):\s*(?P<query>.+)\s*---$"
)
_STEP_MS_RE = re.compile(r"\|\s*(?P<ms>\d+(?:\.\d+)?)\s*ms\s*$")


@dataclass
class AgenticSearchSubTool:
    """Agentic Search 内部子工具调用"""

    task_id: str
    task_type: str
    label: str
    query: str
    steps: list[str] = field(default_factory=list)
    error: str = ""


def _parse_agentic_search_meta(text: str) -> dict[str, str]:
    """从 Agentic Search 过程文本解析意图与耗时摘要"""
    meta: dict[str, str] = {}
    if "【Agentic Search 过程】" not in text:
        return meta
    section = text.split("【Agentic Search 过程】", 1)[1]
    if "===检索与查询证据===" in section:
        section = section.split("===检索与查询证据===", 1)[0]
    for line in section.splitlines():
        line = line.strip()
        if line.startswith("意图:"):
            meta["intent"] = line.split(":", 1)[1].strip()
        elif line.startswith("子任务数:"):
            meta["summary"] = line
    return meta


def _subtask_total_ms(steps: list[str]) -> float | None:
    """汇总子任务各轮次耗时（毫秒）"""
    total = 0.0
    found = False
    for step in steps:
        match = _STEP_MS_RE.search(step.strip())
        if match:
            total += float(match.group("ms"))
            found = True
    return total if found else None


def _parse_agentic_search_subtools(text: str) -> list[AgenticSearchSubTool]:
    """解析 Agentic Search 返回中的子工具调用列表"""
    if "【Agentic Search 过程】" not in text:
        return []

    section = text.split("【Agentic Search 过程】", 1)[1]
    if "===检索与查询证据===" in section:
        section = section.split("===检索与查询证据===", 1)[0]

    subtools: list[AgenticSearchSubTool] = []
    current: AgenticSearchSubTool | None = None
    for raw_line in section.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        header = _SUBTASK_HEADER_RE.match(line)
        if header:
            task_type = header.group("task_type").lower()
            current = AgenticSearchSubTool(
                task_id=header.group("task_id"),
                task_type=task_type,
                label=SUBTASK_LABELS.get(task_type, task_type),
                query=header.group("query").strip(),
            )
            subtools.append(current)
            continue
        if current is None:
            continue
        if line.startswith("RAG 第") or line.startswith("SQL 第"):
            current.steps.append(line)
        elif line.startswith("错误:"):
            current.error = line.split(":", 1)[1].strip()
        elif line.startswith("原因:") and current.steps:
            current.steps[-1] = f"{current.steps[-1]}\n  {line}"

    return subtools


def _extract_agentic_search_trace_section(text: str) -> str:
    """提取 Agentic Search 过程原文（不含证据段）"""
    if "【Agentic Search 过程】" not in text:
        return ""
    section = text.split("【Agentic Search 过程】", 1)[1]
    if "===检索与查询证据===" in section:
        section = section.split("===检索与查询证据===", 1)[0]
    return ("【Agentic Search 过程】\n" + section.strip()).strip()


def _round_line_css(step: str) -> str:
    """按轮次结果选择样式"""
    if "| 充分 |" in step or "| 成功 |" in step:
        return "exec-as-round exec-as-round-ok"
    if "| 不足 |" in step:
        return "exec-as-round exec-as-round-warn"
    if "| 失败 |" in step:
        return "exec-as-round exec-as-round-fail"
    return "exec-as-round"


def _render_agentic_search_trace_timeline(text: str) -> str:
    """渲染 Agentic Search 子任务与各轮 RAG/SQL 明细（平铺展示）"""
    subtools = _parse_agentic_search_subtools(text)
    meta = _parse_agentic_search_meta(text)
    if not subtools and not meta:
        return ""

    parts: list[str] = ['<div class="exec-as-trace">']
    parts.append('<div class="exec-as-title">Agentic Search 过程</div>')

    meta_bits: list[str] = []
    if meta.get("intent"):
        meta_bits.append(f"意图: {meta['intent']}")
    if meta.get("summary"):
        meta_bits.append(meta["summary"])
    if meta_bits:
        parts.append(f'<div class="exec-as-meta">{_escape(" | ".join(meta_bits))}</div>')

    if not subtools:
        parts.append('<div class="exec-as-meta">子任务明细解析中或内容不完整，请展开下方完整过程日志。</div>')
    for sub in subtools:
        total_ms = _subtask_total_ms(sub.steps)
        ms = f"（合计 {total_ms:.0f} ms）" if total_ms is not None else ""
        parts.append('<div class="exec-as-subtask">')
        parts.append(
            f'<div class="exec-as-subtask-head">'
            f'{_escape(sub.label)} [{_escape(sub.task_id)}]{_escape(ms)}'
            f"</div>"
        )
        parts.append(f'<div class="exec-as-query">子问题：{_escape(sub.query)}</div>')
        if sub.steps:
            for step in sub.steps:
                parts.append(f'<div class="{_round_line_css(step)}">{_escape(step)}</div>')
        else:
            parts.append('<div class="exec-as-meta">暂无轮次明细</div>')
        if sub.error:
            parts.append(f'<div class="exec-error">{_escape(sub.error)}</div>')
        parts.append("</div>")

    parts.append("</div>")
    return "".join(parts)


def _render_agentic_search_full_block(text: str) -> str:
    """渲染 Agentic Search 过程：结构化时间线 + 可展开完整日志"""
    trace_section = _extract_agentic_search_trace_section(text)
    if not trace_section:
        return ""

    timeline_html = _render_agentic_search_trace_timeline(text)
    parts: list[str] = []
    if timeline_html:
        parts.append(timeline_html)
    else:
        parts.append('<div class="exec-as-trace">')
        parts.append('<div class="exec-as-title">Agentic Search 过程</div>')
        parts.append(f'<pre class="exec-trace-raw">{_escape(trace_section)}</pre>')
        parts.append("</div>")

    parts.append('<details class="exec-tool exec-trace-full">')
    parts.append("<summary>完整过程日志（点击展开）</summary>")
    parts.append(f'<pre class="exec-detail exec-detail-full">{_escape(trace_section)}</pre>')
    parts.append("</details>")
    return "".join(parts)


@dataclass
class ToolTraceItem:
    tool_id: str
    name: str
    arguments: dict[str, Any]
    status: str = "running"
    elapsed_ms: float | None = None
    result: str = ""
    agentic_trace: str = ""
    error: str = ""


def _format_agentic_subtool_summary(text: str) -> list[str]:
    """生成 Agentic Search 子工具摘要行"""
    lines: list[str] = []
    meta = _parse_agentic_search_meta(text)
    if meta.get("intent"):
        intent_map = {"rag": "知识库", "sql": "订单库", "mixed": "混合（知识库+订单库）"}
        lines.append(f"意图：{intent_map.get(meta['intent'], meta['intent'])}")
    subtools = _parse_agentic_search_subtools(text)
    for sub in subtools:
        total_ms = _subtask_total_ms(sub.steps)
        ms = f"（{total_ms:.0f} ms）" if total_ms is not None else ""
        lines.append(f"子工具：{sub.label} [{sub.task_id}]{ms}")
        for step in sub.steps:
            lines.append(f"  {step}")
    return lines


def _agentic_search_display_text(tool: ToolTraceItem) -> str:
    """优先使用完整 Agentic Search 返回，避免流式事件 metadata 截断"""
    if tool.agentic_trace:
        return tool.agentic_trace
    if tool.result and "【Agentic Search 过程】" in tool.result:
        return tool.result
    return tool.result


@dataclass
class ExecutionTraceBuilder:
    question: str
    plan_text: str = ""
    current_step: str = ""
    tools_used_names: list[str] = field(default_factory=list)
    tools: list[ToolTraceItem] = field(default_factory=list)
    status: str = "running"
    _tool_index: dict[str, ToolTraceItem] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self.plan_text = (
            f"用户问题是「{self.question}」。为准确回答，将按需调用运营工具：\n"
            "1. 优先使用 Agentic Search 进行跨源检索与证据汇总\n"
            "2. 必要时直接查询知识库或订单库\n"
            "3. 基于工具返回内容组织最终回答"
        )

    def set_current_step(self, text: str) -> None:
        self.current_step = text.strip()

    def set_tools_used(self, names: list[str]) -> None:
        self.tools_used_names = [str(n).strip() for n in names if str(n).strip()]

    def render_progress_text(self) -> str:
        """渲染执行过程状态摘要（仅中文）"""
        if self.status == "done":
            lines = ["执行完成。"]
            if self.tools:
                for tool in self.tools:
                    ms = f"（{tool.elapsed_ms:.0f} ms）" if tool.elapsed_ms is not None else ""
                    if tool.error:
                        lines.append(f"调用失败：{_tool_label(tool.name)}{ms}")
                    else:
                        lines.append(f"已调用：{_tool_label(tool.name)}{ms}")
                    if tool.name == "agentic_search":
                        trace_text = _agentic_search_display_text(tool)
                        lines.extend(_format_agentic_subtool_summary(trace_text))
            elif self.tools_used_names:
                for name in self.tools_used_names:
                    lines.append(f"已调用：{_tool_label(name)}")
            else:
                lines.append("未调用工具，已基于会话上下文直接回答。")
            return "\n".join(lines)

        if self.current_step:
            return self.current_step
        if self.tools:
            running = [t for t in self.tools if t.status == "running"]
            if running:
                return f"正在调用：{_tool_label(running[-1].name)}..."
        return "正在分析..."

    def start_tool(self, tool_id: str, name: str, arguments: dict[str, Any] | None) -> None:
        tool_id = (tool_id or "").strip()
        if not tool_id:
            # 无 call id 时按同参数未完成的同名校验，避免重复条目
            question = str((arguments or {}).get("question", "")).strip()
            for tool in reversed(self.tools):
                if tool.name != name or tool.status != "running":
                    continue
                existing_q = str(tool.arguments.get("question", "")).strip()
                if existing_q == question:
                    return
            tool_id = name
        if tool_id in self._tool_index:
            existing = self._tool_index[tool_id]
            if existing.status == "running":
                return
            tool_id = f"{tool_id}:{len(self.tools) + 1}"
        item = ToolTraceItem(
            tool_id=tool_id,
            name=name,
            arguments=dict(arguments or {}),
        )
        self.tools.append(item)
        self._tool_index[item.tool_id] = item

    def _find_tool_item(self, tool_id: str, name: str) -> ToolTraceItem | None:
        item = self._tool_index.get((tool_id or "").strip())
        if item is not None:
            return item
        for tool in reversed(self.tools):
            if tool.name == name and tool.status == "running":
                return tool
        return None

    def finish_tool(
        self,
        tool_id: str,
        name: str,
        result: Any,
        *,
        elapsed_ms: float | None = None,
        error: str = "",
    ) -> None:
        item = self._find_tool_item(tool_id, name)
        if item is None:
            resolved_id = (tool_id or "").strip() or name
            item = ToolTraceItem(tool_id=resolved_id, name=name, arguments={})
            self.tools.append(item)
            self._tool_index[item.tool_id] = item
        item.name = name
        item.status = "failed" if error else "done"
        if elapsed_ms is not None:
            item.elapsed_ms = elapsed_ms
        new_result = "" if result is None else str(result)
        if new_result and "【Agentic Search 过程】" in new_result:
            if not item.agentic_trace or len(new_result) >= len(item.agentic_trace):
                item.agentic_trace = new_result
        if new_result and (not item.result or len(new_result) >= len(item.result)):
            item.result = new_result
        item.error = error

    def mark_tool_completed(
        self,
        tool_id: str,
        name: str,
        *,
        elapsed_ms: float | None = None,
    ) -> None:
        """仅标记工具完成，不覆盖返回内容（供 agentic_search 等长结果工具）"""
        item = self._find_tool_item(tool_id, name)
        if item is None:
            item = ToolTraceItem(tool_id=tool_id or name, name=name, arguments={})
            self.tools.append(item)
            self._tool_index[item.tool_id] = item
        item.name = name
        item.status = "done"
        if elapsed_ms is not None:
            item.elapsed_ms = elapsed_ms

    def ingest_agentic_trace_from_messages(self, messages: list[dict[str, Any]] | None) -> None:
        """从 run 消息列表回填 agentic_search 完整 trace"""
        if not messages:
            return
        for msg in messages:
            if msg.get("role") != "tool":
                continue
            content = str(msg.get("content") or "")
            if "【Agentic Search 过程】" not in content:
                continue
            for tool in self.tools:
                if tool.name != "agentic_search":
                    continue
                if not tool.agentic_trace or len(content) >= len(tool.agentic_trace):
                    tool.agentic_trace = content
                    tool.result = content
                break

    def finalize_running_tools(self) -> None:
        """兜底：将仍标记为执行中的工具置为完成"""
        for tool in self.tools:
            if tool.status == "running":
                tool.status = "done"

    def tool_log_lines(self) -> list[str]:
        lines: list[str] = []
        for tool in self.tools:
            ms = f" ({tool.elapsed_ms:.0f} ms)" if tool.elapsed_ms is not None else ""
            status = " [失败]" if tool.error else ""
            lines.append(f'开始调用工具「{_tool_label(tool.name)}」{ms}{status}')
        return lines

    def mark_done(self) -> None:
        self.status = "done"
        self.current_step = ""

    def mark_failed(self, error: str) -> None:
        self.status = "failed"
        self.current_step = f"运行失败：{error}"

    def render_html(self) -> str:
        parts: list[str] = [_TRACE_CSS, '<div class="exec-trace"><div class="exec-timeline">']

        parts.append('<div class="exec-item"><div class="exec-plan">')
        parts.append(_escape(self.plan_text))
        parts.append("</div></div>")

        progress = self.render_progress_text()
        if progress:
            parts.append('<div class="exec-item"><div class="exec-reasoning">')
            parts.append(_escape(progress))
            parts.append("</div></div>")

        for tool in self.tools:
            if tool.name != "agentic_search":
                continue
            agentic_text = _agentic_search_display_text(tool)
            if not agentic_text or "【Agentic Search 过程】" not in agentic_text:
                continue
            trace_block = _render_agentic_search_full_block(agentic_text)
            if trace_block:
                parts.append(f'<div class="exec-item">{trace_block}</div>')

        for tool in self.tools:
            label = _tool_label(tool.name)
            ms = f'<span class="exec-ms">{tool.elapsed_ms:.0f} ms</span>' if tool.elapsed_ms else ""
            open_attr = " open" if tool.status != "running" else ""
            parts.append(f'<div class="exec-item"><details class="exec-tool"{open_attr}>')
            parts.append(f"<summary>使用工具：{_escape(label)}{ms}</summary>")
            parts.append('<div class="exec-tool-body">')

            question = str(tool.arguments.get("question", "")).strip()
            if question:
                parts.append(f'<div class="exec-plan">查询：{_escape(question)}</div>')

            if tool.status == "running" and not tool.result:
                parts.append('<div class="exec-status">执行中...</div>')
            elif tool.error:
                parts.append(f'<div class="exec-error">{_escape(tool.error)}</div>')

            agentic_text = _agentic_search_display_text(tool) if tool.name == "agentic_search" else tool.result

            cards = _extract_evidence_cards(agentic_text or tool.result)
            if cards:
                parts.append('<div class="exec-cards">')
                for title, subtitle in cards:
                    parts.append(
                        f'<div class="exec-card">'
                        f'<div class="exec-card-title">{_escape(title)}</div>'
                        f'<div class="exec-card-sub">{_escape(subtitle)}</div>'
                        f"</div>"
                    )
                parts.append("</div>")

            evidence_source = agentic_text or tool.result
            if evidence_source and (tool.status == "done" or tool.status == "running"):
                detail_text = evidence_source
                if (
                    tool.name == "agentic_search"
                    and "===检索与查询证据===" in detail_text
                ):
                    detail_text = detail_text.split("===检索与查询证据===", 1)[1].strip()
                    detail_text = "===检索与查询证据===\n" + detail_text
                if detail_text.strip() and (
                    tool.name != "agentic_search" or "===检索与查询证据===" in detail_text
                ):
                    preview = (
                        detail_text if len(detail_text) <= 4000 else detail_text[:4000] + "\n...(已截断)"
                    )
                    parts.append(f'<pre class="exec-detail">{_escape(preview)}</pre>')

            parts.append("</div></details></div>")

        if self.status == "running" and not self.tools:
            parts.append('<div class="exec-item"><div class="exec-status">正在分析...</div></div>')
        elif self.status == "done" and not self.tools:
            # 无工具明细时，在底部补充一行工具摘要（与上方 progress 呼应）
            summary_tools = self.tools_used_names or []
            if summary_tools:
                labels = "、".join(_tool_label(n) for n in summary_tools)
                parts.append(
                    f'<div class="exec-item"><div class="exec-plan">'
                    f"本轮调用工具：{_escape(labels)}</div></div>"
                )

        parts.append("</div></div>")
        return "".join(parts)


class TraceCaptureHook:
    """捕获完整工具返回，用于执行过程面板"""

    def __init__(self, builder: ExecutionTraceBuilder) -> None:
        self.builder = builder
        self._tool_started_at: dict[str, float] = {}

    async def before_execute_tools(self, context: Any) -> None:
        for call in context.tool_calls:
            self._tool_started_at[call.id] = time.perf_counter()
            self.builder.start_tool(call.id, call.name, call.arguments)

    async def after_iteration(self, context: Any) -> None:
        for call, result in zip(context.tool_calls, context.tool_results):
            t0 = self._tool_started_at.pop(call.id, None)
            elapsed_ms = (time.perf_counter() - t0) * 1000 if t0 is not None else None
            if call.name == "agentic_search" and result is not None:
                item = self.builder._find_tool_item(call.id, call.name)
                if item is not None:
                    text = str(result)
                    if text:
                        item.agentic_trace = text
            self.builder.finish_tool(call.id, call.name, result, elapsed_ms=elapsed_ms)

    async def emit_reasoning(self, reasoning_content: str | None) -> None:
        # 流式 reasoning 由 stream_agent_turn 统一写入，避免重复追加
        return


def _build_dead_loop_hook() -> Any:
    """创建死循环检测 Hook"""
    from dead_loop_detector import DeadLoopDetectorHook

    nb_cfg = get_nanobot_agent_config()
    dl_prompts = agent_tools.load_operations_agent_prompts().get("dead_loop") or {}
    return DeadLoopDetectorHook(
        enabled=bool(nb_cfg.get("dead_loop_enabled", True)),
        similarity_threshold=float(nb_cfg.get("dead_loop_similarity_threshold", 0.85)),
        window=int(nb_cfg.get("dead_loop_window", 3)),
        stuck_hint=str(dl_prompts.get("stuck_hint", "")),
        user_abort_message=str(dl_prompts.get("user_abort_message", "")),
    )


def _make_trace_hook(builder: ExecutionTraceBuilder) -> Any:
    from nanobot.agent import AgentHook
    from nanobot.agent.hook import CompositeHook

    class _Hook(AgentHook, TraceCaptureHook):
        def __init__(self) -> None:
            AgentHook.__init__(self)
            TraceCaptureHook.__init__(self, builder)

    return CompositeHook([_Hook(), _build_dead_loop_hook()])


def _empty_trace_html() -> str:
    return (
        _TRACE_CSS
        + '<div class="exec-trace"><div class="exec-timeline">'
        + '<div class="exec-item"><div class="exec-status">等待提问...</div></div>'
        + "</div></div>"
    )


def _format_tool_log(lines: list[str]) -> str:
    if not lines:
        return "*暂无工具调用*"
    return "\n".join(f"- {line}" for line in lines)


def create_nanobot():
    """创建 nanobot 实例并注册业务工具"""
    from nanobot import Nanobot
    from prompt_runtime import apply_prompt_runtime_to_runner

    _configure_loguru_utf8()

    validate_llm_credentials()
    config_path, workspace = prepare_nanobot_runtime()
    apply_prompt_runtime_to_runner()
    bot = Nanobot.from_config(config_path=config_path, workspace=workspace)
    agent_tools.register_operations_tools(bot._loop.tools)
    return bot


async def stream_agent_turn(
    bot: Any,
    message: str,
    session_key: str,
    builder: ExecutionTraceBuilder | None = None,
) -> AsyncIterator[tuple[str, str]]:
    """流式执行一轮对话，yield (assistant_content, trace_html)"""
    from nanobot import (
        STREAM_EVENT_RUN_COMPLETED,
        STREAM_EVENT_RUN_FAILED,
        STREAM_EVENT_REASONING_DELTA,
        STREAM_EVENT_TEXT_DELTA,
        STREAM_EVENT_TOOL_COMPLETED,
        STREAM_EVENT_TOOL_FAILED,
        STREAM_EVENT_TOOL_STARTED,
    )

    builder = builder or ExecutionTraceBuilder(message)
    need_amap = agent_tools.requires_amap_mcp(message)
    forbid_amap = agent_tools.forbids_amap_mcp(message)
    if need_amap:
        await bot._loop._connect_mcp()

    if need_amap:
        pass_message = agent_tools.augment_message_for_amap(message)
    elif forbid_amap:
        pass_message = agent_tools.augment_message_ops_no_amap(message)
    else:
        pass_message = message
    amap_retries = 0
    final_content = ""
    dead_loop_aborted = False

    while True:
        trace_hook = _make_trace_hook(builder)
        content_parts: list[str] = []
        turn_final_content = ""
        tool_started_at: dict[str, float] = {}
        if need_amap and amap_retries > 0:
            builder.status = "running"
            builder.current_step = "正在重新调用高德地图 MCP..."

        async for event in bot.stream(
            pass_message, session_key=session_key, hooks=[trace_hook]
        ):
            if event.type == STREAM_EVENT_TEXT_DELTA:
                content_parts.append(event.delta)
                if content_parts and builder.status == "running":
                    builder.set_current_step("正在生成最终回答...")
            elif event.type == STREAM_EVENT_REASONING_DELTA:
                if builder.status == "running" and not builder.tools:
                    builder.set_current_step("正在理解问题并规划检索方案...")
            elif event.type == STREAM_EVENT_TOOL_STARTED:
                name = event.name or "unknown"
                tool_id = event.tool_call_id or name
                tool_started_at[tool_id] = time.perf_counter()
                builder.start_tool(tool_id, name, event.arguments or {})
                builder.set_current_step(f"正在调用：{_tool_label(name)}...")
            elif event.type == STREAM_EVENT_TOOL_COMPLETED:
                name = event.name or "unknown"
                tool_id = event.tool_call_id or name
                t0 = tool_started_at.pop(tool_id, None)
                elapsed_ms = (time.perf_counter() - t0) * 1000 if t0 is not None else None
                if name == "agentic_search":
                    builder.mark_tool_completed(tool_id, name, elapsed_ms=elapsed_ms)
                else:
                    metadata = event.metadata or {}
                    detail = str(metadata.get("detail") or "")
                    builder.finish_tool(tool_id, name, detail, elapsed_ms=elapsed_ms)
                builder.set_current_step(f"已完成：{_tool_label(name)}，正在整理结果...")
            elif event.type == STREAM_EVENT_TOOL_FAILED:
                name = event.name or "unknown"
                tool_id = event.tool_call_id or name
                t0 = tool_started_at.pop(tool_id, None)
                elapsed_ms = (time.perf_counter() - t0) * 1000 if t0 is not None else None
                builder.finish_tool(
                    tool_id,
                    name,
                    "",
                    elapsed_ms=elapsed_ms,
                    error=event.error or "工具执行失败",
                )
                builder.set_current_step(f"调用失败：{_tool_label(name)}")
            elif event.type == STREAM_EVENT_RUN_COMPLETED and event.result is not None:
                turn_final_content = event.result.content or "".join(content_parts)
                builder.set_tools_used(event.result.tools_used or [])
                builder.ingest_agentic_trace_from_messages(event.result.messages)
                builder.finalize_running_tools()
                builder.mark_done()
            elif event.type == STREAM_EVENT_RUN_FAILED:
                builder.finalize_running_tools()
                meta = event.metadata or {}
                if meta.get("exception_type") == "DeadLoopAbort":
                    turn_final_content = (event.error or "").strip()
                    dead_loop_aborted = True
                    builder.mark_done()
                    yield turn_final_content, builder.render_html()
                    break
                builder.mark_failed(event.error or "nanobot 运行失败")
                raise RuntimeError(event.error or "nanobot 运行失败")

            yield "".join(content_parts), builder.render_html()

        if not turn_final_content:
            turn_final_content = "".join(content_parts)
        final_content = turn_final_content

        if dead_loop_aborted:
            break

        if (
            not need_amap
            or agent_tools.amap_tool_was_used(builder.tools_used_names, builder.tools)
            or amap_retries >= agent_tools.MAX_AMAP_ENFORCE_RETRIES
        ):
            break

        amap_retries += 1
        pass_message = agent_tools.build_amap_retry_message()

    final_content = agent_tools.format_user_visible_reply(final_content)
    builder.finalize_running_tools()
    builder.mark_done()
    yield final_content, builder.render_html()


async def run_agent_stream(
    bot: Any,
    message: str,
    session_key: str,
    *,
    print_text: bool = False,
) -> tuple[str, list[str]]:
    """流式执行一轮对话，返回最终回复与工具调用日志（CLI 用）"""
    builder = ExecutionTraceBuilder(message)
    final_content = ""
    async for content, _trace_html in stream_agent_turn(
        bot, message, session_key, builder=builder
    ):
        final_content = content
        if print_text and content:
            print(content, end="", flush=True)
    if print_text:
        print()
    return final_content, builder.tool_log_lines()


async def run_cli_async(bot: Any) -> None:
    """命令行多轮对话"""
    prompts = agent_tools.load_operations_agent_prompts()
    welcome = prompts.get("chat_welcome", "输入 exit 退出。").strip()
    print(welcome)
    session_key = SESSION_KEY_CLI

    while True:
        try:
            query = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n再见。")
            break
        if query.lower() in ("exit", "quit", "q"):
            print("再见。")
            break
        if not query:
            continue
        try:
            print("\n【回答】")
            content, tool_lines = await run_agent_stream(
                bot,
                query,
                session_key,
                print_text=True,
            )
            if tool_lines:
                print("\n【工具调用】")
                print(_format_tool_log(tool_lines))
            if not content.strip():
                print("（无文本回复）")
        except Exception as exc:
            print(f"错误: {exc}")


def _load_prompt_suggestions() -> list[str]:
    prompts = agent_tools.load_operations_agent_prompts()
    suggestions = prompts.get("prompt_suggestions") or []
    if not isinstance(suggestions, list):
        return []
    return [str(s).strip() for s in suggestions if str(s).strip()]


def run_gradio(bot: Any, host: str, port: int) -> None:
    """Gradio Web 界面"""
    import gradio as gr

    session_key = SESSION_KEY_WEB
    suggestions = _load_prompt_suggestions()

    async def respond(message: str, history: list[dict[str, str]] | None):
        if not message.strip():
            yield history or [], _empty_trace_html()
            return

        history = list(history or [])
        history.append({"role": "user", "content": message})
        placeholder = {"role": "assistant", "content": "思考中..."}
        yield history + [placeholder], ExecutionTraceBuilder(message).render_html()

        builder = ExecutionTraceBuilder(message)
        final_content = ""
        async for content, trace_html in stream_agent_turn(
            bot, message, session_key, builder=builder
        ):
            final_content = content or final_content
            streaming_history = list(history)
            streaming_history.append(
                {"role": "assistant", "content": final_content or "思考中..."}
            )
            yield streaming_history, trace_html

        history.append(
            {"role": "assistant", "content": final_content or "（无文本回复）"}
        )
        yield history, builder.render_html()

    with gr.Blocks(
        title="美团运营 AI 助手",
        css=".exec-trace { max-height: 520px; overflow-y: auto; } .exec-trace p { margin: 0; }",
    ) as demo:
        gr.Markdown("# 美团运营 AI 助手\n鲸条甄选超市（大居店）运营报表与订单库 Agentic Search 问答")
        with gr.Row():
            chatbot = gr.Chatbot(height=520, label="对话", type="messages")
            with gr.Column():
                gr.Markdown("### 执行过程")
                trace_panel = gr.HTML(value=_empty_trace_html())
        msg = gr.Textbox(
            label="输入",
            placeholder="输入运营或订单问题，或点击下方推荐问题…",
            lines=2,
        )
        with gr.Row():
            submit = gr.Button("发送", variant="primary")
            clear = gr.Button("清空")
        if suggestions:
            gr.Examples(examples=[[s] for s in suggestions], inputs=msg, label="推荐对话")

        submit.click(respond, inputs=[msg, chatbot], outputs=[chatbot, trace_panel]).then(
            lambda: "", outputs=msg
        )
        msg.submit(respond, inputs=[msg, chatbot], outputs=[chatbot, trace_panel]).then(
            lambda: "", outputs=msg
        )
        clear.click(lambda: ([], _empty_trace_html()), outputs=[chatbot, trace_panel])

    print(f"Gradio 启动: http://{host}:{port}", flush=True)
    demo.queue().launch(server_name=host, server_port=port, show_error=True)


def run_cli(bot: Any) -> None:
    asyncio.run(run_cli_async(bot))


class _DingTalkSingleChatGate:
    """钉钉忙时锁：单聊按 chat；群聊 group_user_isolation=true 时按成员，否则整群共享"""

    def __init__(self) -> None:
        self._busy_scope_keys: set[str] = set()
        self._mutex = asyncio.Lock()

    async def try_acquire(self, scope_key: str) -> bool:
        async with self._mutex:
            if scope_key in self._busy_scope_keys:
                return False
            self._busy_scope_keys.add(scope_key)
            return True

    async def release(self, scope_key: str) -> None:
        async with self._mutex:
            self._busy_scope_keys.discard(scope_key)


_dingtalk_single_chat_gate = _DingTalkSingleChatGate()


async def _dingtalk_busy_reply_if_active(agent: Any, msg: Any, effective_key: str, raw: str) -> bool:
    """钉钉会话已有进行中的回合时，立即回复忙时提示（不进入 nanobot pending 队列）。"""
    from nanobot.bus.events import OutboundMessage

    if msg.channel != "dingtalk":
        return False
    if effective_key not in agent._pending_queues:
        return False
    if agent.commands.is_dispatchable_command(raw):
        return False
    meta = dict(msg.metadata or {})
    eta = agent_tools.dingtalk_busy_remaining_seconds(effective_key, agent=agent)
    await agent.bus.publish_outbound(
        OutboundMessage(
            channel=msg.channel,
            chat_id=msg.chat_id,
            content=agent_tools.build_dingtalk_busy_reply_content(
                eta,
                chat_id=msg.chat_id,
                sender_name=str(meta.get("sender_name") or ""),
                question=str(msg.content or ""),
            ),
            metadata={**meta, "_dingtalk_quote_applied": True},
        )
    )
    return True


def _patch_dingtalk_channel_group_quote_reply() -> Any:
    """钉钉群聊出站消息套用引用回复格式（正常回答与忙时提示）"""
    from dataclasses import replace

    from nanobot.bus.events import OutboundMessage
    from nanobot.channels.dingtalk import DingTalkChannel

    original_send = DingTalkChannel.send

    async def _send_with_group_quote(self: Any, msg: OutboundMessage) -> None:
        meta = dict(msg.metadata or {})
        wrapped = agent_tools.wrap_dingtalk_outbound_content(
            msg.content,
            chat_id=msg.chat_id,
            metadata=meta,
        )
        if wrapped != msg.content:
            msg = replace(msg, content=wrapped, metadata={**meta, "_dingtalk_quote_applied": True})
        await original_send(self, msg)

    DingTalkChannel.send = _send_with_group_quote  # type: ignore[method-assign]
    return original_send


def _patch_agent_loop_for_dingtalk_single_turn() -> tuple[Any, Any]:
    """拦截钉钉入站消息：上一问未答完时不再排队，立即回复忙时提示"""
    import dataclasses

    from loguru import logger
    from nanobot.agent import context as agent_context
    from nanobot.agent.loop import AgentLoop
    from nanobot.bus.events import OutboundMessage

    original_dispatch = AgentLoop._dispatch
    original_run = AgentLoop.run

    async def _dispatch_with_dingtalk_busy_guard(self: Any, msg: Any) -> None:
        if msg.channel != "dingtalk":
            return await original_dispatch(self, msg)

        session_key = self._effective_session_key(msg)
        scope_key = agent_tools.dingtalk_busy_scope_key(msg.channel, msg.chat_id, msg.sender_id)
        acquired = await _dingtalk_single_chat_gate.try_acquire(scope_key)
        if not acquired:
            meta = dict(msg.metadata or {})
            eta = agent_tools.dingtalk_busy_remaining_seconds(session_key, agent=self)
            await self.bus.publish_outbound(
                OutboundMessage(
                    channel=msg.channel,
                    chat_id=msg.chat_id,
                    content=agent_tools.build_dingtalk_busy_reply_content(
                        eta,
                        chat_id=msg.chat_id,
                        sender_name=str(meta.get("sender_name") or ""),
                        question=str(msg.content or ""),
                    ),
                    metadata={**meta, "_dingtalk_quote_applied": True},
                )
            )
            return

        meta = dict(msg.metadata or {})
        meta["dingtalk_quote_question"] = str(msg.content or "").strip()
        msg = dataclasses.replace(msg, metadata=meta)
        agent_tools.start_dingtalk_turn(session_key, msg.content)
        try:
            return await original_dispatch(self, msg)
        finally:
            agent_tools.clear_dingtalk_turn(session_key)
            await _dingtalk_single_chat_gate.release(scope_key)

    async def _run_with_dingtalk_busy_guard(self: Any) -> None:
        """在 nanobot AgentLoop.run 基础上，钉钉会话忙时跳过 pending 队列注入。"""
        self._running = True
        try:
            await self._connect_mcp()
            logger.info("Agent loop started")

            while self._running:
                try:
                    msg = await asyncio.wait_for(self.bus.consume_inbound(), timeout=1.0)
                except asyncio.TimeoutError:
                    self.auto_compact.check_expired(
                        self._schedule_background,
                        active_session_keys=self._pending_queues.keys(),
                    )
                    continue
                except asyncio.CancelledError:
                    if not self._running or asyncio.current_task().cancelling():
                        raise
                    continue
                except Exception as e:
                    logger.warning("Error consuming inbound message: {}, continuing...", e)
                    continue

                raw = msg.content.strip()
                effective_key = self._effective_session_key(msg)
                if await agent_context.handle_runtime_control(self, msg, self.tools):
                    continue
                if self.commands.is_priority(raw):
                    await self._dispatch_command_inline(
                        msg,
                        effective_key,
                        raw,
                        self.commands.dispatch_priority,
                    )
                    continue
                if self._cron_turns.defer_if_active(
                    msg,
                    session_key=effective_key,
                    active_session_keys=self._pending_queues.keys(),
                ):
                    logger.info(
                        "Deferred cron turn for active session {}",
                        effective_key,
                    )
                    continue
                if await _dingtalk_busy_reply_if_active(self, msg, effective_key, raw):
                    continue
                if effective_key in self._pending_queues:
                    if self.commands.is_dispatchable_command(raw):
                        await self._dispatch_command_inline(
                            msg,
                            effective_key,
                            raw,
                            self.commands.dispatch,
                        )
                        continue
                    pending_msg = msg
                    if effective_key != msg.session_key:
                        pending_msg = dataclasses.replace(
                            msg,
                            session_key_override=effective_key,
                        )
                    try:
                        self._pending_queues[effective_key].put_nowait(pending_msg)
                    except asyncio.QueueFull:
                        logger.warning(
                            "Pending queue full for session {}, falling back to queued task",
                            effective_key,
                        )
                    else:
                        logger.info(
                            "Routed follow-up message to pending queue for session {}",
                            effective_key,
                        )
                        continue
                task = asyncio.create_task(self._dispatch(msg))
                self._active_tasks.setdefault(effective_key, []).append(task)
                task.add_done_callback(
                    lambda t, k=effective_key: self._active_tasks.get(k, [])
                    and self._active_tasks[k].remove(t)
                    if t in self._active_tasks.get(k, [])
                    else None
                )
        finally:
            await self.close_mcp()

    AgentLoop._dispatch = _dispatch_with_dingtalk_busy_guard  # type: ignore[method-assign]
    AgentLoop.run = _run_with_dingtalk_busy_guard  # type: ignore[method-assign]
    return original_dispatch, original_run


def run_gateway(
    port: int | None = None,
    *,
    no_rerank_warmup: bool = False,
    skip_sql_warmup: bool = False,
) -> None:
    """启动 nanobot gateway（钉钉等 IM 通道），注册运营业务工具并预热后端"""
    from nanobot.agent.loop import AgentLoop
    from nanobot.cli.commands import _run_gateway
    from nanobot.config.loader import load_config
    from prompt_runtime import apply_prompt_runtime_to_runner

    validate_llm_credentials()
    config_path, _workspace = prepare_nanobot_runtime()
    apply_prompt_runtime_to_runner()

    print("正在预热知识库与订单库后端（首次启动较慢）...", flush=True)
    agent_tools.warmup_backends(
        include_rerank=not no_rerank_warmup,
        warmup_sql=not skip_sql_warmup,
    )

    original_from_config = AgentLoop.from_config.__func__

    @classmethod
    def _from_config_with_operations_tools(cls, config: Any, bus: Any, **extra: Any) -> Any:
        agent = original_from_config(cls, config, bus, **extra)
        names = agent_tools.register_operations_tools(agent.tools)
        print(f"已注册运营工具: {', '.join(names)}", flush=True)
        return agent

    AgentLoop.from_config = _from_config_with_operations_tools  # type: ignore[method-assign]
    original_dispatch, original_run = _patch_agent_loop_for_dingtalk_single_turn()
    original_dingtalk_send = _patch_dingtalk_channel_group_quote_reply()
    try:
        from nanobot.config.loader import resolve_config_env_vars, set_config_path

        set_config_path(config_path)
        config = resolve_config_env_vars(load_config(config_path))
        print("Gateway 启动中（钉钉等通道）...", flush=True)
        _run_gateway(config, port=port)
    finally:
        from nanobot.channels.dingtalk import DingTalkChannel

        DingTalkChannel.send = original_dingtalk_send  # type: ignore[method-assign]
        AgentLoop._dispatch = original_dispatch  # type: ignore[method-assign]
        AgentLoop.run = original_run  # type: ignore[method-assign]
        AgentLoop.from_config = classmethod(original_from_config)  # type: ignore[method-assign]


async def _shutdown_bot(bot: Any) -> None:
    await bot.aclose()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="美团运营 AI 助手（nanobot + Gradio）")
    parser.add_argument(
        "--mode",
        choices=["cli", "web", "gateway"],
        default="cli",
        help="运行模式：cli 命令行 / web Gradio / gateway 钉钉等 IM 通道",
    )
    nb_cfg = get_nanobot_agent_config()
    parser.add_argument(
        "--host",
        default=str(nb_cfg.get("gradio_host", "127.0.0.1")),
        help="Gradio 监听地址",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(nb_cfg.get("gradio_port", 7860)),
        help="Gradio 端口（--mode web 时生效）",
    )
    parser.add_argument(
        "--gateway-port",
        type=int,
        default=int(nb_cfg.get("gateway_port", 18790)),
        help="nanobot gateway 端口（--mode gateway 时生效）",
    )
    parser.add_argument(
        "--no-rerank-warmup",
        action="store_true",
        help="预热时跳过 Rerank 模型（加快启动，首次 RAG 略慢）",
    )
    parser.add_argument(
        "--skip-sql-warmup",
        action="store_true",
        help="启动时不预热订单库（首次 SQL 查询时再连接）",
    )
    args = parser.parse_args(argv)

    if args.mode == "gateway":
        run_gateway(
            args.gateway_port,
            no_rerank_warmup=args.no_rerank_warmup,
            skip_sql_warmup=args.skip_sql_warmup,
        )
        return

    print("正在预热知识库与订单库后端（首次启动较慢）...", flush=True)
    agent_tools.warmup_backends(
        include_rerank=not args.no_rerank_warmup,
        warmup_sql=not args.skip_sql_warmup,
    )
    bot = create_nanobot()
    print("助手就绪。", flush=True)

    try:
        if args.mode == "web":
            run_gradio(bot, args.host, args.port)
        else:
            run_cli(bot)
    finally:
        asyncio.run(_shutdown_bot(bot))


if __name__ == "__main__":
    main()
