# -*- coding: utf-8 -*-
"""Agentic Search 编排器：规划、多轮检索、跨源 RAG+SQL、证据汇总"""

from __future__ import annotations

import json
import re
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Callable

import yaml
from openai import OpenAI

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_TOML_PATH = PROJECT_ROOT / "config.toml"
PROMPT_YAML_PATH = PROJECT_ROOT / "prompt.yaml"

# 意图分类关键词
SQL_KEYWORDS = (
    "订单号",
    "订单编号",
    "退款",
    "售后",
    "问题单",
    "聚合",
    "统计",
    "mysql",
    "联查",
    "join",
    "order_no",
    "display_order_no",
    "按城市",
    "按日期",
    "记录数",
)
RAG_KEYWORDS = (
    "类目",
    "流量",
    "曝光",
    "转化",
    "sku",
    "销售额",
    "评价",
    "报表",
    "热销",
    "财务",
    "成交",
    "渠道",
    "商品销售",
    "条码",
    "upc",
)
ORDER_NO_RE = re.compile(r"\d{15,20}")
SKU_CODE_RE = re.compile(r"\b[A-Z]{0,3}\d{4,12}\b", re.I)
BARCODE_RE = re.compile(r"\d{10,14}")

SQL_FAIL_MARKERS = (
    "无法生成有效 SQL",
    "查询无结果",
    "SQL 执行失败",
    "订单库查询失败",
)


class TaskType(str, Enum):
    RAG = "rag"
    SQL = "sql"


class Intent(str, Enum):
    RAG = "rag"
    SQL = "sql"
    MIXED = "mixed"


@dataclass
class SubTask:
    """子搜索任务"""

    task_id: str
    task_type: TaskType
    query: str
    source_question: str = ""


@dataclass
class RagAttemptTrace:
    """单次 RAG 检索尝试"""

    attempt: int
    query: str
    top_rerank_score: float
    direct_hit_count: int
    sufficient: bool
    rewrite_reason: str = ""
    elapsed_ms: float = 0.0


@dataclass
class SqlAttemptTrace:
    """单次 SQL 查询尝试"""

    attempt: int
    query: str
    success: bool
    rewrite_reason: str = ""
    elapsed_ms: float = 0.0


@dataclass
class SubTaskResult:
    """子任务执行结果"""

    task: SubTask
    rag_results: list[Any] = field(default_factory=list)
    rag_trace: Any | None = None
    rag_attempts: list[RagAttemptTrace] = field(default_factory=list)
    sql_output: str = ""
    sql_attempts: list[SqlAttemptTrace] = field(default_factory=list)
    context: str = ""
    citations: str = ""
    error: str = ""


@dataclass
class SearchTrace:
    """Agentic Search 全过程追踪"""

    question: str
    intent: str
    sub_tasks: list[SubTask] = field(default_factory=list)
    sub_results: list[SubTaskResult] = field(default_factory=list)
    planner_calls: int = 0
    total_elapsed_ms: float = 0.0
    notes: list[str] = field(default_factory=list)


def load_config() -> dict[str, Any]:
    with CONFIG_TOML_PATH.open("rb") as f:
        return tomllib.load(f) or {}


def get_agentic_search_config() -> dict[str, Any]:
    return load_config().get("agentic_search", {})


def load_agentic_search_prompts() -> dict[str, Any]:
    with PROMPT_YAML_PATH.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data.get("agentic_search", {})


def _get_llm_credentials() -> tuple[str, str]:
    cfg = load_config().get("rag_qa", {})
    import os

    api_key = os.getenv("DEV_AGI_API_KEY") or cfg.get("dev_agi_api_key")
    base_url = os.getenv("DEV_AGI_URL") or cfg.get("dev_agi_url")
    if not api_key or not base_url:
        raise ValueError(
            "缺少 DEV_AGI_API_KEY 或 DEV_AGI_URL 环境变量（参考 at/DEV_AGI进行LLM请求.py）"
        )
    return api_key, base_url


def _get_llm_model() -> str:
    cfg = load_config().get("rag_qa", {})
    return str(cfg.get("llm_model", "qwen3.6-plus"))


