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
    pipeline_trace,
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

    def render_think_body_html(self) -> str:
        """对话内「思考」折叠区正文：灰字 + 条目，对齐参考图"""
        bullets: list[str] = []
        if self.status == "running":
            step = self.render_progress_text().strip()
            if step:
                bullets.append(step)
            for tool in self.tools:
                label = _tool_label(tool.name)
                if tool.error:
                    bullets.append(f"调用失败：{label}")
                elif tool.status == "running":
                    bullets.append(f"正在调用：{label}…")
                else:
                    ms = f"（{tool.elapsed_ms:.0f} ms）" if tool.elapsed_ms is not None else ""
                    bullets.append(f"已调用：{label}{ms}")
                    if tool.name == "agentic_search":
                        bullets.extend(
                            _format_agentic_subtool_summary(
                                _agentic_search_display_text(tool)
                            )
                        )
        else:
            for line in self.render_progress_text().splitlines():
                text = line.strip()
                if text:
                    bullets.append(text)
            if not bullets:
                bullets.append("已完成本轮检索与作答准备。")
        if not bullets:
            bullets.append("正在分析问题…")
        items = "".join(f"<li>{_escape(b)}</li>" for b in bullets[:16])
        return f"<ul class='ops-think-list'>{items}</ul>"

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
        max_iterations=int(nb_cfg.get("max_agent_iterations", 8)),
        stuck_hint=str(dl_prompts.get("stuck_hint", "")),
        user_abort_message=str(dl_prompts.get("user_abort_message", "")),
    )


def _build_agentic_search_fence_hook() -> Any:
    """B2：同轮拦截第二次相似 agentic_search"""
    from dead_loop_detector import AgenticSearchTurnFenceHook

    nb_cfg = get_nanobot_agent_config()
    fence_prompts = (
        agent_tools.load_operations_agent_prompts().get("agentic_search_fence") or {}
    )
    return AgenticSearchTurnFenceHook(
        enabled=bool(nb_cfg.get("agentic_search_once_per_turn", True)),
        similarity_threshold=float(nb_cfg.get("agentic_search_once_similarity", 0.85)),
        blocked_message=str(fence_prompts.get("blocked_message", "")),
    )


def _build_external_fetch_fence_hook() -> Any:
    """W2/W4：同轮外链抓取围栏 + 天气证据够用停工具提示"""
    from dead_loop_detector import ExternalFetchTurnFenceHook

    nb_cfg = get_nanobot_agent_config()
    fence_prompts = (
        agent_tools.load_operations_agent_prompts().get("weather_fetch_fence") or {}
    )
    return ExternalFetchTurnFenceHook(
        enabled=bool(nb_cfg.get("external_fetch_once_per_turn", True)),
        evidence_stop_hint=str(fence_prompts.get("evidence_stop_hint", "")),
    )


def _make_trace_hook(builder: ExecutionTraceBuilder) -> Any:
    from nanobot.agent import AgentHook
    from nanobot.agent.hook import CompositeHook

    class _Hook(AgentHook, TraceCaptureHook):
        def __init__(self) -> None:
            AgentHook.__init__(self)
            TraceCaptureHook.__init__(self, builder)

    return CompositeHook([_Hook(), *_build_gateway_agent_hooks()])


def _build_tool_fencing_hook() -> Any:
    from prompt_guard import build_tool_result_fencing_hook

    return build_tool_result_fencing_hook()


def _build_langfuse_iteration_hook() -> Any:
    """每轮 Agent 迭代打开 Langfuse span，使 nanobot LLM generation 挂到 agent_turn trace。"""
    from nanobot.agent.hook import AgentHook, AgentHookContext
    from nanobot_config import _start_langfuse_span, is_langfuse_enabled

    class LangfuseIterationHook(AgentHook):
        def __init__(self) -> None:
            self._span_ctx: Any = None

        async def before_iteration(self, context: AgentHookContext) -> None:
            if not is_langfuse_enabled():
                return
            self._span_ctx = _start_langfuse_span(f"agent_iteration_{context.iteration}")
            self._span_ctx.__enter__()

        async def after_iteration(self, context: AgentHookContext) -> None:
            if self._span_ctx is not None:
                self._span_ctx.__exit__(None, None, None)
                self._span_ctx = None

    return LangfuseIterationHook()


def _build_dingtalk_progress_hook() -> Any:
    """钉钉回合：工具开始→检索中；无工具终答迭代→汇总中"""
    from nanobot.agent.hook import AgentHook, AgentHookContext

    class DingTalkProgressHook(AgentHook):
        async def before_execute_tools(self, context: AgentHookContext) -> None:
            sk = str(context.session_key or "")
            if not sk.startswith("dingtalk:"):
                return
            if not agent_tools.is_dingtalk_progress_enabled():
                return
            chat_id = agent_tools.dingtalk_chat_id_from_session_key(sk)
            if not chat_id:
                return
            await agent_tools.dingtalk_progress_set_stage(sk, chat_id, "searching")

        async def after_iteration(self, context: AgentHookContext) -> None:
            if context.tool_calls:
                return
            if context.response is None or not (context.response.content or "").strip():
                return
            sk = str(context.session_key or "")
            if not sk.startswith("dingtalk:"):
                return
            if not agent_tools.is_dingtalk_progress_enabled():
                return
            chat_id = agent_tools.dingtalk_chat_id_from_session_key(sk)
            if not chat_id:
                return
            await agent_tools.dingtalk_progress_set_stage(sk, chat_id, "summarizing")

    return DingTalkProgressHook()


def _build_gateway_agent_hooks() -> list[Any]:
    """Gateway AgentLoop 全局 Hook（与 Web 流式 Hook 中业务 Hook 对齐）"""
    from nanobot_config import is_langfuse_enabled, is_log_qa_enabled

    hooks: list[Any] = [
        _build_dead_loop_hook(),
        _build_agentic_search_fence_hook(),
        _build_external_fetch_fence_hook(),
        _build_tool_fencing_hook(),
        _build_dingtalk_progress_hook(),
        _build_context_compress_hook(),
    ]
    if is_langfuse_enabled():
        hooks.append(_build_langfuse_iteration_hook())
    if is_log_qa_enabled():
        hooks.insert(0, _build_pipeline_trace_hook())
    return hooks


