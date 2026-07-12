# -*- coding: utf-8 -*-
"""Agentic Search 编排器：LangGraph + 结构化双轨改写 + RAG/SQL 双引擎"""

from __future__ import annotations

import json
import re
import sys
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Callable, TypedDict

import yaml
from langgraph.graph import END, StateGraph
from openai import OpenAI

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
CONFIG_TOML_PATH = PROJECT_ROOT / "config.toml"
PROMPT_YAML_PATH = PROJECT_ROOT / "prompt.yaml"

if str(DATA_DIR) not in sys.path:
    sys.path.insert(0, str(DATA_DIR))
from data_sync import check_freshness_warnings  # noqa: E402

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
    "销量",
    "评价",
    "报表",
    "热销",
    "财务",
    "成交",
    "渠道",
    "商品销售",
    "条码",
    "upc",
    "卖了多少",
    "汇总情况",
    "一级类目",
)
# 报表独占信号：出现这些词时，订单号问题仍可能走 RAG/mixed
REPORT_EXCLUSIVE_RAG_MARKERS = (
    "曝光",
    "流量",
    "类目汇总",
    "门店财务",
    "渠道明细",
    "门店流量",
    "财务明细",
    "评价分析",
    "热销榜",
)
# 订单库联查字段：订单号 + 这些词 → 优先 SQL
ORDER_LOOKUP_FIELD_MARKERS = (
    "查询订单号",
    "商品名称",
    "实付",
    "退款原因",
    "问题描述",
)
COLOQUIAL_SALES_MARKERS = ("卖了多少", "销量", "卖了多少钱")
COLOQUIAL_SQL_SIDE_MARKERS = ("退款", "售后", "订单数")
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
class TimeRange:
    """结构化改写中的时间范围"""

    start: str = ""
    end: str = ""


@dataclass
class Entities:
    """结构化改写中的实体"""

    order_no: str = ""
    sku: str = ""
    barcode: str = ""


@dataclass
class AnswerHints:
    """结构化改写中的回答证据提示"""

    must_have_evidence: list[str] = field(default_factory=list)
    risk_notes: list[str] = field(default_factory=list)


@dataclass
class StructuredRewrite:
    """方案二：LLM 结构化双轨改写结果"""

    intent_hint: str
    rag_query: str = ""
    sql_query: str = ""
    keywords: list[str] = field(default_factory=list)
    time_range: TimeRange | None = None
    entities: Entities | None = None
    cot_summary: str = ""
    answer_hints: AnswerHints | None = None
    partial: bool = False
    fallback: bool = False


@dataclass
class FallbackRewrite:
    """JSON 解析失败时的单行 fallback"""

    rewritten_query: str
    fallback: bool = True


@dataclass
class SubTask:
    """子搜索任务"""

    task_id: str
    task_type: TaskType
    query: str
    source_question: str = ""
    force_bm25: bool = False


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
    structured_rewrite: StructuredRewrite | FallbackRewrite | None = None
    intent_hint: str = ""
    intent_override_note: str = ""
    freshness_warnings: list[str] = field(default_factory=list)
    trace_steps: list[dict[str, Any]] = field(default_factory=list)


class SearchGraphState(TypedDict, total=False):
    """LangGraph 状态"""

    question: str
    cfg: dict[str, Any]
    trace: SearchTrace
    rewrite: StructuredRewrite | FallbackRewrite
    rule_intent: str
    final_intent: str
    sub_tasks: list[SubTask]
    sub_results: list[SubTaskResult]
    rag_qa: Any
    sql_vanna: Any
    vn: Any
    context: str
    citations: str
    tool_output: str
    t0: float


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
    return str(cfg.get("llm_model", "qwen3.7-plus"))


def _format_prompt_template(template: str) -> str:
    today = datetime.now().date()
    store = load_config().get("rag_qa", {}).get("store", {}) or {}
    result = template.replace("{current_date}", today.isoformat()).replace(
        "{current_year}", str(today.year)
    )
    store_name = str(store.get("store_name", ""))
    store_id = str(store.get("store_id", ""))
    store_city = str(store.get("store_city", ""))
    store_context = f"门店：{store_name}（店铺ID：{store_id}，城市：{store_city}）"
    return (
        result.replace("{store_name}", store_name)
        .replace("{store_id}", store_id)
        .replace("{store_city}", store_city)
        .replace("{store_context}", store_context)
    )


def _resolve_agentic_system_prompt(key: str, *, compact: bool = False) -> str:
    prompts = load_agentic_search_prompts()
    if compact:
        compact_key = f"{key}_compact"
        if prompts.get(compact_key):
            return _format_prompt_template(str(prompts[compact_key]))
    return _format_prompt_template(str(prompts.get(key, "")))