def call_llm(system: str, user: str) -> str:
    """调用 AGICTO LLM"""
    api_key, base_url = _get_llm_credentials()
    client = OpenAI(api_key=api_key, base_url=base_url, timeout=120.0)
    response = client.chat.completions.create(
        model=_get_llm_model(),
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    )
    return (response.choices[0].message.content or "").strip()


def _format_prompt_template(template: str) -> str:
    today = datetime.now().date()
    return (
        template.replace("{current_date}", today.isoformat())
        .replace("{current_year}", str(today.year))
    )


def classify_intent(question: str) -> Intent:
    """规则优先的意图分类：RAG / SQL / MIXED"""
    q_lower = question.lower()
    has_order_no = bool(ORDER_NO_RE.search(question))
    has_sql = has_order_no or any(
        kw in q_lower or kw in question for kw in SQL_KEYWORDS
    )
    has_rag_kw = any(kw in q_lower or kw in question for kw in RAG_KEYWORDS)
    if has_rag_kw:
        has_rag = True
    elif has_order_no:
        # 长订单号不当作 SKU/条码，避免误判为 MIXED
        has_rag = False
    else:
        has_rag = bool(SKU_CODE_RE.search(question) or BARCODE_RE.search(question))
    if has_sql and has_rag:
        return Intent.MIXED
    if has_sql:
        return Intent.SQL
    if has_rag:
        return Intent.RAG

    cfg = get_agentic_search_config()
    if cfg.get("use_llm_classify", True):
        prompts = load_agentic_search_prompts()
        system = _format_prompt_template(
            prompts.get("classify_prompt", "只回答 rag、sql 或 mixed 之一。")
        )
        try:
            raw = call_llm(system, question).lower()
            if "mixed" in raw:
                return Intent.MIXED
            if "sql" in raw:
                return Intent.SQL
        except Exception:
            pass
    return Intent.RAG


def _parse_subtasks_json(text: str) -> list[dict[str, str]]:
    """从 LLM 输出解析子任务 JSON"""
    match = re.search(r"\[[\s\S]*\]", text)
    if not match:
        return []
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def decompose_question(question: str, intent: Intent) -> list[SubTask]:
    """拆分为子任务；MIXED 时用 LLM 分解，否则单任务"""
    if intent == Intent.RAG:
        return [
            SubTask(task_id="rag_1", task_type=TaskType.RAG, query=question, source_question=question)
        ]
    if intent == Intent.SQL:
        return [
            SubTask(task_id="sql_1", task_type=TaskType.SQL, query=question, source_question=question)
        ]

    prompts = load_agentic_search_prompts()
    system = _format_prompt_template(
        prompts.get(
            "decompose_prompt",
            "将混合问题拆分为 rag 与 sql 子问题，输出 JSON 数组。",
        )
    )
    user = prompts.get("decompose_user_template", "用户问题：{question}").format(
        question=question
    )
    try:
        raw = call_llm(system, user)
        items = _parse_subtasks_json(raw)
        sub_tasks: list[SubTask] = []
        for i, item in enumerate(items, start=1):
            ttype = str(item.get("type", "")).lower()
            query = str(item.get("query", "")).strip()
            if not query:
                continue
            if ttype == "sql":
                sub_tasks.append(
                    SubTask(
                        task_id=f"sql_{i}",
                        task_type=TaskType.SQL,
                        query=query,
                        source_question=question,
                    )
                )
            elif ttype == "rag":
                sub_tasks.append(
                    SubTask(
                        task_id=f"rag_{i}",
                        task_type=TaskType.RAG,
                        query=query,
                        source_question=question,
                    )
                )
        if sub_tasks:
            return sub_tasks
    except Exception:
        pass

    # LLM 分解失败时的规则兜底
    return [
        SubTask(
            task_id="rag_1",
            task_type=TaskType.RAG,
            query=question,
            source_question=question,
        ),
        SubTask(
            task_id="sql_1",
            task_type=TaskType.SQL,
            query=question,
            source_question=question,
        ),
    ]


def _needs_bm25_boost(query: str) -> bool:
    return bool(
        SKU_CODE_RE.search(query)
        or BARCODE_RE.search(query)
        or ORDER_NO_RE.search(query)
    )