def _build_context_compress_hook() -> Any:
    """回合间隙：更新 fill、挂起 Emergency、pending commit；注入 session_key。"""
    from nanobot.agent.hook import AgentHook, AgentHookContext, AgentRunHookContext

    class ContextCompressHook(AgentHook):
        def __init__(self) -> None:
            self._session_token: Any = None

        async def before_run(self, context: AgentRunHookContext) -> None:
            sk = str(getattr(context, "session_key", "") or "")
            self._session_token = agent_tools.set_current_session_key(sk)
            try:
                import context_compress as cc

                msgs = []
                for m in list(getattr(context, "messages", None) or []):
                    if isinstance(m, dict):
                        msgs.append(m)
                    else:
                        msgs.append(
                            {
                                "role": str(getattr(m, "role", "user")),
                                "content": str(getattr(m, "content", "")),
                            }
                        )
                if msgs:
                    cc.update_fill_from_messages(sk or "default", msgs)
            except Exception:
                pass

        async def after_iteration(self, context: AgentHookContext) -> None:
            sk = str(context.session_key or "") or "default"
            try:
                import context_compress as cc

                # 工具 batch 结束后视为安全断点候选
                if not context.tool_calls:
                    cc.on_turn_breakpoint(sk)
            except Exception:
                pass

        async def after_run(self, context: AgentRunHookContext) -> None:
            sk = str(getattr(context, "session_key", "") or "") or "default"
            try:
                import context_compress as cc

                cc.on_turn_breakpoint(sk)
            except Exception:
                pass
            if self._session_token is not None:
                agent_tools.reset_current_session_key(self._session_token)
                self._session_token = None

    return ContextCompressHook()


def _build_pipeline_trace_hook() -> Any:
    """Gateway 全流程节点日志 Hook"""
    from nanobot.agent.hook import AgentHook, AgentHookContext, AgentRunHookContext

    class PipelineTraceHook(AgentHook):
        async def before_run(self, context: AgentRunHookContext) -> None:
            pipeline_trace("agent.run.start", msg_count=len(context.messages))

        async def before_iteration(self, context: AgentHookContext) -> None:
            pipeline_trace(
                "agent.iteration.start",
                iteration=context.iteration,
                session_key=context.session_key,
            )

        async def before_execute_tools(self, context: AgentHookContext) -> None:
            names = [call.name for call in context.tool_calls]
            pipeline_trace(
                "agent.tools.start",
                iteration=context.iteration,
                session_key=context.session_key,
                tools=",".join(names),
            )

        async def after_iteration(self, context: AgentHookContext) -> None:
            if context.tool_calls:
                result_chars = sum(len(str(item)) for item in context.tool_results)
                pipeline_trace(
                    "agent.tools.done",
                    iteration=context.iteration,
                    session_key=context.session_key,
                    result_chars=result_chars,
                    stop_reason=context.stop_reason,
                )
            elif context.response is not None:
                pipeline_trace(
                    "agent.llm.response",
                    iteration=context.iteration,
                    session_key=context.session_key,
                    content_len=len(context.response.content or ""),
                    stop_reason=context.stop_reason,
                )

        async def after_run(self, context: AgentRunHookContext) -> None:
            pipeline_trace(
                "agent.run.done",
                stop_reason=context.stop_reason,
                tools=",".join(context.tools_used),
                reply_len=len(context.final_content or ""),
                error=context.error,
            )
            from nanobot_config import is_langfuse_enabled

            if is_langfuse_enabled() and context.final_content:
                from langfuse import get_client

                get_client().update_current_span(
                    output={"reply": context.final_content},
                )

        async def on_error(self, context: AgentRunHookContext) -> None:
            pipeline_trace(
                "agent.run.error",
                stop_reason=context.stop_reason,
                error=str(context.exception or context.error or ""),
            )

    return PipelineTraceHook()


def _patch_agent_runner_dead_loop_abort() -> Any:
    """Gateway：DeadLoopAbort 转为正常回复，避免 generic error"""
    from copy import deepcopy

    from dead_loop_detector import DeadLoopAbort
    from nanobot.agent.runner import AgentRunResult, AgentRunner

    original_run = AgentRunner.run

    async def _run(self: Any, spec: Any) -> Any:
        try:
            return await original_run(self, spec)
        except DeadLoopAbort as exc:
            pipeline_trace("agent.run.dead_loop_abort", message=exc.user_message)
            return AgentRunResult(
                final_content=exc.user_message,
                messages=deepcopy(spec.initial_messages),
                stop_reason="dead_loop_abort",
            )

    AgentRunner.run = _run  # type: ignore[method-assign]
    return original_run


def _empty_trace_html() -> str:
    return (
        _TRACE_CSS
        + '<div class="exec-trace"><div class="exec-timeline">'
        + '<div class="exec-item"><div class="exec-status">等待提问...</div></div>'
        + "</div></div>"
    )


def _compose_web_assistant_message(
    *,
    think_title: str,
    think_body_html: str,
    answer: str,
    thinking_open: bool,
) -> str:
    """助手气泡：答案上方可折叠「思考」栏（默认完成后收起）"""
    open_attr = " open" if thinking_open else ""
    answer_text = (answer or "").strip()
    if not answer_text:
        answer_text = "正在整理回答…" if thinking_open else "（无文本回复）"
    return (
        f'<details class="ops-think"{open_attr}>'
        f"<summary>{_escape(think_title)}</summary>"
        f'<div class="ops-think-body">{think_body_html}</div>'
        f"</details>\n\n"
        f'<div class="ops-answer">\n\n{answer_text}\n\n</div>'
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


async def _stream_agent_turn_impl(
    bot: Any,
    message: str,
    session_key: str,
    builder: ExecutionTraceBuilder | None = None,
) -> AsyncIterator[tuple[str, str]]:
    """流式执行一轮对话（内部实现），yield (assistant_content, trace_html)"""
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

    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))

    inbound = agent_tools.prepare_guarded_inbound_message(
        message, session_key=session_key
    )
    if inbound.block_reply:
        blocked = agent_tools.format_user_visible_reply(inbound.block_reply)
        builder.mark_done()
        yield blocked, builder.render_html()
        return

    # 漏斗高分：通知 agentic_search 可跳过 structured_rewrite
    try:
        from intent_rules import set_turn_funnel_hint

        set_turn_funnel_hint(
            skip_as_rewrite=bool(getattr(inbound, "skip_as_rewrite", False)),
            as_intent=str(getattr(inbound, "as_intent", "") or ""),
            enriched_question=str(getattr(inbound, "enriched_question", "") or ""),
            query_type=str(getattr(inbound, "query_type", "") or ""),
            split_queries=list(getattr(inbound, "split_queries", None) or []),
        )
    except Exception:
        pass

    # W6：纯天气快路径，跳过多轮 Agent 工具循环
    weather_q = getattr(inbound, "enriched_question", None) or message
    weather_reply = await agent_tools.try_pure_weather_fast_path(weather_q)
    if weather_reply is not None:
        final = agent_tools.format_user_visible_reply(weather_reply)
        builder.set_tools_used(["weather_fast_path"])
        builder.set_current_step("天气快路径已完成")
        builder.mark_done()
        yield final, builder.render_html()
        return

    if inbound.need_amap_mcp:
        await bot._loop._connect_mcp()

    pass_message = inbound.pass_message
    need_amap = inbound.need_amap_mcp
    forbid_amap = agent_tools.forbids_amap_mcp(message)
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

        if not agent_tools.should_retry_amap_enforcement(
            need_amap=need_amap,
            tools_used=builder.tools_used_names,
            amap_retries=amap_retries,
            tools=builder.tools,
        ):
            break

        amap_retries += 1
        pass_message = agent_tools.build_amap_retry_message()

    final_content = agent_tools.format_user_visible_reply(final_content)
    builder.finalize_running_tools()
    builder.mark_done()
    yield final_content, builder.render_html()