def call_llm(system: str, user: str, *, profile: str = "agentic_classify") -> str:
    """调用 AGICTO LLM（经 prompt_runtime 压缩网关）"""
    from prompt_runtime import compress_messages

    api_key, base_url = _get_llm_credentials()
    client = OpenAI(api_key=api_key, base_url=base_url, timeout=120.0)
    messages = compress_messages(
        [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        profile,
    )
    response = client.chat.completions.create(
        model=_get_llm_model(),
        messages=messages,
    )
    return (response.choices[0].message.content or "").strip()


def _has_report_exclusive_rag(question: str) -> bool:
    """是否含报表库独占指标（非订单行字段）"""
    return any(m in question for m in REPORT_EXCLUSIVE_RAG_MARKERS)


def is_order_no_primary_sql(question: str) -> bool:
    """订单号主诉求：联查订单商品/售后/问题单，非报表汇总"""
    if not ORDER_NO_RE.search(question):
        return False
    if _has_report_exclusive_rag(question):
        return False
    if any(m in question for m in ORDER_LOOKUP_FIELD_MARKERS):
        return True
    if "查询" in question and "订单" in question:
        return True
    return False


def is_colloquial_mixed(question: str) -> bool:
    """口语并列双问：销量/卖了多少 + 退款/售后"""
    has_sales = any(m in question for m in COLOQUIAL_SALES_MARKERS) or "销售额" in question
    has_sql_side = any(m in question for m in COLOQUIAL_SQL_SIDE_MARKERS)
    if has_sales and has_sql_side:
        parts = re.split(r"[，,]", question)
        if len(parts) >= 2:
            return True
        if "卖" in question and "退款" in question:
            return True
    return False


def _detect_rule_signals(question: str) -> tuple[bool, bool]:
    """检测规则层 SQL / RAG 信号"""
    q_lower = question.lower()
    has_order_no = bool(ORDER_NO_RE.search(question))
    has_sql = has_order_no or any(
        kw in q_lower or kw in question for kw in SQL_KEYWORDS
    )
    has_rag_kw = any(kw in q_lower or kw in question for kw in RAG_KEYWORDS)
    if has_rag_kw:
        has_rag = True
    elif has_order_no:
        has_rag = False
    else:
        has_rag = bool(SKU_CODE_RE.search(question) or BARCODE_RE.search(question))
    return has_sql, has_rag


def classify_intent_rules(question: str) -> Intent | None:
    """仅规则层意图分类；无法判定时返回 None"""
    if is_order_no_primary_sql(question):
        return Intent.SQL
    if is_colloquial_mixed(question):
        return Intent.MIXED

    has_sql, has_rag = _detect_rule_signals(question)
    if has_sql and has_rag:
        if is_order_no_primary_sql(question):
            return Intent.SQL
        return Intent.MIXED
    if has_sql:
        return Intent.SQL
    if has_rag:
        return Intent.RAG
    return None


def classify_intent(question: str) -> Intent:
    """规则优先的意图分类：RAG / SQL / MIXED"""
    ruled = classify_intent_rules(question)
    if ruled is not None:
        return ruled

    cfg = get_agentic_search_config()
    if cfg.get("use_llm_classify", True):
        prompts = load_agentic_search_prompts()
        system = _resolve_agentic_system_prompt("classify_prompt", compact=True)
        if not system.strip():
            system = _format_prompt_template(
                prompts.get("classify_prompt", "只回答 rag、sql 或 mixed 之一。")
            )
        try:
            raw = call_llm(system, question, profile="agentic_classify").lower()
            if "mixed" in raw:
                return Intent.MIXED
            if "sql" in raw:
                return Intent.SQL
        except Exception:
            pass
    return Intent.RAG


def _strip_json_fence(text: str) -> str:
    """剥离 markdown JSON 代码块"""
    text = text.strip()
    fence = re.match(r"^```(?:json)?\s*([\s\S]*?)```\s*$", text, re.I)
    if fence:
        return fence.group(1).strip()
    return text


def _parse_entities(raw: Any) -> Entities | None:
    if not isinstance(raw, dict):
        return None
    return Entities(
        order_no=str(raw.get("order_no", "") or "").strip(),
        sku=str(raw.get("sku", "") or "").strip(),
        barcode=str(raw.get("barcode", "") or "").strip(),
    )


def _parse_time_range(raw: Any) -> TimeRange | None:
    if not isinstance(raw, dict):
        return None
    start = str(raw.get("start", "") or "").strip()
    end = str(raw.get("end", "") or "").strip()
    if not start and not end:
        return None
    return TimeRange(start=start, end=end)


def _parse_string_list(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    return [str(item).strip() for item in raw if str(item).strip()]


def _parse_answer_hints(raw: Any) -> AnswerHints | None:
    if not isinstance(raw, dict):
        return None
    must_have = _parse_string_list(raw.get("must_have_evidence"))
    risks = _parse_string_list(raw.get("risk_notes"))
    if not must_have and not risks:
        return None
    return AnswerHints(must_have_evidence=must_have, risk_notes=risks)


def parse_structured_rewrite(text: str, raw_question: str) -> StructuredRewrite | FallbackRewrite:
    """解析 LLM 结构化改写 JSON；失败时 fallback 为单行改写"""
    cleaned = _strip_json_fence(text)
    if not cleaned:
        return FallbackRewrite(rewritten_query=raw_question)

    obj_match = re.search(r"\{[\s\S]*\}", cleaned)
    if not obj_match:
        return FallbackRewrite(rewritten_query=raw_question)

    try:
        data = json.loads(obj_match.group(0))
    except json.JSONDecodeError:
        return FallbackRewrite(rewritten_query=raw_question)

    if not isinstance(data, dict):
        return FallbackRewrite(rewritten_query=raw_question)

    intent_hint = str(data.get("intent_hint", "rag") or "rag").lower().strip()
    if intent_hint not in ("rag", "sql", "mixed"):
        intent_hint = "rag"

    rag_query = str(data.get("rag_query", "") or "").strip()
    sql_query = str(data.get("sql_query", "") or "").strip()
    keywords_raw = data.get("keywords", [])
    keywords: list[str] = []
    if isinstance(keywords_raw, list):
        keywords = [str(k).strip() for k in keywords_raw if str(k).strip()]

    partial = False
    if intent_hint in ("rag", "mixed") and not rag_query:
        partial = True
    if intent_hint in ("sql", "mixed") and not sql_query:
        partial = True

    return StructuredRewrite(
        intent_hint=intent_hint,
        rag_query=rag_query,
        sql_query=sql_query,
        keywords=keywords,
        time_range=_parse_time_range(data.get("time_range")),
        entities=_parse_entities(data.get("entities")),
        cot_summary=str(data.get("cot_summary", "") or "").strip(),
        answer_hints=_parse_answer_hints(data.get("answer_hints")),
        partial=partial,
        fallback=False,
    )


def structured_rewrite_query(question: str) -> StructuredRewrite | FallbackRewrite:
    """调用 LLM 产出结构化双轨改写"""
    prompts = load_agentic_search_prompts()
    system = _resolve_agentic_system_prompt("rewrite_structured_prompt", compact=True)
    if not system.strip():
        system = _format_prompt_template(
            prompts.get(
                "rewrite_structured_prompt",
                "输出 JSON：intent_hint, rag_query, sql_query, keywords, time_range, entities。",
            )
        )
    user_tpl = prompts.get(
        "rewrite_structured_user_template",
        "用户问题：{question}\n请输出 JSON 对象。",
    )
    user = user_tpl.format(question=question)
    try:
        raw = call_llm(system, user, profile="agentic_rewrite")
        return parse_structured_rewrite(raw, question)
    except Exception:
        return FallbackRewrite(rewritten_query=question)


def _extract_entities_from_question(question: str) -> Entities:
    """从原问题抽取实体，供 normalize 补全"""
    order_m = ORDER_NO_RE.search(question)
    sku_m = SKU_CODE_RE.search(question)
    barcode_m = BARCODE_RE.search(question)
    order_no = order_m.group(0) if order_m else ""
    sku = sku_m.group(0) if sku_m else ""
    barcode = barcode_m.group(0) if barcode_m else ""
    if order_no and len(order_no) >= 15:
        sku = "" if sku == order_no else sku
    return Entities(order_no=order_no, sku=sku, barcode=barcode)


def normalize_structured_rewrite(
    question: str,
    rewrite: StructuredRewrite | FallbackRewrite,
    final_intent: Intent,
) -> tuple[StructuredRewrite | FallbackRewrite, list[str]]:
    """
    结构化改写后处理：补全空 query 并写入可追溯 notes。
    返回 (改写结果, normalize 备注列表)。
    """
    notes: list[str] = []
    if isinstance(rewrite, FallbackRewrite):
        return rewrite, notes

    rw = StructuredRewrite(
        intent_hint=rewrite.intent_hint,
        rag_query=rewrite.rag_query,
        sql_query=rewrite.sql_query,
        keywords=list(rewrite.keywords),
        time_range=rewrite.time_range,
        entities=rewrite.entities,
        cot_summary=rewrite.cot_summary,
        answer_hints=rewrite.answer_hints,
        partial=rewrite.partial,
        fallback=False,
    )

    merged = _extract_entities_from_question(question)
    if rw.entities is None:
        rw.entities = merged
    else:
        ent = rw.entities
        if not ent.order_no and merged.order_no:
            ent.order_no = merged.order_no
            notes.append("entity_promoted_to_query:order_no")
        if not ent.sku and merged.sku:
            ent.sku = merged.sku
            notes.append("entity_promoted_to_query:sku")
        if not ent.barcode and merged.barcode:
            ent.barcode = merged.barcode

    needs_rag = final_intent in (Intent.RAG, Intent.MIXED)
    needs_sql = final_intent in (Intent.SQL, Intent.MIXED)

    if needs_rag and not rw.rag_query.strip():
        if rw.entities and rw.entities.sku:
            rw.rag_query = f"SKU {rw.entities.sku} 销量"
            notes.append("rag_query_autofill:from_entities_sku")
        elif rw.keywords:
            rw.rag_query = " ".join(rw.keywords)
            notes.append("rag_query_autofill:from_keywords")
        elif is_colloquial_mixed(question):
            parts = re.split(r"[，,]", question, maxsplit=1)
            rag_part = parts[0].strip() if parts else question
            rw.rag_query = rag_part.replace("卖了多少", "销量 销售额")
            notes.append("rag_query_autofill:from_colloquial_split")
        else:
            rw.rag_query = question.strip()
            notes.append("rag_query_autofill:from_raw_question")

    if needs_sql and not rw.sql_query.strip():
        if rw.entities and rw.entities.order_no:
            rw.sql_query = question.strip()
            notes.append("sql_query_autofill:from_order_no_context")
        elif is_colloquial_mixed(question):
            rw.sql_query = "退款订单数 统计"
            notes.append("sql_query_autofill:from_colloquial_split")
        else:
            rw.sql_query = question.strip()
            notes.append("sql_query_autofill:from_raw_question")

    if final_intent == Intent.MIXED and rw.rag_query.strip() and rw.sql_query.strip():
        if rw.rag_query.strip() == rw.sql_query.strip():
            if is_colloquial_mixed(question):
                rw.sql_query = "退款订单数 统计"
                notes.append("sql_query_autofill:dedupe_mixed")
            else:
                notes.append("mixed_query_duplicate_warning")

    rw.partial = False
    if needs_rag and not rw.rag_query.strip():
        rw.partial = True
    if needs_sql and not rw.sql_query.strip():
        rw.partial = True

    return rw, notes


def confirm_intent(
    question: str,
    rewrite: StructuredRewrite | FallbackRewrite,
) -> tuple[Intent, str]:
    """规则与 intent_hint 交叉校验；订单号主诉求、口语 mixed 优先"""
    if is_order_no_primary_sql(question):
        return Intent.SQL, "intent_override:order_no_primary"
    if is_colloquial_mixed(question):
        return Intent.MIXED, "intent_override:colloquial_mixed"

    rule = classify_intent_rules(question)

    if isinstance(rewrite, FallbackRewrite):
        final = rule or classify_intent(question)
        return final, ""

    hint_map = {
        "rag": Intent.RAG,
        "sql": Intent.SQL,
        "mixed": Intent.MIXED,
    }
    hint = hint_map.get(rewrite.intent_hint.lower(), Intent.RAG)

    if rule is not None:
        if rule != hint:
            return rule, f"intent_override: rule_wins ({rule.value} vs hint {hint.value})"
        return rule, ""

    return hint, ""


def _rewrite_needs_bm25(rewrite: StructuredRewrite | FallbackRewrite) -> bool:
    if isinstance(rewrite, FallbackRewrite):
        return _needs_bm25_boost(rewrite.rewritten_query)
    if rewrite.keywords:
        return True
    if rewrite.entities:
        ent = rewrite.entities
        if ent.order_no or ent.sku or ent.barcode:
            return True
    q = f"{rewrite.rag_query} {' '.join(rewrite.keywords)}"
    return _needs_bm25_boost(q)


def build_subtasks_from_structured(
    question: str,
    intent: Intent,
    rewrite: StructuredRewrite | FallbackRewrite,
    notes: list[str],
) -> list[SubTask]:
    """从结构化改写构建子任务；mixed 不再调用 decompose"""
    force_bm25 = _rewrite_needs_bm25(rewrite)

    if isinstance(rewrite, FallbackRewrite):
        q = rewrite.rewritten_query or question
        if intent == Intent.RAG:
            return [
                SubTask("rag_1", TaskType.RAG, q, question, force_bm25=force_bm25)
            ]
        if intent == Intent.SQL:
            return [
                SubTask("sql_1", TaskType.SQL, q, question)
            ]
        return [
            SubTask("rag_1", TaskType.RAG, q, question, force_bm25=force_bm25),
            SubTask("sql_1", TaskType.SQL, q, question),
        ]

    if intent == Intent.RAG:
        q = rewrite.rag_query or question
        return [SubTask("rag_1", TaskType.RAG, q, question, force_bm25=force_bm25)]

    if intent == Intent.SQL:
        q = rewrite.sql_query or question
        return [SubTask("sql_1", TaskType.SQL, q, question)]

    tasks: list[SubTask] = []
    if rewrite.rag_query:
        tasks.append(
            SubTask(
                "rag_1",
                TaskType.RAG,
                rewrite.rag_query,
                question,
                force_bm25=force_bm25,
            )
        )
    else:
        notes.append("rag_query_missing")
        tasks.append(
            SubTask(
                "rag_1",
                TaskType.RAG,
                question,
                question,
                force_bm25=force_bm25,
            )
        )

    if rewrite.sql_query:
        tasks.append(
            SubTask("sql_1", TaskType.SQL, rewrite.sql_query, question)
        )
    else:
        notes.append("sql_query_missing")
        tasks.append(
            SubTask("sql_1", TaskType.SQL, question, question)
        )

    return tasks


def _parse_subtasks_json(text: str) -> list[dict[str, str]]:
    """从 LLM 输出解析子任务 JSON（legacy decompose）"""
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
    """legacy：MIXED 时用 LLM 分解（structured_rewrite=false 时使用）"""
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
        raw = call_llm(system, user, profile="agentic_classify")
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


def expand_rag_query(task: SubTask, attempt: int, reason: str, keywords: str = "") -> str:
    """方案二：RAG 检索 query 扩展"""
    prompts = load_agentic_search_prompts()
    system = _format_prompt_template(
        prompts.get(
            "expand_rag_prompt",
            prompts.get(
                "rewrite_rag_prompt",
                "你是检索 query 改写助手，只输出改写后的一条检索问句。",
            ),
        )
    )
    user_tpl = prompts.get("expand_rag_user_template") or prompts.get(
        "rewrite_rag_user_template", ""
    )
    user = user_tpl.format(
        query=task.query,
        attempt=attempt,
        reason=reason,
        source_question=task.source_question,
        keywords=keywords,
    )
    try:
        rewritten = call_llm(system, user, profile="agentic_rewrite").strip()
        if rewritten and len(rewritten) >= 4:
            return rewritten.strip('"').strip("'")
    except Exception:
        pass
    return task.query


def refine_sql_query(task: SubTask, attempt: int, last_output: str) -> str:
    """方案二：SQL 自然语言问题精炼"""
    prompts = load_agentic_search_prompts()
    cfg = load_config()
    tables = ", ".join(cfg.get("business_tables", []))
    system = _format_prompt_template(
        prompts.get(
            "refine_sql_prompt",
            prompts.get(
                "rewrite_sql_prompt",
                "你是 SQL 问题改写助手，只输出改写后的一条自然语言查询。",
            ),
        )
    )
    user_tpl = prompts.get("refine_sql_user_template") or prompts.get(
        "rewrite_sql_user_template", ""
    )
    user = user_tpl.format(
        query=task.query,
        attempt=attempt,
        last_output=last_output[:800],
        business_tables=tables,
        source_question=task.source_question,
    )
    try:
        rewritten = call_llm(system, user, profile="agentic_rewrite").strip()
        if rewritten and len(rewritten) >= 4:
            return rewritten.strip('"').strip("'")
    except Exception:
        pass
    if attempt >= 2 and tables:
        return f"{task.query}（涉及表：{tables}）"
    return task.query


def rewrite_rag_query(task: SubTask, attempt: int, reason: str) -> str:
    """兼容别名：指向 expand_rag_query"""
    return expand_rag_query(task, attempt, reason)


def rewrite_sql_query(task: SubTask, attempt: int, last_output: str) -> str:
    """兼容别名：指向 refine_sql_query"""
    return refine_sql_query(task, attempt, last_output)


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
    keywords: str = "",
) -> SubTaskResult:
    """RAG 子任务：多轮检索 + 评估 + 扩展"""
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
        use_bm25 = task.force_bm25 or _needs_bm25_boost(query) or attempt > 1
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
            query = expand_rag_query(task, attempt, reason or "检索结果不足", keywords)
            task = SubTask(
                task_id=task.task_id,
                task_type=task.task_type,
                query=query,
                source_question=task.source_question,
                force_bm25=task.force_bm25,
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
    """SQL 子任务：查询 + 失败精炼重试"""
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
            query = refine_sql_query(task, attempt, output)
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


def fuse_evidence(sub_results: list[SubTaskResult]) -> tuple[str, str]:
    """方案二：按来源融合证据（与 merge_evidence 等价）"""
    return merge_evidence(sub_results)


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


def _short_query(query: str, max_len: int = 60) -> str:
    q = query.strip()
    if len(q) <= max_len:
        return q
    return q[:max_len] + "..."


def _format_structured_rewrite_block(trace: SearchTrace) -> list[str]:
    """格式化结构化改写 Trace 块"""
    lines: list[str] = []
    rw = trace.structured_rewrite
    if rw is None:
        return lines

    lines.append("结构化改写:")
    if isinstance(rw, FallbackRewrite):
        lines.append(f"  fallback: true")
        lines.append(f"  rewritten_query: {rw.rewritten_query}")
        return lines

    hint = trace.intent_hint or rw.intent_hint
    lines.append(f"  intent_hint: {hint} -> final: {trace.intent}")
    if trace.intent_override_note:
        lines.append(f"  {trace.intent_override_note}")
    lines.append(f"  rag_query: {rw.rag_query or '(空)'}")
    lines.append(f"  sql_query: {rw.sql_query or '(空)'}")
    if rw.keywords:
        lines.append(f"  keywords: {rw.keywords}")
    if rw.time_range and (rw.time_range.start or rw.time_range.end):
        tr = rw.time_range
        lines.append(f"  time_range: {tr.start or '?'} ~ {tr.end or '?'}")
    if rw.entities:
        ent = rw.entities
        parts = []
        if ent.order_no:
            parts.append(f"order_no={ent.order_no}")
        if ent.sku:
            parts.append(f"sku={ent.sku}")
        if ent.barcode:
            parts.append(f"barcode={ent.barcode}")
        if parts:
            lines.append(f"  entities: {', '.join(parts)}")
    if rw.cot_summary:
        lines.append(f"  cot_summary: {rw.cot_summary}")
    if rw.answer_hints:
        hints = rw.answer_hints
        if hints.must_have_evidence:
            lines.append(f"  must_have_evidence: {hints.must_have_evidence}")
        if hints.risk_notes:
            lines.append(f"  risk_notes: {hints.risk_notes}")
    if rw.partial:
        lines.append("  partial: true")
    return lines


def format_search_trace(trace: SearchTrace) -> str:
    """格式化 Search Trace 供 CLI/WebUI 展示"""
    lines = [
        "【Agentic Search 过程】",
        f"原问题: {trace.question}",
    ]
    struct_lines = _format_structured_rewrite_block(trace)
    if struct_lines:
        lines.extend(struct_lines)
    lines.extend([
        f"意图: {trace.intent}",
        f"子任务数: {len(trace.sub_tasks)} | 总耗时: {trace.total_elapsed_ms:.0f} ms",
    ])
    if trace.intent_override_note and not struct_lines:
        lines.append(f"  {trace.intent_override_note}")
    if trace.notes:
        for note in trace.notes:
            lines.append(f"  备注: {note}")
    if trace.freshness_warnings:
        for warn in trace.freshness_warnings:
            lines.append(f"  freshness_warning: {warn}")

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


def _append_trace_step(trace: SearchTrace, node_name: str, elapsed_ms: float, summary: str) -> None:
    trace.trace_steps.append(
        {
            "node": node_name,
            "elapsed_ms": round(elapsed_ms, 1),
            "summary": summary,
        }
    )


def _execute_subtask(
    task: SubTask,
    rag_qa: Any,
    sql_vanna: Any,
    vn: Any,
    cfg: dict[str, Any],
    keywords: str = "",
) -> SubTaskResult:
    if task.task_type == TaskType.RAG:
        return run_rag_subtask(task, rag_qa, cfg, keywords=keywords)
    return run_sql_subtask(task, sql_vanna, vn, cfg)


def _node_preprocess(state: SearchGraphState) -> SearchGraphState:
    t0 = time.perf_counter()
    trace = state["trace"]
    question = state["question"].strip()
    if not question:
        trace.notes.append("问题为空")
    _append_trace_step(trace, "preprocess", (time.perf_counter() - t0) * 1000, "预处理完成")
    return {**state, "question": question, "trace": trace}


def _node_structured_rewrite(state: SearchGraphState) -> SearchGraphState:
    t0 = time.perf_counter()
    trace = state["trace"]
    cfg = state["cfg"]
    question = state["question"]

    if cfg.get("structured_rewrite", True):
        rewrite = structured_rewrite_query(question)
        trace.planner_calls += 1
    else:
        rewrite = FallbackRewrite(rewritten_query=question)

    trace.structured_rewrite = rewrite
    if isinstance(rewrite, StructuredRewrite):
        trace.intent_hint = rewrite.intent_hint

    summary = "structured" if not getattr(rewrite, "fallback", False) else "fallback"
    _append_trace_step(
        trace,
        "structured_rewrite",
        (time.perf_counter() - t0) * 1000,
        summary,
    )
    return {**state, "rewrite": rewrite, "trace": trace}


def _node_confirm_intent(state: SearchGraphState) -> SearchGraphState:
    t0 = time.perf_counter()
    trace = state["trace"]
    question = state["question"]
    rewrite = state["rewrite"]

    rule = classify_intent_rules(question)
    final_intent, override_note = confirm_intent(question, rewrite)

    trace.intent = final_intent.value
    trace.intent_override_note = override_note
    if override_note:
        trace.notes.append(override_note)
    if rule is not None:
        state_rule = rule.value
    else:
        state_rule = ""

    _append_trace_step(
        trace,
        "confirm_intent",
        (time.perf_counter() - t0) * 1000,
        f"final={final_intent.value}",
    )
    return {
        **state,
        "rule_intent": state_rule,
        "final_intent": final_intent.value,
        "trace": trace,
    }


def _node_normalize_rewrite(state: SearchGraphState) -> SearchGraphState:
    t0 = time.perf_counter()
    trace = state["trace"]
    question = state["question"]
    rewrite = state["rewrite"]
    cfg = state["cfg"]
    final_intent = Intent(state["final_intent"])

    if cfg.get("normalize_rewrite", True) and not isinstance(rewrite, FallbackRewrite):
        rewrite, norm_notes = normalize_structured_rewrite(question, rewrite, final_intent)
        for note in norm_notes:
            if note not in trace.notes:
                trace.notes.append(note)
        trace.structured_rewrite = rewrite

    _append_trace_step(
        trace,
        "normalize_rewrite",
        (time.perf_counter() - t0) * 1000,
        "done",
    )
    return {**state, "rewrite": rewrite, "trace": trace}


def _apply_freshness_warnings(trace: SearchTrace, rewrite: StructuredRewrite | FallbackRewrite, intent: Intent) -> None:
    """mixed 场景读取 manifest，写入 freshness_warning（只读，不阻断）"""
    if intent != Intent.MIXED or not isinstance(rewrite, StructuredRewrite):
        return
    tr = rewrite.time_range
    if not tr or (not tr.start and not tr.end):
        return
    warnings = check_freshness_warnings(tr.start, tr.end)
    for w in warnings:
        if w not in trace.freshness_warnings:
            trace.freshness_warnings.append(w)
    if rewrite.answer_hints and rewrite.answer_hints.risk_notes is not None:
        for w in trace.freshness_warnings:
            if w not in rewrite.answer_hints.risk_notes:
                rewrite.answer_hints.risk_notes.append(w)


def _node_build_subtasks(state: SearchGraphState) -> SearchGraphState:
    t0 = time.perf_counter()
    trace = state["trace"]
    cfg = state["cfg"]
    question = state["question"]
    rewrite = state["rewrite"]
    final_intent = Intent(state["final_intent"])

    if cfg.get("structured_rewrite", True):
        sub_tasks = build_subtasks_from_structured(
            question, final_intent, rewrite, trace.notes
        )
    else:
        sub_tasks = decompose_question(question, final_intent)
        if final_intent == Intent.MIXED:
            trace.planner_calls += 1

    _apply_freshness_warnings(trace, rewrite, final_intent)

    trace.sub_tasks = sub_tasks
    _append_trace_step(
        trace,
        "build_subtasks",
        (time.perf_counter() - t0) * 1000,
        f"count={len(sub_tasks)}",
    )
    return {**state, "sub_tasks": sub_tasks, "trace": trace}


def _node_execute(state: SearchGraphState) -> SearchGraphState:
    t0 = time.perf_counter()
    trace = state["trace"]
    cfg = state["cfg"]
    sub_tasks = state["sub_tasks"]
    rag_qa = state["rag_qa"]
    sql_vanna = state["sql_vanna"]
    vn = state.get("vn")

    keywords_str = ""
    rewrite = state.get("rewrite")
    if isinstance(rewrite, StructuredRewrite):
        keywords_str = ", ".join(rewrite.keywords)

    needs_sql = any(t.task_type == TaskType.SQL for t in sub_tasks)
    if needs_sql and vn is None:
        try:
            from tools import get_vanna_instance

            vn = get_vanna_instance()
        except Exception as exc:
            trace.notes.append(f"订单库未就绪: {exc}")
            sub_tasks = [t for t in sub_tasks if t.task_type != TaskType.SQL]
            trace.sub_tasks = sub_tasks

    sub_results: list[SubTaskResult] = []
    parallel = bool(cfg.get("parallel_mixed", True)) and len(sub_tasks) > 1

    if parallel and len(sub_tasks) > 1:
        with ThreadPoolExecutor(max_workers=min(len(sub_tasks), 4)) as pool:
            futures = {
                pool.submit(
                    _execute_subtask, task, rag_qa, sql_vanna, vn, cfg, keywords_str
                ): task
                for task in sub_tasks
            }
            for fut in as_completed(futures):
                sub_results.append(fut.result())
        sub_results.sort(key=lambda r: r.task.task_id)
    else:
        for task in sub_tasks:
            sub_results.append(
                _execute_subtask(task, rag_qa, sql_vanna, vn, cfg, keywords_str)
            )

    trace.sub_results = sub_results
    _append_trace_step(
        trace,
        "execute",
        (time.perf_counter() - t0) * 1000,
        f"results={len(sub_results)}",
    )
    return {**state, "sub_results": sub_results, "trace": trace, "vn": vn}


def _node_finalize(state: SearchGraphState) -> SearchGraphState:
    t0 = time.perf_counter()
    trace = state["trace"]
    sub_results = state["sub_results"]
    start = state.get("t0", time.perf_counter())

    trace.total_elapsed_ms = (time.perf_counter() - start) * 1000
    context, citations = fuse_evidence(sub_results)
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
    _append_trace_step(trace, "finalize", (time.perf_counter() - t0) * 1000, "done")

    return {
        **state,
        "trace": trace,
        "context": context,
        "citations": citations,
        "tool_output": tool_output,
    }


def build_langgraph_search_graph() -> Any:
    """构建 LangGraph 检索编排图"""
    graph = StateGraph(SearchGraphState)
    graph.add_node("preprocess", _node_preprocess)
    graph.add_node("structured_rewrite", _node_structured_rewrite)
    graph.add_node("confirm_intent", _node_confirm_intent)
    graph.add_node("normalize_rewrite", _node_normalize_rewrite)
    graph.add_node("build_subtasks", _node_build_subtasks)
    graph.add_node("execute", _node_execute)
    graph.add_node("finalize", _node_finalize)

    graph.set_entry_point("preprocess")
    graph.add_edge("preprocess", "structured_rewrite")
    graph.add_edge("structured_rewrite", "confirm_intent")
    graph.add_edge("confirm_intent", "normalize_rewrite")
    graph.add_edge("normalize_rewrite", "build_subtasks")
    graph.add_edge("build_subtasks", "execute")
    graph.add_edge("execute", "finalize")
    graph.add_edge("finalize", END)
    return graph.compile()


def run_langgraph_search(
    question: str,
    *,
    rag_qa: Any,
    sql_vanna: Any,
    vn: Any | None,
    cfg: dict[str, Any],
) -> tuple[str, str, SearchTrace]:
    """LangGraph 方案二总入口"""
    if not question or not question.strip():
        trace = SearchTrace(question=question or "", intent="")
        trace.notes.append("问题为空")
        out = format_search_trace(trace) + "\n\n===检索与查询证据===\n未检索到有效证据。"
        return "", out, trace

    graph = build_langgraph_search_graph()
    initial: SearchGraphState = {
        "question": question.strip(),
        "cfg": cfg,
        "trace": SearchTrace(question=question.strip(), intent=""),
        "rag_qa": rag_qa,
        "sql_vanna": sql_vanna,
        "vn": vn,
        "t0": time.perf_counter(),
        "sub_results": [],
    }
    final = graph.invoke(initial)
    return (
        final.get("context", ""),
        final.get("tool_output", ""),
        final["trace"],
    )


def agentic_search(
    question: str,
    *,
    get_rag_qa: Callable[[], Any] | None = None,
    get_sql_vanna: Callable[[], Any] | None = None,
    get_vanna: Callable[[], Any] | None = None,
) -> tuple[str, str, SearchTrace]:
    """
    Agentic Search 总入口（方案二 LangGraph + 结构化双轨改写）。

    Returns:
        (merged_context, formatted_tool_output, search_trace)
    """
    from tools import get_rag_qa_module, get_sql_vanna_module, get_vanna_instance

    cfg = get_agentic_search_config()
    rag_qa = (get_rag_qa or get_rag_qa_module)()
    sql_vanna = (get_sql_vanna or get_sql_vanna_module)()

    vn: Any | None = None
    try:
        vn = (get_vanna or get_vanna_instance)()
    except Exception:
        vn = None

    if cfg.get("langgraph_enabled", True):
        return run_langgraph_search(
            question,
            rag_qa=rag_qa,
            sql_vanna=sql_vanna,
            vn=vn,
            cfg=cfg,
        )

    # legacy 非 LangGraph 路径（structured_rewrite=false 且 langgraph_enabled=false）
    t0 = time.perf_counter()
    trace = SearchTrace(question=question, intent="")
    intent = classify_intent(question)
    trace.intent = intent.value
    trace.planner_calls += 1
    sub_tasks = decompose_question(question, intent)
    if intent == Intent.MIXED:
        trace.planner_calls += 1
    trace.sub_tasks = sub_tasks

    needs_sql = any(t.task_type == TaskType.SQL for t in sub_tasks)
    if needs_sql and vn is None:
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
            sub_results.append(_execute_subtask(task, rag_qa, sql_vanna, vn, cfg))

    trace.sub_results = sub_results
    trace.total_elapsed_ms = (time.perf_counter() - t0) * 1000
    context, citations = merge_evidence(sub_results)
    trace_text = format_search_trace(trace)
    tool_output_parts = [trace_text, "", "===检索与查询证据===", context]
    if citations:
        tool_output_parts.extend(["", "===引用来源===", citations])
    return context, "\n".join(tool_output_parts), trace