def evaluate_rag(
    results: list[Any],
    trace: Any | None,
    cfg: dict[str, Any],
) -> tuple[bool, float, int, str]:
    """评估 RAG 检索是否充分"""
    threshold = float(cfg.get("rerank_threshold", 0.35))
    direct_hits = [r for r in results if not getattr(r, "is_parent_context", False)]
    direct_count = len(direct_hits)

    top_score = 0.0
    if direct_hits:
        top_score = float(getattr(direct_hits[0], "score", 0.0) or 0.0)
    elif results:
        top_score = float(getattr(results[0], "score", 0.0) or 0.0)

    if direct_count == 0:
        return False, top_score, 0, "无直接命中切片"
    if top_score < threshold:
        return False, top_score, direct_count, f"top rerank {top_score:.3f} < {threshold}"
    return True, top_score, direct_count, ""


def rewrite_rag_query(task: SubTask, attempt: int, reason: str) -> str:
    """LLM 改写 RAG 检索 query"""
    prompts = load_agentic_search_prompts()
    system = _format_prompt_template(
        prompts.get(
            "rewrite_rag_prompt",
            "你是检索 query 改写助手，只输出改写后的一条检索问句。",
        )
    )
    user_tpl = prompts.get("rewrite_rag_user_template", "")
    user = user_tpl.format(
        query=task.query,
        attempt=attempt,
        reason=reason,
        source_question=task.source_question,
    )
    try:
        rewritten = call_llm(system, user).strip()
        if rewritten and len(rewritten) >= 4:
            return rewritten.strip('"').strip("'")
    except Exception:
        pass
    return task.query


def rewrite_sql_query(task: SubTask, attempt: int, last_output: str) -> str:
    """改写 SQL 自然语言问题"""
    prompts = load_agentic_search_prompts()
    cfg = load_config()
    tables = ", ".join(cfg.get("business_tables", []))
    system = _format_prompt_template(
        prompts.get(
            "rewrite_sql_prompt",
            "你是 SQL 问题改写助手，只输出改写后的一条自然语言查询。",
        )
    )
    user_tpl = prompts.get("rewrite_sql_user_template", "")
    user = user_tpl.format(
        query=task.query,
        attempt=attempt,
        last_output=last_output[:800],
        business_tables=tables,
        source_question=task.source_question,
    )
    try:
        rewritten = call_llm(system, user).strip()
        if rewritten and len(rewritten) >= 4:
            return rewritten.strip('"').strip("'")
    except Exception:
        pass
    if attempt >= 2 and tables:
        return f"{task.query}（涉及表：{tables}）"
    return task.query


def evaluate_sql(output: str) -> bool:
    """判断 SQL 查询是否成功且有数据"""
    if not output or not output.strip():
        return False
    lower = output.lower()
    if any(marker in output for marker in SQL_FAIL_MARKERS):
        return False
    if "select" in lower and "查询结果" in output:
        return True
    return "查询结果" in output and "无结果" not in output