async def stream_agent_turn(
    bot: Any,
    message: str,
    session_key: str,
    builder: ExecutionTraceBuilder | None = None,
) -> AsyncIterator[tuple[str, str]]:
    """流式执行一轮对话，yield (assistant_content, trace_html)"""
    from nanobot_config import agent_turn_context, is_langfuse_enabled

    builder = builder or ExecutionTraceBuilder(message)
    with agent_turn_context(message, session_id=session_key if is_langfuse_enabled() else None):
        async for chunk in _stream_agent_turn_impl(
            bot, message, session_key, builder=builder
        ):
            yield chunk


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
        suggestions = []
    out = [str(s).strip() for s in suggestions if str(s).strip()]
    if out:
        return out
    # 兜底：避免 prompt.yaml 键位错误时 Web 无推荐问题
    return [
        "4月胶带胶水类目的销售额是多少？",
        "查询订单号 2002175450414964344 包含哪些商品？",
        "4月胶带胶水类目销售额以及4月份的订单数量，计算得到平均每天单价是多少？",
    ]


# Gradio Web 对话壳：参考「用户灰气泡 + 助手文档风 + 底部胶囊输入」
_WEB_UI_CSS = """
@import url('https://fonts.googleapis.com/css2?family=Noto+Sans+SC:wght@400;500;600;700&family=Outfit:wght@600;700&display=swap');

:root {
  --ops-bg: #f7f7f5;
  --ops-surface: #ffffff;
  --ops-ink: #1a1a1a;
  --ops-muted: #6b7280;
  --ops-line: #e8e8e4;
  --ops-user-bubble: #efefec;
  --ops-accent: #1f2937;
  --ops-accent-soft: #fff3bf;
  --ops-shadow: 0 8px 28px rgba(26, 26, 26, 0.08);
  --ops-radius-pill: 28px;
  --ops-font: "Noto Sans SC", "PingFang SC", "Microsoft YaHei", sans-serif;
  --ops-display: "Outfit", "Noto Sans SC", sans-serif;
  /* 主内容与悬浮栏统一宽度 */
  --ops-content-w: 760px;
  /* 底部悬浮输入区预留高度，避免对话被挡住 */
  --ops-composer-h: 240px;
}

html, body {
  overflow-x: hidden;
  overflow-y: auto !important;
  height: auto !important;
  min-height: 100%;
}

.gradio-container {
  max-width: 920px !important;
  margin: 0 auto !important;
  font-family: var(--ops-font) !important;
  background: var(--ops-bg) !important;
  min-height: 100vh !important;
  padding-bottom: var(--ops-composer-h) !important;
  display: block !important;
  /* 避免 transform 破坏 position:fixed */
  transform: none !important;
  overflow: visible !important;
}
footer { display: none !important; }
.main,
.main > .wrap,
.fillable,
.contain {
  background: transparent !important;
  overflow: visible !important;
  transform: none !important;
  height: auto !important;
  min-height: 0 !important;
}

#ops-app {
  gap: 0 !important;
  min-height: 0 !important;
  display: flex !important;
  flex-direction: column !important;
  overflow: visible !important;
  transform: none !important;
  padding-bottom: 12px !important;
}

#ops-topbar {
  padding: 18px 8px 6px;
  width: min(var(--ops-content-w), calc(100vw - 24px)) !important;
  max-width: var(--ops-content-w) !important;
  margin-left: auto !important;
  margin-right: auto !important;
  box-sizing: border-box;
}
#ops-brand {
  font-family: var(--ops-display);
  font-size: 1.35rem;
  font-weight: 700;
  letter-spacing: -0.02em;
  color: var(--ops-ink);
  margin: 0;
  line-height: 1.2;
}
#ops-brand-sub {
  margin: 4px 0 0;
  font-size: 0.82rem;
  color: var(--ops-muted);
  font-weight: 400;
}

#ops-chat {
  border: none !important;
  background: transparent !important;
  box-shadow: none !important;
  position: relative;
  z-index: 1;
  flex: 1 1 auto !important;
  min-height: 180px !important;
  height: auto !important;
  max-height: none !important;
  overflow: visible !important;
  width: min(var(--ops-content-w), calc(100vw - 24px)) !important;
  max-width: var(--ops-content-w) !important;
  margin-left: auto !important;
  margin-right: auto !important;
  box-sizing: border-box !important;
}
/* 空态占位与悬浮栏同宽，避免初始界面过窄 */
#ops-chat .placeholder-content,
#ops-chat .placeholder,
#ops-chat .empty {
  width: 100% !important;
  max-width: 100% !important;
  display: block !important;
  box-sizing: border-box !important;
}
#ops-chat .placeholder p,
#ops-chat .empty p {
  max-width: 100% !important;
}
/* 取消对话区内嵌滚动，改用浏览器页面滚动 */
#ops-chat .wrapper,
#ops-chat .bubble-wrap,
#ops-chat .message-wrap,
#ops-chat [class*="bubble-gap"] {
  background: transparent !important;
  height: auto !important;
  max-height: none !important;
  min-height: 0 !important;
  overflow: visible !important;
  overflow-y: visible !important;
}
#ops-chat .wrapper {
  min-height: 180px !important;
}
#ops-chat .message-row {
  padding: 6px 4px !important;
}
/* 用户气泡：按文案撑开；仅外层上色/内边距，避免嵌套 .message 双倍增高 */
#ops-chat .message-row.user-row {
  max-width: min(88%, 720px) !important;
  width: max-content !important;
  margin-left: auto !important;
  padding: 2px 4px !important;
}
#ops-chat .message-row.user-row .flex-wrap,
#ops-chat .message-row.user-row .user.message,
#ops-chat .message-row.user-row .message.panel-full-width,
#ops-chat .message-row.user-row [data-testid="user"],
#ops-chat .message-row.user-row .message-content,
#ops-chat .message-row.user-row .message-content p {
  width: max-content !important;
  max-width: 100% !important;
  min-width: 0 !important;
  min-height: 0 !important;
  box-sizing: border-box !important;
  word-break: normal !important;
  overflow-wrap: break-word !important;
  /* normal：折叠 Gradio markdown 尾随 \\n，避免多出一行虚高 */
  white-space: normal !important;
}
#ops-chat .message-row.user-row > .flex-wrap > .user.message {
  background: var(--ops-user-bubble) !important;
  color: var(--ops-ink) !important;
  border: none !important;
  border-radius: 16px 16px 4px 16px !important;
  box-shadow: none !important;
  padding: 8px 14px !important;
  margin-top: 0 !important;
  font-size: 0.95rem !important;
  line-height: 1.45 !important;
  height: auto !important;
}
/* 内层 panel 取消再套一层 padding/背景 */
#ops-chat .message-row.user-row .user.message .message,
#ops-chat .message-row.user-row .message.panel-full-width {
  background: transparent !important;
  border: none !important;
  box-shadow: none !important;
  padding: 0 !important;
  margin: 0 !important;
  min-height: 0 !important;
  width: max-content !important;
}
/* 覆盖 Gradio .message-content 的 padding / min-height / flex */
#ops-chat .message-row.user-row .message-content {
  padding: 0 !important;
  margin: 0 !important;
  min-height: 0 !important;
  display: block !important;
  align-items: unset !important;
  line-height: 1.45 !important;
}
#ops-chat .message-row.user-row .message-content .prose,
#ops-chat .message-row.user-row .message-content p {
  margin: 0 !important;
  padding: 0 !important;
  line-height: 1.45 !important;
}
/* 助手：无气泡，文档风正文 */
#ops-chat .message-row.bot-row .message,
#ops-chat .bot .message,
#ops-chat [data-testid="bot"] .message {
  background: transparent !important;
  border: none !important;
  box-shadow: none !important;
  padding: 4px 6px !important;
  max-width: 100% !important;
  color: var(--ops-ink) !important;
  font-size: 0.98rem !important;
  line-height: 1.7 !important;
}
#ops-chat .bot .message h1,
#ops-chat .bot .message h2,
#ops-chat .bot .message h3,
#ops-chat [data-testid="bot"] .message strong {
  color: var(--ops-ink);
}
#ops-chat .avatar-container,
#ops-chat .avatar {
  display: none !important;
}
#ops-chat .placeholder,
#ops-chat .empty {
  color: var(--ops-muted) !important;
}

#ops-status {
  display: none !important;
}

/* 对话内可折叠「思考」栏（对齐参考：灰字 + 左侧竖线） */
#ops-chat .ops-think {
  margin: 0 0 14px !important;
  padding: 0 !important;
  border: none !important;
  background: transparent !important;
  max-width: 100% !important;
}
#ops-chat .ops-think > summary {
  list-style: none !important;
  cursor: pointer !important;
  color: #9ca3af !important;
  font-size: 0.88rem !important;
  font-weight: 400 !important;
  line-height: 1.4 !important;
  user-select: none;
  display: inline-flex !important;
  align-items: center;
  gap: 6px;
  padding: 0 !important;
}
#ops-chat .ops-think > summary::-webkit-details-marker {
  display: none !important;
}
/* 收起向右、展开向下：矢量箭头，避免字符错位 */
#ops-chat .ops-think > summary::after {
  content: "" !important;
  display: inline-block !important;
  width: 10px !important;
  height: 10px !important;
  flex: 0 0 10px !important;
  margin-left: 2px;
  background-color: #9ca3af !important;
  -webkit-mask-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Cpath fill='%23000' d='M3.47 5.97a.75.75 0 0 1 1.06 0L8 9.44l3.47-3.47a.75.75 0 1 1 1.06 1.06l-4 4a.75.75 0 0 1-1.06 0l-4-4a.75.75 0 0 1 0-1.06z'/%3E%3C/svg%3E") !important;
  mask-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Cpath fill='%23000' d='M3.47 5.97a.75.75 0 0 1 1.06 0L8 9.44l3.47-3.47a.75.75 0 1 1 1.06 1.06l-4 4a.75.75 0 0 1-1.06 0l-4-4a.75.75 0 0 1 0-1.06z'/%3E%3C/svg%3E") !important;
  -webkit-mask-size: contain !important;
  mask-size: contain !important;
  -webkit-mask-repeat: no-repeat !important;
  mask-repeat: no-repeat !important;
  -webkit-mask-position: center !important;
  mask-position: center !important;
  transform: rotate(-90deg);
  transform-origin: 50% 50%;
  transition: transform 0.15s ease;
}
#ops-chat .ops-think[open] > summary::after {
  transform: rotate(0deg);
}
#ops-chat .ops-think-body {
  margin: 8px 0 2px !important;
  padding: 2px 0 6px 14px !important;
  border-left: 2px solid #e5e7eb !important;
  color: #9ca3af !important;
  font-size: 0.86rem !important;
  line-height: 1.7 !important;
}
#ops-chat .ops-think-body .ops-think-list {
  margin: 0 !important;
  padding-left: 1.05em !important;
}
#ops-chat .ops-think-body .ops-think-list li {
  margin: 0 0 6px !important;
}
#ops-chat .ops-think-body .ops-think-list li:last-child {
  margin-bottom: 0 !important;
}
#ops-chat .ops-answer {
  color: var(--ops-ink) !important;
  font-size: 0.98rem !important;
  line-height: 1.7 !important;
}
#ops-chat .ops-answer table {
  border-collapse: collapse;
  width: 100%;
  margin: 10px 0 6px;
  font-size: 0.92rem;
}
#ops-chat .ops-answer th {
  background: #e8f0fa !important;
  color: var(--ops-ink);
  font-weight: 600;
  padding: 8px 10px;
  border: 1px solid #d7e3f2;
  text-align: left;
}
#ops-chat .ops-answer td {
  padding: 8px 10px;
  border: 1px solid #e5e7eb;
  background: #fff;
}

/* 输入区：视口底部固定；内层卡片包裹推荐问题 + 输入栏 */
#ops-composer {
  position: fixed !important;
  left: 50% !important;
  bottom: 0 !important;
  transform: translateX(-50%) !important;
  z-index: 1000 !important;
  width: min(var(--ops-content-w), calc(100vw - 24px)) !important;
  max-width: var(--ops-content-w) !important;
  margin: 0 !important;
  padding: 12px 0 16px !important;
  background: linear-gradient(
    to top,
    var(--ops-bg) 65%,
    rgba(247, 247, 245, 0.88) 85%,
    rgba(247, 247, 245, 0)
  ) !important;
  box-shadow: none !important;
  flex: none !important;
  box-sizing: border-box !important;
}
#ops-composer-card {
  padding: 20px !important;
  gap: 12px !important;
  background: var(--ops-surface) !important;
  border: 1px solid var(--ops-line) !important;
  border-radius: 20px !important;
  box-shadow: var(--ops-shadow) !important;
  box-sizing: border-box !important;
}
#ops-composer-card > .gap {
  gap: 12px !important;
}
/* 推荐问题：优先单行；放不下则换行到下一行，文案完整不截断 */
#ops-chips {
  display: flex !important;
  flex-wrap: wrap !important;
  gap: 8px !important;
  margin: 0 !important;
  justify-content: flex-start !important;
  align-items: flex-start !important;
}
#ops-chips > * {
  flex: 0 1 auto !important;
  width: auto !important;
  max-width: 100% !important;
}
#ops-chips button {
  border-radius: 999px !important;
  border: 1px solid var(--ops-line) !important;
  background: #fafaf8 !important;
  color: #374151 !important;
  font-size: 0.78rem !important;
  padding: 7px 14px !important;
  box-shadow: none !important;
  max-width: 100% !important;
  width: auto !important;
  height: auto !important;
  white-space: normal !important;
  word-break: break-word !important;
  overflow-wrap: anywhere !important;
  line-height: 1.35 !important;
  text-align: left !important;
  overflow: visible !important;
  text-overflow: unset !important;
  cursor: pointer !important;
}
#ops-chips button:hover {
  background: #f3f3f0 !important;
}
/* 输入行：发送相对输入框垂直居中 */
#ops-input-row {
  align-items: center !important;
  gap: 10px !important;
  margin: 0 !important;
}
#ops-input-row > * {
  align-self: center !important;
}
#ops-input-row textarea,
#ops-input-row .scroll-hide textarea {
  background: #f7f7f5 !important;
  border: 1px solid var(--ops-line) !important;
  border-radius: 12px !important;
  box-shadow: none !important;
}
#ops-send {
  min-width: 88px !important;
  height: auto !important;
  min-height: 42px !important;
  align-self: center !important;
  border-radius: 12px !important;
  background: #1f2937 !important;
  color: #fff !important;
  font-weight: 600 !important;
}

@media (max-width: 720px) {
  .gradio-container { max-width: 100% !important; padding: 0 8px var(--ops-composer-h) !important; }
  #ops-chat .message-row.user-row .message,
  #ops-chat .user .message {
    max-width: 92% !important;
  }
  #ops-brand { font-size: 1.15rem; }
  #ops-topbar,
  #ops-chat,
  #ops-composer {
    width: calc(100vw - 16px) !important;
    max-width: none !important;
  }
  #ops-composer {
    padding-bottom: 12px !important;
  }
  #ops-composer-card {
    padding: 20px !important;
    border-radius: 16px !important;
  }
  :root { --ops-composer-h: 260px; }
}
"""


def run_gradio(bot: Any, host: str, port: int) -> None:
    """Gradio Web：品牌 + 对话 + 推荐问题 + 标准可编辑输入/发送"""
    import gradio as gr
    import uuid

    suggestions = _load_prompt_suggestions()
    print(f"Web 推荐问题数量: {len(suggestions)}", flush=True)

    def _web_session_key(request: Any = None) -> str:
        """按浏览器会话隔离，避免 web:default 串话。"""
        try:
            headers = getattr(request, "headers", None) or {}
            cookie = str(headers.get("cookie") or headers.get("Cookie") or "")
            session_hash = str(getattr(request, "session_hash", "") or "").strip()
            if session_hash:
                return f"web:{session_hash}"
            if "gradio_session" in cookie:
                for part in cookie.split(";"):
                    part = part.strip()
                    if part.startswith("gradio_session="):
                        return f"web:{part.split('=', 1)[1][:64]}"
        except Exception:
            pass
        return f"web:{uuid.uuid4().hex[:16]}"

    def append_user_message(
        message: str,
        history: list[dict[str, str]] | None,
    ):
        """同步上屏用户消息并清空输入（queue=False，不进推理队列）"""
        history = list(history or [])
        text = str(message or "").strip()
        if not text:
            return history, message or ""
        history.append({"role": "user", "content": text})
        return history, ""

    async def stream_assistant(
        history: list[dict[str, str]] | None,
        request: Any = None,
    ):
        """异步流式生成助手回复（含可折叠思考栏）"""
        history = list(history or [])
        user_message = ""
        for item in reversed(history):
            if isinstance(item, dict) and item.get("role") == "user":
                user_message = str(item.get("content") or "").strip()
                break
        if not user_message:
            yield history
            return

        session_key = _web_session_key(request)
        builder = ExecutionTraceBuilder(user_message)
        yield history + [
            {
                "role": "assistant",
                "content": _compose_web_assistant_message(
                    think_title="思考中…",
                    think_body_html=builder.render_think_body_html(),
                    answer="",
                    thinking_open=True,
                ),
            }
        ]

        final_content = ""
        async for content, _trace_html in stream_agent_turn(
            bot, user_message, session_key, builder=builder
        ):
            final_content = content or final_content
            streaming_history = list(history)
            streaming_history.append(
                {
                    "role": "assistant",
                    "content": _compose_web_assistant_message(
                        think_title="思考中…",
                        think_body_html=builder.render_think_body_html(),
                        answer=final_content or "",
                        thinking_open=True,
                    ),
                }
            )
            yield streaming_history

        history.append(
            {
                "role": "assistant",
                "content": _compose_web_assistant_message(
                    think_title="思考已完成",
                    think_body_html=builder.render_think_body_html(),
                    answer=final_content or "（无文本回复）",
                    thinking_open=False,
                ),
            }
        )
        yield history

    theme = gr.themes.Soft(
        primary_hue="stone",
        secondary_hue="stone",
        neutral_hue="stone",
        font=[gr.themes.GoogleFont("Noto Sans SC"), "PingFang SC", "sans-serif"],
    ).set(
        body_background_fill="#f7f7f5",
        block_background_fill="#ffffff",
        border_color_primary="#e8e8e4",
        button_primary_background_fill="#1f2937",
        button_primary_text_color="#ffffff",
    )

    with gr.Blocks(
        title="美团运营 AI 助手",
        css=_WEB_UI_CSS,
        theme=theme,
    ) as demo:
        with gr.Column(elem_id="ops-app", elem_classes=["ops-app"]):
            with gr.Column(elem_id="ops-topbar"):
                gr.HTML(
                    "<div>"
                    '<p id="ops-brand">美团运营 AI 助手</p>'
                    '<p id="ops-brand-sub">鲸条甄选超市（大居店）· 报表与订单问答</p>'
                    "</div>"
                )

            chatbot = gr.Chatbot(
                elem_id="ops-chat",
                height=None,
                type="messages",
                show_label=False,
                show_copy_button=True,
                render_markdown=True,
                sanitize_html=False,
                placeholder="<p style='color:#9ca3af;text-align:center;padding:48px 16px'>"
                "问类目销售额、订单退款或流量趋势<br/>"
                "<span style='font-size:0.85em'>点击下方推荐问题，或直接输入</span></p>",
            )

            with gr.Column(elem_id="ops-composer"):
                with gr.Column(elem_id="ops-composer-card"):
                    chip_buttons: list[Any] = []
                    chip_texts: list[str] = []
                    if suggestions:
                        with gr.Row(elem_id="ops-chips"):
                            for q in suggestions[:3]:
                                # 完整文案；CSS 负责一行优先、放不下再折行
                                chip_buttons.append(
                                    gr.Button(q, size="sm", elem_classes=["ops-chip"])
                                )
                                chip_texts.append(q)

                    # 输入+发送：发送相对输入框垂直居中
                    with gr.Row(elem_id="ops-input-row", equal_height=False):
                        msg = gr.Textbox(
                            label="输入问题",
                            show_label=False,
                            placeholder="提问题，找答案",
                            lines=2,
                            max_lines=6,
                            interactive=True,
                            autofocus=True,
                            scale=5,
                        )
                        submit = gr.Button(
                            "发送",
                            elem_id="ops-send",
                            variant="primary",
                            scale=1,
                            interactive=True,
                        )

        # 先 queue=False 立刻上屏用户消息，再进队列流式回答（避免排队 2～3s 空白）
        submit.click(
            append_user_message,
            inputs=[msg, chatbot],
            outputs=[chatbot, msg],
            queue=False,
        ).then(
            stream_assistant,
            inputs=[chatbot],
            outputs=[chatbot],
        )
        msg.submit(
            append_user_message,
            inputs=[msg, chatbot],
            outputs=[chatbot, msg],
            queue=False,
        ).then(
            stream_assistant,
            inputs=[chatbot],
            outputs=[chatbot],
        )

        for btn, full_q in zip(chip_buttons, chip_texts):
            btn.click(
                fn=lambda q=full_q: q,
                outputs=msg,
                show_progress="hidden",
            )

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
    pipeline_trace(
        "dingtalk.inbound.busy_skip",
        session_key=effective_key,
        question=raw,
        eta=eta,
    )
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