def run_rag_subtask(
    task: SubTask,
    rag_qa: Any,
    cfg: dict[str, Any],
) -> SubTaskResult:
    """RAG 子任务：多轮检索 + 评估 + 改写"""
    max_attempts = int(cfg.get("max_rag_attempts", 3))
    base_top_k = int(cfg.get("top_k", 5))
    base_retrieve_k = int(cfg.get("retrieve_k", 20))
    retrieve_boost = int(cfg.get("retrieve_k_boost", 30))
    top_k_boost = int(cfg.get("top_k_boost", 8))

    result = SubTaskResult(task=task)
    query = task.query
    results: list[Any] = []
    trace: Any | None = None

    rag_qa.warmup_models(include_rerank=True)

    for attempt in range(1, max_attempts + 1):
        t0 = time.perf_counter()
        use_bm25 = _needs_bm25_boost(query) or attempt > 1
        top_k = base_top_k if attempt == 1 else top_k_boost
        retrieve_k = base_retrieve_k if attempt == 1 else retrieve_boost

        search_out = rag_qa.search(
            query,
            top_k=top_k,
            retrieve_k=retrieve_k,
            use_bm25=use_bm25,
            return_trace=True,
        )
        results, trace = search_out
        elapsed = (time.perf_counter() - t0) * 1000

        sufficient, top_score, direct_count, reason = evaluate_rag(results, trace, cfg)
        attempt_trace = RagAttemptTrace(
            attempt=attempt,
            query=query,
            top_rerank_score=top_score,
            direct_hit_count=direct_count,
            sufficient=sufficient,
            rewrite_reason=reason if not sufficient else "",
            elapsed_ms=elapsed,
        )
        result.rag_attempts.append(attempt_trace)

        if sufficient and results:
            result.rag_results = results
            result.rag_trace = trace
            result.context = rag_qa.build_context(results)
            result.citations = rag_qa.format_citations(results)
            return result

        if attempt < max_attempts:
            query = rewrite_rag_query(task, attempt, reason or "检索结果不足")
            task = SubTask(
                task_id=task.task_id,
                task_type=task.task_type,
                query=query,
                source_question=task.source_question,
            )

    if results:
        result.rag_results = results
        result.rag_trace = trace
        result.context = rag_qa.build_context(results)
        result.citations = rag_qa.format_citations(results)
    else:
        result.error = "知识库未检索到相关片段"
    return result


def run_sql_subtask(
    task: SubTask,
    sql_vanna: Any,
    vn: Any,
    cfg: dict[str, Any],
) -> SubTaskResult:
    """SQL 子任务：查询 + 失败改写重试"""
    max_attempts = int(cfg.get("max_sql_attempts", 2))
    result = SubTaskResult(task=task)
    query = task.query

    for attempt in range(1, max_attempts + 1):
        t0 = time.perf_counter()
        try:
            output = sql_vanna.query_database(vn, query)
        except Exception as exc:
            output = f"订单库查询失败: {exc}"
        elapsed = (time.perf_counter() - t0) * 1000

        success = evaluate_sql(output)
        attempt_trace = SqlAttemptTrace(
            attempt=attempt,
            query=query,
            success=success,
            rewrite_reason="" if success else "SQL 无有效结果或执行失败",
            elapsed_ms=elapsed,
        )
        result.sql_attempts.append(attempt_trace)

        if success:
            result.sql_output = output
            result.context = output
            return result

        if attempt < max_attempts:
            query = rewrite_sql_query(task, attempt, output)
            task = SubTask(
                task_id=task.task_id,
                task_type=task.task_type,
                query=query,
                source_question=task.source_question,
            )

    result.sql_output = output
    result.context = output
    result.error = "订单库查询未得到有效结果"
    return result


def _short_query(query: str, max_len: int = 60) -> str:
    q = query.strip()
    if len(q) <= max_len:
        return q
    return q[:max_len] + "..."


def merge_evidence(sub_results: list[SubTaskResult]) -> tuple[str, str]:
    """合并多子任务证据为上下文与引用"""
    context_parts: list[str] = []
    citation_parts: list[str] = []

    for sr in sub_results:
        label = "知识库" if sr.task.task_type == TaskType.RAG else "订单库"
        if sr.context:
            context_parts.append(
                f"===[{label}] 子问题: {sr.task.query}===\n{sr.context}"
            )
        if sr.citations:
            citation_parts.append(f"--- {label} ---\n{sr.citations}")
        elif sr.task.task_type == TaskType.SQL and sr.sql_output:
            citation_parts.append(f"--- {label} ---\n（见订单库查询结果）")

    context = "\n\n".join(context_parts) if context_parts else "未检索到有效证据。"
    citations = "\n".join(citation_parts) if citation_parts else ""
    return context, citations


def format_search_trace(trace: SearchTrace) -> str:
    """格式化 Search Trace 供 CLI/WebUI 展示"""
    lines = [
        "【Agentic Search 过程】",
        f"原问题: {trace.question}",
        f"意图: {trace.intent}",
        f"子任务数: {len(trace.sub_tasks)} | 总耗时: {trace.total_elapsed_ms:.0f} ms",
    ]
    if trace.notes:
        for note in trace.notes:
            lines.append(f"  备注: {note}")

    for sr in trace.sub_results:
        t = sr.task
        lines.append(f"\n--- 子任务 [{t.task_id}] {t.task_type.value}: {t.query} ---")
        if sr.task.task_type == TaskType.RAG:
            for att in sr.rag_attempts:
                status = "充分" if att.sufficient else "不足"
                lines.append(
                    f"  RAG 第{att.attempt}轮 | query: {_short_query(att.query)} "
                    f"| top_rerank={att.top_rerank_score:.3f} | 直接命中={att.direct_hit_count} "
                    f"| {status} | {att.elapsed_ms:.0f}ms"
                )
                if att.rewrite_reason and not att.sufficient:
                    lines.append(f"    原因: {att.rewrite_reason}")
        else:
            for att in sr.sql_attempts:
                status = "成功" if att.success else "失败"
                lines.append(
                    f"  SQL 第{att.attempt}轮 | query: {_short_query(att.query)} "
                    f"| {status} | {att.elapsed_ms:.0f}ms"
                )
        if sr.error:
            lines.append(f"  错误: {sr.error}")

    return "\n".join(lines)


def _execute_subtask(
    task: SubTask,
    rag_qa: Any,
    sql_vanna: Any,
    vn: Any,
    cfg: dict[str, Any],
) -> SubTaskResult:
    if task.task_type == TaskType.RAG:
        return run_rag_subtask(task, rag_qa, cfg)
    return run_sql_subtask(task, sql_vanna, vn, cfg)


def agentic_search(
    question: str,
    *,
    get_rag_qa: Callable[[], Any] | None = None,
    get_sql_vanna: Callable[[], Any] | None = None,
    get_vanna: Callable[[], Any] | None = None,
) -> tuple[str, str, SearchTrace]:
    """
    Agentic Search 总入口。

    Returns:
        (merged_context, formatted_tool_output, search_trace)
    """
    from tools import get_rag_qa_module, get_sql_vanna_module, get_vanna_instance

    t0 = time.perf_counter()
    cfg = get_agentic_search_config()
    rag_qa = (get_rag_qa or get_rag_qa_module)()
    sql_vanna = (get_sql_vanna or get_sql_vanna_module)()

    trace = SearchTrace(question=question, intent="")
    intent = classify_intent(question)
    trace.intent = intent.value
    trace.planner_calls += 1

    sub_tasks = decompose_question(question, intent)
    if intent == Intent.MIXED:
        trace.planner_calls += 1
    trace.sub_tasks = sub_tasks

    vn: Any | None = None
    needs_sql = any(t.task_type == TaskType.SQL for t in sub_tasks)
    if needs_sql:
        try:
            vn = (get_vanna or get_vanna_instance)()
        except Exception as exc:
            trace.notes.append(f"订单库未就绪: {exc}")
            sub_tasks = [t for t in sub_tasks if t.task_type != TaskType.SQL]
            trace.sub_tasks = sub_tasks

    sub_results: list[SubTaskResult] = []
    parallel = bool(cfg.get("parallel_mixed", True)) and len(sub_tasks) > 1

    if parallel and len(sub_tasks) > 1:
        with ThreadPoolExecutor(max_workers=min(len(sub_tasks), 4)) as pool:
            futures = {
                pool.submit(_execute_subtask, task, rag_qa, sql_vanna, vn, cfg): task
                for task in sub_tasks
            }
            for fut in as_completed(futures):
                sub_results.append(fut.result())
        sub_results.sort(key=lambda r: r.task.task_id)
    else:
        for task in sub_tasks:
            sub_results.append(
                _execute_subtask(task, rag_qa, sql_vanna, vn, cfg)
            )

    trace.sub_results = sub_results
    trace.total_elapsed_ms = (time.perf_counter() - t0) * 1000

    context, citations = merge_evidence(sub_results)
    trace_text = format_search_trace(trace)

    tool_output_parts = [
        trace_text,
        "",
        "===检索与查询证据===",
        context,
    ]
    if citations:
        tool_output_parts.extend(["", "===引用来源===", citations])

    tool_output = "\n".join(tool_output_parts)
    return context, tool_output, trace