def _dingtalk_markdown_title(content: str, *, default: str = "回复") -> str:
    """钉钉 sampleMarkdown 的 title（会话列表预览）；避免框架默认 Nanobot Reply。"""
    import re

    for raw in str(content or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith(">"):
            line = line.lstrip(">").strip()
        if not line:
            continue
        # 去掉简单 markdown 标记，取首行作预览
        line = re.sub(r"[*_`#]+", "", line).strip()
        if line:
            return line[:40]
    return default


def _patch_dingtalk_channel_group_quote_reply() -> tuple[Any, Any, Any]:
    """钉钉群聊出站：引用回复 + 进度发送/撤回（返回 processQueryKey）"""
    import json
    from dataclasses import replace

    from nanobot.bus.events import OutboundMessage
    from nanobot.channels.dingtalk import DingTalkChannel

    original_send = DingTalkChannel.send
    original_start = DingTalkChannel.start
    original_send_markdown = DingTalkChannel._send_markdown_text

    async def _start_and_register(self: Any) -> None:
        agent_tools.register_dingtalk_channel(self)
        await original_start(self)

    async def _send_markdown_text_with_title(
        self: Any, token: str, chat_id: str, content: str
    ) -> bool:
        """正式回复 Markdown：title 用正文首行，会话列表不再显示 Nanobot Reply"""
        return await self._send_batch_message(
            token,
            chat_id,
            "sampleMarkdown",
            {"text": content, "title": _dingtalk_markdown_title(content)},
        )

    async def _send_batch_message_returning_key(
        self: Any,
        token: str,
        chat_id: str,
        msg_key: str,
        msg_param: dict[str, Any],
    ) -> str | None:
        """发送消息并解析 processQueryKey（进度气泡用）"""
        if not self._http:
            self.logger.warning("HTTP client not initialized, cannot send progress")
            return None
        headers = {"x-acs-dingtalk-access-token": token}
        if chat_id.startswith("group:"):
            url = "https://api.dingtalk.com/v1.0/robot/groupMessages/send"
            payload = {
                "robotCode": self.config.client_id,
                "openConversationId": chat_id[6:],
                "msgKey": msg_key,
                "msgParam": json.dumps(msg_param, ensure_ascii=False),
            }
        else:
            url = "https://api.dingtalk.com/v1.0/robot/oToMessages/batchSend"
            payload = {
                "robotCode": self.config.client_id,
                "userIds": [chat_id],
                "msgKey": msg_key,
                "msgParam": json.dumps(msg_param, ensure_ascii=False),
            }
        try:
            resp = await self._http.post(url, json=payload, headers=headers)
            body = resp.text
            if resp.status_code != 200:
                self.logger.error(
                    "progress send failed msgKey={} status={} body={}",
                    msg_key,
                    resp.status_code,
                    body[:500],
                )
                return None
            try:
                result = resp.json()
            except Exception:
                result = {}
            errcode = result.get("errcode")
            if errcode is None:
                errcode = result.get("code")
            if errcode not in (None, 0, "0"):
                self.logger.error(
                    "progress send api error msgKey={} errcode={} body={}",
                    msg_key,
                    errcode,
                    body[:500],
                )
                return None
            key = _extract_dingtalk_process_query_key(result)
            if not key:
                self.logger.warning(
                    "progress send missing processQueryKey msgKey={} body={}",
                    msg_key,
                    body[:500],
                )
            return key
        except Exception:
            self.logger.exception("Error sending progress message msgKey={}", msg_key)
            return None

    async def send_markdown_returning_key(self: Any, chat_id: str, content: str) -> str | None:
        """发送 Markdown 进度文案，返回 processQueryKey"""
        token = await self._get_access_token()
        if not token:
            return None
        return await _send_batch_message_returning_key(
            self,
            token,
            chat_id,
            "sampleMarkdown",
            {"text": content, "title": "进度"},
        )

    async def recall_robot_messages(self: Any, chat_id: str, process_query_keys: list[str]) -> bool:
        """撤回机器人消息：群聊 groupMessages/recall，单聊 otoMessages/batchRecall"""
        keys = [str(k) for k in process_query_keys if k]
        if not keys:
            return True
        token = await self._get_access_token()
        if not token or not self._http:
            return False
        headers = {"x-acs-dingtalk-access-token": token}
        if chat_id.startswith("group:"):
            url = "https://api.dingtalk.com/v1.0/robot/groupMessages/recall"
            payload = {
                "openConversationId": chat_id[6:],
                "robotCode": self.config.client_id,
                "processQueryKeys": keys,
            }
        else:
            url = "https://api.dingtalk.com/v1.0/robot/otoMessages/batchRecall"
            payload = {
                "robotCode": self.config.client_id,
                "processQueryKeys": keys,
            }
        try:
            resp = await self._http.post(url, json=payload, headers=headers)
            body = resp.text
            if resp.status_code != 200:
                self.logger.warning(
                    "recall failed status={} body={}",
                    resp.status_code,
                    body[:500],
                )
                return False
            try:
                result = resp.json()
            except Exception:
                result = {}
            errcode = result.get("errcode")
            if errcode is None:
                errcode = result.get("code")
            if errcode not in (None, 0, "0"):
                self.logger.warning(
                    "recall api error errcode={} body={}",
                    errcode,
                    body[:500],
                )
                return False
            # 部分接口用 failedResult 表示部分失败
            failed = result.get("failedResult")
            if isinstance(failed, dict) and failed:
                self.logger.warning("recall partial fail failedResult={}", failed)
                return False
            return True
        except Exception:
            self.logger.exception("Error recalling dingTalk messages")
            return False

    async def _send_with_group_quote(self: Any, msg: OutboundMessage) -> None:
        agent_tools.register_dingtalk_channel(self)
        meta = dict(msg.metadata or {})
        content = str(msg.content or "")
        # 空内容出站不撤进度（避免中间空包提前清掉进度状态）
        # 最终答案出站前先撤回进度气泡
        if content.strip() and not meta.get("_progress"):
            scope = agent_tools.resolve_dingtalk_progress_session_key(
                msg.chat_id,
                meta,
            )
            if scope and agent_tools.is_dingtalk_progress_enabled():
                await agent_tools.dingtalk_progress_finalize(scope)
        pipeline_trace(
            "dingtalk.outbound.send",
            chat_id=msg.chat_id,
            content_len=len(content),
            sender_id=str(meta.get("sender_id") or ""),
        )
        wrapped = agent_tools.wrap_dingtalk_outbound_content(
            msg.content,
            chat_id=msg.chat_id,
            metadata=meta,
        )
        if wrapped != msg.content:
            msg = replace(msg, content=wrapped, metadata={**meta, "_dingtalk_quote_applied": True})
        await original_send(self, msg)
        pipeline_trace(
            "dingtalk.outbound.sent",
            chat_id=msg.chat_id,
            content_len=len(msg.content or ""),
        )

    DingTalkChannel.start = _start_and_register  # type: ignore[method-assign]
    DingTalkChannel.send = _send_with_group_quote  # type: ignore[method-assign]
    DingTalkChannel._send_markdown_text = _send_markdown_text_with_title  # type: ignore[method-assign]
    DingTalkChannel.send_markdown_returning_key = send_markdown_returning_key  # type: ignore[method-assign]
    DingTalkChannel.recall_robot_messages = recall_robot_messages  # type: ignore[method-assign]
    return original_send, original_start, original_send_markdown


def _extract_dingtalk_process_query_key(payload: dict[str, Any]) -> str | None:
    """从钉钉发消息响应中解析 processQueryKey（兼容嵌套 result/body）"""
    if not isinstance(payload, dict):
        return None

    def _from_obj(obj: Any) -> str | None:
        if not isinstance(obj, dict):
            return None
        key = obj.get("processQueryKey")
        if key:
            return str(key)
        keys = obj.get("processQueryKeys")
        if isinstance(keys, list) and keys:
            return str(keys[0])
        return None

    direct = _from_obj(payload)
    if direct:
        return direct
    for nest in ("result", "body", "data"):
        nested = payload.get(nest)
        found = _from_obj(nested)
        if found:
            return found
        if isinstance(nested, str) and nested.strip():
            # 少数接口 result 直接是 key 字符串
            return nested.strip()
    return None


def _patch_message_bus_pipeline_trace() -> tuple[Any, Any]:
    """MessageBus 入站/出站队列节点日志"""
    from nanobot.bus.queue import MessageBus

    original_publish_inbound = MessageBus.publish_inbound
    original_publish_outbound = MessageBus.publish_outbound

    async def _publish_inbound(self: Any, msg: Any) -> None:
        if getattr(msg, "channel", None) == "dingtalk":
            pipeline_trace(
                "dingtalk.inbound.queued",
                chat_id=msg.chat_id,
                sender_id=msg.sender_id,
                question=str(getattr(msg, "content", "") or "").strip(),
            )
        await original_publish_inbound(self, msg)

    async def _publish_outbound(self: Any, msg: Any) -> None:
        if getattr(msg, "channel", None) == "dingtalk":
            pipeline_trace(
                "dingtalk.outbound.queued",
                chat_id=msg.chat_id,
                content_len=len(getattr(msg, "content", "") or ""),
            )
        await original_publish_outbound(self, msg)

    MessageBus.publish_inbound = _publish_inbound  # type: ignore[method-assign]
    MessageBus.publish_outbound = _publish_outbound  # type: ignore[method-assign]
    return original_publish_inbound, original_publish_outbound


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
        original_question = str(msg.content or "").strip()
        pipeline_trace(
            "dingtalk.dispatch.start",
            session_key=session_key,
            scope_key=scope_key,
            chat_id=msg.chat_id,
            sender_id=msg.sender_id,
            question=original_question,
        )
        acquired = await _dingtalk_single_chat_gate.try_acquire(scope_key)
        if not acquired:
            meta = dict(msg.metadata or {})
            eta = agent_tools.dingtalk_busy_remaining_seconds(session_key, agent=self)
            pipeline_trace(
                "dingtalk.dispatch.busy",
                session_key=session_key,
                scope_key=scope_key,
                eta=eta,
                question=original_question,
            )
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
        meta["dingtalk_quote_question"] = original_question
        from nanobot_config import agent_turn_context, is_langfuse_enabled

        # 须在 prepare 前打开 agent_turn，意图 SubAgent 才能挂到同一 trace
        with agent_turn_context(
            original_question,
            session_id=session_key if is_langfuse_enabled() else None,
        ):
            inbound = agent_tools.prepare_guarded_inbound_message(
                original_question, session_key=session_key
            )
            if inbound.block_reply:
                pipeline_trace(
                    "dingtalk.dispatch.blocked",
                    session_key=session_key,
                    question=original_question,
                )
                await self.bus.publish_outbound(
                    OutboundMessage(
                        channel=msg.channel,
                        chat_id=msg.chat_id,
                        content=agent_tools.wrap_dingtalk_outbound_content(
                            inbound.block_reply,
                            chat_id=msg.chat_id,
                            sender_name=str(meta.get("sender_name") or ""),
                            question=original_question,
                            metadata=meta,
                        ),
                        metadata={**meta, "_dingtalk_quote_applied": True},
                    )
                )
                await _dingtalk_single_chat_gate.release(scope_key)
                return

            try:
                from intent_rules import set_turn_funnel_hint

                set_turn_funnel_hint(
                    skip_as_rewrite=bool(getattr(inbound, "skip_as_rewrite", False)),
                    as_intent=str(getattr(inbound, "as_intent", "") or ""),
                    enriched_question=str(getattr(inbound, "enriched_question", "") or ""),
                    query_type=str(getattr(inbound, "query_type", "") or ""),
                    split_queries=list(getattr(inbound, "split_queries", None) or []),
                )
            except Exception:
                pass

            # W6：钉钉纯天气快路径
            weather_q = getattr(inbound, "enriched_question", None) or original_question
            weather_reply = await agent_tools.try_pure_weather_fast_path(weather_q)
            if weather_reply is not None:
                pipeline_trace(
                    "dingtalk.dispatch.weather_fast_path",
                    session_key=session_key,
                    question=original_question,
                )
                await self.bus.publish_outbound(
                    OutboundMessage(
                        channel=msg.channel,
                        chat_id=msg.chat_id,
                        content=agent_tools.wrap_dingtalk_outbound_content(
                            weather_reply,
                            chat_id=msg.chat_id,
                            sender_name=str(meta.get("sender_name") or ""),
                            question=original_question,
                            metadata=meta,
                        ),
                        metadata={**meta, "_dingtalk_quote_applied": True},
                    )
                )
                await _dingtalk_single_chat_gate.release(scope_key)
                return

            if inbound.need_amap_mcp:
                pipeline_trace("dingtalk.dispatch.connect_mcp", session_key=session_key)
                await self._connect_mcp()

            msg = dataclasses.replace(msg, content=inbound.pass_message, metadata=meta)
            agent_tools.start_dingtalk_turn(session_key, original_question)
            progress_scope_token = agent_tools.bind_dingtalk_progress_scope(session_key)
            pipeline_trace(
                "dingtalk.turn.start",
                session_key=session_key,
                need_amap_mcp=inbound.need_amap_mcp,
                eta=agent_tools.estimate_dingtalk_query_seconds(original_question),
                question=original_question,
            )
            try:
                await agent_tools.dingtalk_progress_set_stage(
                    session_key,
                    msg.chat_id,
                    "received",
                    eta_seconds=agent_tools.estimate_dingtalk_query_seconds(original_question),
                    sender_name=str(meta.get("sender_name") or ""),
                )
                pass_message = inbound.pass_message
                need_amap = inbound.need_amap_mcp
                current_msg = dataclasses.replace(msg, content=pass_message, metadata=meta)
                amap_retries = 0
                while True:
                    await original_dispatch(self, current_msg)
                    if not agent_tools.should_retry_amap_enforcement(
                        need_amap=need_amap,
                        tools_used=agent_tools.tools_used_in_latest_turn(self, session_key),
                        amap_retries=amap_retries,
                        tools=self.tools,
                    ):
                        break
                    amap_retries += 1
                    pipeline_trace(
                        "dingtalk.turn.amap_retry",
                        session_key=session_key,
                        retry=amap_retries,
                    )
                    current_msg = dataclasses.replace(
                        current_msg,
                        content=agent_tools.build_amap_retry_message(),
                    )
            finally:
                pipeline_trace(
                    "dingtalk.turn.end",
                    session_key=session_key,
                    question=original_question,
                )
                try:
                    await agent_tools.dingtalk_progress_finalize(session_key)
                except Exception:
                    logger.exception(
                        "dingtalk progress finalize failed session={}", session_key
                    )
                agent_tools.reset_dingtalk_progress_scope(progress_scope_token)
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
                if msg.channel == "dingtalk":
                    pipeline_trace(
                        "dingtalk.inbound.received",
                        session_key=effective_key,
                        chat_id=msg.chat_id,
                        sender_id=msg.sender_id,
                        question=raw,
                    )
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
    original_agent_runner_run = _patch_agent_runner_dead_loop_abort()

    @classmethod
    def _from_config_with_operations_tools(cls, config: Any, bus: Any, **extra: Any) -> Any:
        hooks = list(extra.pop("hooks", None) or [])
        hooks.extend(_build_gateway_agent_hooks())
        agent = original_from_config(cls, config, bus, hooks=hooks, **extra)
        names = agent_tools.register_operations_tools(agent.tools)
        print(f"已注册运营工具: {', '.join(names)}", flush=True)
        return agent

    AgentLoop.from_config = _from_config_with_operations_tools  # type: ignore[method-assign]
    original_dispatch, original_run = _patch_agent_loop_for_dingtalk_single_turn()
    original_dingtalk_send, original_dingtalk_start, original_dingtalk_markdown = (
        _patch_dingtalk_channel_group_quote_reply()
    )
    from nanobot_config import is_log_qa_enabled

    original_publish_inbound: Any = None
    original_publish_outbound: Any = None
    if is_log_qa_enabled():
        original_publish_inbound, original_publish_outbound = _patch_message_bus_pipeline_trace()
    try:
        from nanobot.config.loader import resolve_config_env_vars, set_config_path

        set_config_path(config_path)
        config = resolve_config_env_vars(load_config(config_path))
        print("Gateway 启动中（钉钉等通道）...", flush=True)
        _run_gateway(config, port=port)
    finally:
        from nanobot.bus.queue import MessageBus
        from nanobot.channels.dingtalk import DingTalkChannel

        if original_publish_inbound is not None and original_publish_outbound is not None:
            MessageBus.publish_inbound = original_publish_inbound  # type: ignore[method-assign]
            MessageBus.publish_outbound = original_publish_outbound  # type: ignore[method-assign]
        DingTalkChannel.send = original_dingtalk_send  # type: ignore[method-assign]
        DingTalkChannel.start = original_dingtalk_start  # type: ignore[method-assign]
        DingTalkChannel._send_markdown_text = original_dingtalk_markdown  # type: ignore[method-assign]
        for attr in ("send_markdown_returning_key", "recall_robot_messages"):
            if hasattr(DingTalkChannel, attr):
                delattr(DingTalkChannel, attr)
        AgentLoop._dispatch = original_dispatch  # type: ignore[method-assign]
        AgentLoop.run = original_run  # type: ignore[method-assign]
        AgentLoop.from_config = classmethod(original_from_config)  # type: ignore[method-assign]
        from nanobot.agent.runner import AgentRunner

        AgentRunner.run = original_agent_runner_run  # type: ignore[method-assign]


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
