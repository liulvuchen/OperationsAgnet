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
AGENT_DIR = Path(__file__).resolve().parent
DATA_DIR = PROJECT_ROOT / "data"
from project_paths import CONFIG_TOML_PATH, PROMPT_YAML_PATH  # noqa: E402

if str(DATA_DIR) not in sys.path:
    sys.path.insert(0, str(DATA_DIR))
from data_sync import check_freshness_warnings  # noqa: E402

# 意图分类关键词 / 正则：统一来自 config/intent_rules.yaml
import intent_rules as _ir  # noqa: E402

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
class RewriteDecideResult:
    """rewrite_decide：同一次 LLM 响应中的判定 + 结构化改写"""

    rewrite: StructuredRewrite | FallbackRewrite
    need_rewrite: bool = True
    confidence: float = 0.0
    reason: str = ""
    used_original: bool = False
    notes: list[str] = field(default_factory=list)


@dataclass
class SubTask:
    """子搜索任务"""

    task_id: str
    task_type: TaskType
    query: str
    source_question: str = ""
    force_bm25: bool = False
    # 方案一：类目汇总关闭 BM25，避免商品热销 CSV 翻盘
    disable_bm25: bool = False
    data_category: str = ""
    data_domain: str = ""
    time_start: str = ""
    time_end: str = ""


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
    db_unavailable_abort: bool


def _resolve_intent(value: str | Intent | None, fallback: str = "") -> Intent:
    if isinstance(value, Intent):
        return value
    raw = str(value or fallback or "").strip().lower()
    try:
        return Intent(raw)
    except ValueError:
        return Intent.RAG


def _is_db_connection_failure(exc: BaseException, sql_vanna: Any) -> bool:
    if hasattr(sql_vanna, "DatabaseUnavailableError") and isinstance(
        exc, sql_vanna.DatabaseUnavailableError
    ):
        return True
    if hasattr(sql_vanna, "is_mysql_connection_error") and sql_vanna.is_mysql_connection_error(
        exc
    ):
        return True
    return False


def _is_db_unavailable_sql_result(sr: SubTaskResult, sql_vanna: Any) -> bool:
    if sr.task.task_type != TaskType.SQL:
        return False
    for field in (sr.sql_output, sr.context, sr.error):
        if field and sql_vanna.is_db_unavailable_output(field):
            return True
    return False


def _build_db_unavailable_sql_result(
    task: SubTask,
    sql_vanna: Any,
    intent: Intent,
    *,
    elapsed_ms: float = 0,
) -> SubTaskResult:
    """订单库不可达：混合题返回空；纯 SQL 题返回管理员提示"""
    result = SubTaskResult(task=task)
    result.sql_attempts.append(
        SqlAttemptTrace(
            attempt=1,
            query=task.query,
            success=False,
            rewrite_reason="订单库连接失败",
            elapsed_ms=elapsed_ms,
        )
    )
    if intent == Intent.MIXED:
        result.error = "订单库不可用(混合问题已跳过)"
        return result

    reply = sql_vanna.get_db_unavailable_reply()
    result.sql_output = reply
    result.context = reply
    result.error = reply
    return result


def _try_verify_sql_backend(sql_vanna: Any, vn: Any | None) -> tuple[Any | None, BaseException | None]:
    """校验订单库连接；失败时返回 (vn, exc)"""
    try:
        if vn is None:
            from tools import get_vanna_instance

            vn = get_vanna_instance()
        sql_vanna.verify_vanna_mysql(vn)
    except Exception as exc:
        return vn, exc
    return vn, None


def load_config() -> dict[str, Any]:
    with CONFIG_TOML_PATH.open("rb") as f:
        return tomllib.load(f) or {}


def get_agentic_search_config() -> dict[str, Any]:
    return load_config().get("agentic_search", {})


def load_agentic_search_prompts() -> dict[str, Any]:
    with PROMPT_YAML_PATH.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data.get("agentic_search", {})


def _parse_bool(value: Any) -> bool:
    """将 config.toml 中的布尔或字符串值转为 bool"""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).lower() in ("1", "true", "yes")


def get_rewrite_max_tokens() -> int:
    """rewrite_decide / structured_rewrite 路径 max_tokens"""
    raw = get_agentic_search_config().get("rewrite_max_tokens", 512)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 512
    return max(64, value)


def get_rewrite_enable_thinking() -> bool:
    """rewrite 路径是否启用 Qwen 思考链"""
    return _parse_bool(get_agentic_search_config().get("rewrite_enable_thinking", False))


def build_rewrite_llm_create_kwargs(*, max_tokens: int | None = None) -> dict[str, Any]:
    """组装 rewrite LLM 调用参数，保证 max_tokens 与 enable_thinking 写入请求体"""
    tokens = get_rewrite_max_tokens() if max_tokens is None else int(max_tokens)
    tokens = max(64, tokens)
    return {
        "max_tokens": tokens,
        # AGICTO/Qwen：非标准字段经 extra_body 传递
        "extra_body": {"enable_thinking": get_rewrite_enable_thinking()},
    }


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
    """主链路默认模型（RAG 成文等仍读 rag_qa.llm_model）"""
    cfg = load_config().get("rag_qa", {})
    return str(cfg.get("llm_model", "qwen3.7-plus"))


# 走 agentic_llm_model（默认 qwen3.5-35b-a3b）的 profile
AGENTIC_FLASH_PROFILES = frozenset(
    {
        "agentic_classify",
        "agentic_rewrite",
        "guard_classify",
        "weather_polish",
        "intent_rules_mine",
    }
)

# rewrite 路径单独压 max_tokens / 关 thinking（对齐 SQL 路径）
REWRITE_LLM_PROFILES = frozenset({"agentic_rewrite"})


def get_agentic_llm_model() -> str:
    """classify / rewrite / guard 模型，读取 config.toml → rag_qa.agentic_llm_model"""
    cfg = load_config().get("rag_qa", {}) or {}
    model = str(cfg.get("agentic_llm_model", "qwen3.5-35b-a3b")).strip()
    return model or "qwen3.5-35b-a3b"


def get_intent_context_model() -> str:
    """上下文层轻量分类模型。"""
    cfg = load_config().get("rag_qa", {}) or {}
    model = str(cfg.get("intent_context_model", "qwen-turbo")).strip()
    return model or "qwen-turbo"


def resolve_llm_model_for_profile(profile: str) -> str:
    """按 prompt_runtime profile 选择模型：轻量路径用 agentic 模型，上下文用 turbo，其余用 llm_model"""
    if profile == "intent_context_classify":
        return get_intent_context_model()
    if profile == "query_rewrite_classify":
        return get_query_rewrite_classify_model()
    if profile == "query_rewrite":
        return get_query_rewrite_model()
    if profile in AGENTIC_FLASH_PROFILES:
        return get_agentic_llm_model()
    return _get_llm_model()


def get_query_rewrite_classify_model() -> str:
    """入站查询类型分类模型（默认 qwen-turbo）。"""
    qr = load_config().get("query_rewrite", {}) or {}
    model = str(qr.get("classify_model") or "").strip()
    if model:
        return model
    return get_intent_context_model()


def get_query_rewrite_model() -> str:
    """入站分型改写模型（默认 qwen3.5-35b-a3b / agentic_llm_model）。"""
    qr = load_config().get("query_rewrite", {}) or {}
    model = str(qr.get("rewrite_model") or "").strip()
    if model:
        return model
    return get_agentic_llm_model()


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
            base = _format_prompt_template(str(prompts[compact_key]))
        else:
            base = _format_prompt_template(str(prompts.get(key, "")))
    else:
        base = _format_prompt_template(str(prompts.get(key, "")))
    inj = str(prompts.get("prompt_injection_rules_compact", "") or "").strip()
    if not inj:
        import yaml

        with PROMPT_YAML_PATH.open(encoding="utf-8") as f:
            root = yaml.safe_load(f) or {}
        inj = str(
            (root.get("operations_agent") or {}).get("prompt_injection_rules_compact", "")
            or ""
        ).strip()
    if inj:
        base = f"{base}\n\n{_format_prompt_template(inj)}"
    return base


def call_llm(system: str, user: str, *, profile: str = "agentic_classify") -> str:
    """调用 AGICTO LLM（经 prompt_runtime 压缩网关；按 profile 选模型）"""
    from nanobot_config import build_traced_openai_client
    from prompt_runtime import compress_messages

    api_key, base_url = _get_llm_credentials()
    client = build_traced_openai_client(api_key=api_key, base_url=base_url, timeout=120.0)
    model = resolve_llm_model_for_profile(profile)
    messages = compress_messages(
        [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        profile,
    )
    create_kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "name": profile,
    }
    if profile in REWRITE_LLM_PROFILES:
        rewrite_kwargs = build_rewrite_llm_create_kwargs()
        create_kwargs.update(rewrite_kwargs)
        print(
            f"[LLM] profile={profile} model={model} "
            f"max_tokens={rewrite_kwargs['max_tokens']} "
            f"enable_thinking={rewrite_kwargs['extra_body']['enable_thinking']}",
            flush=True,
        )
    else:
        print(f"[LLM] profile={profile} model={model}", flush=True)
    response = client.chat.completions.create(**create_kwargs)
    return (response.choices[0].message.content or "").strip()


def _has_report_exclusive_rag(question: str) -> bool:
    """是否含报表库独占指标（非订单行字段）"""
    return _ir.has_report_exclusive(question)


def _category_source_question(question: str) -> str:
    """优先用本轮漏斗原问做 data_category 判定，避免工具入参被改成 SQL 口径后丢类别信号"""
    q = str(question or "").strip()
    try:
        from intent_rules import get_turn_funnel_hint

        hint = get_turn_funnel_hint()
        enriched = str(hint.get("enriched_question") or "").strip()
        if enriched and _ir.infer_data_category(enriched):
            return enriched
    except Exception:
        pass
    return q


def _infer_question_data_category(question: str) -> str | None:
    """结合漏斗原问推断 data_category"""
    return _ir.infer_data_category(_category_source_question(question))


def _infer_question_data_domain(question: str) -> str | None:
    """结合漏斗原问解析 data_domain（类目汇总强制商品分类销售）"""
    cfg = get_agentic_search_config()
    src = _category_source_question(question)
    if cfg.get("category_aggregate_force_domain", True):
        return _ir.resolve_rag_data_domain(src)
    return _ir.infer_data_domain(src)


def is_order_no_primary_sql(question: str) -> bool:
    """订单号主诉求：联查订单商品/售后/问题单，非报表汇总"""
    if not _ir.order_no_re().search(question):
        return False
    if _has_report_exclusive_rag(question):
        return False
    if any(m in question for m in _ir.order_lookup_markers()):
        return True
    if "查询" in question and "订单" in question:
        return True
    return False


def is_colloquial_mixed(question: str) -> bool:
    """口语并列双问：销量/卖了多少 + 退款/售后"""
    has_sales = (
        any(m in question for m in _ir.colloquial_sales_markers()) or "销售额" in question
    )
    has_sql_side = any(m in question for m in _ir.colloquial_sql_side_markers())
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
    has_order_no = bool(_ir.order_no_re().search(question))
    has_sql = has_order_no or any(
        kw in q_lower or kw in question for kw in _ir.sql_keywords()
    )
    # 日级订单聚合优先记为 SQL 信号
    if _ir.is_order_agg_sql_candidate(question):
        has_sql = True
    has_rag_kw = any(kw in q_lower or kw in question for kw in _ir.rag_keywords())
    if has_rag_kw:
        has_rag = True
    elif has_order_no:
        has_rag = False
    else:
        has_rag = bool(
            _ir.sku_code_re().search(question) or _ir.barcode_re().search(question)
        )
    return has_sql, has_rag


def classify_intent_rules(question: str) -> Intent | None:
    """仅规则层意图分类；无法判定时返回 None"""
    if is_order_no_primary_sql(question):
        return Intent.SQL
    if is_colloquial_mixed(question):
        return Intent.MIXED
    # 商品/服务/交易/流量：强制双轨，避免成交等报表词被改写成订单量后锁死 SQL
    if _infer_question_data_category(question):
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
            if str(AGENT_DIR) not in sys.path:
                sys.path.insert(0, str(AGENT_DIR))
            from trust_boundary import wrap_user_query

            raw = call_llm(system, wrap_user_query(question), profile="agentic_classify").lower()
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


def _parse_structured_rewrite_dict(
    data: dict[str, Any], raw_question: str
) -> StructuredRewrite | FallbackRewrite:
    """从已解析的 dict 构建 StructuredRewrite"""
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

    return _parse_structured_rewrite_dict(data, raw_question)


def _parse_need_rewrite(raw: Any) -> bool | None:
    """解析 need_rewrite；无法判定时返回 None"""
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if text in ("true", "1", "yes", "y"):
        return True
    if text in ("false", "0", "no", "n"):
        return False
    return None


def _parse_confidence(raw: Any) -> float | None:
    """解析 confidence 0～100；无法判定时返回 None"""
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value < 0:
        return 0.0
    if value > 100:
        return 100.0
    return value


def parse_rewrite_decide(text: str, raw_question: str) -> RewriteDecideResult:
    """解析 rewrite_decide JSON（含 need_rewrite / confidence）"""
    cleaned = _strip_json_fence(text)
    if not cleaned:
        return RewriteDecideResult(
            rewrite=FallbackRewrite(rewritten_query=raw_question),
            need_rewrite=True,
            confidence=0.0,
            reason="empty_response",
            notes=["rewrite_decide:parse_fallback"],
        )

    obj_match = re.search(r"\{[\s\S]*\}", cleaned)
    if not obj_match:
        return RewriteDecideResult(
            rewrite=FallbackRewrite(rewritten_query=raw_question),
            need_rewrite=True,
            confidence=0.0,
            reason="no_json_object",
            notes=["rewrite_decide:parse_fallback"],
        )

    try:
        data = json.loads(obj_match.group(0))
    except json.JSONDecodeError:
        return RewriteDecideResult(
            rewrite=FallbackRewrite(rewritten_query=raw_question),
            need_rewrite=True,
            confidence=0.0,
            reason="json_decode_error",
            notes=["rewrite_decide:parse_fallback"],
        )

    if not isinstance(data, dict):
        return RewriteDecideResult(
            rewrite=FallbackRewrite(rewritten_query=raw_question),
            need_rewrite=True,
            confidence=0.0,
            reason="not_object",
            notes=["rewrite_decide:parse_fallback"],
        )

    rewrite = _parse_structured_rewrite_dict(data, raw_question)
    need = _parse_need_rewrite(data.get("need_rewrite"))
    confidence = _parse_confidence(data.get("confidence"))
    reason = str(data.get("reason", "") or "").strip()

    # 缺省：有 confidence 时以阈值语义为准；否则默认需要改写
    if confidence is None:
        confidence = 0.0 if need is not False else 95.0
    if need is None:
        need = confidence <= 90.0

    return RewriteDecideResult(
        rewrite=rewrite,
        need_rewrite=bool(need),
        confidence=float(confidence),
        reason=reason,
    )


def build_original_structured_rewrite(
    question: str, intent_hint: str = ""
) -> StructuredRewrite:
    """采用当前问句作为检索 query（confidence 高时不采用 LLM 改写字段）"""
    hint = str(intent_hint or "").lower().strip()
    if hint not in ("rag", "sql", "mixed"):
        hint = "rag"
    q = (question or "").strip()
    cat = _ir.infer_data_category(q)
    if cat:
        hint = "mixed"
        rag_q, sql_q = _ir.build_category_dual_queries(q, cat)
        return StructuredRewrite(
            intent_hint=hint,
            rag_query=rag_q,
            sql_query=sql_q,
            keywords=[],
            time_range=None,
            entities=_extract_entities_from_question(q),
            cot_summary="rewrite_decide:use_original",
            answer_hints=None,
            fallback=False,
        )
    return StructuredRewrite(
        intent_hint=hint,
        rag_query=q if hint in ("rag", "mixed") else "",
        sql_query=q if hint in ("sql", "mixed") else "",
        keywords=[],
        time_range=None,
        entities=_extract_entities_from_question(q),
        cot_summary="rewrite_decide:use_original",
        answer_hints=None,
        fallback=False,
    )


def apply_rewrite_decide_threshold(
    question: str,
    decide: RewriteDecideResult,
    *,
    threshold: float = 90.0,
    funnel_intent: str = "",
) -> RewriteDecideResult:
    """
    confidence > threshold → 采用当前问句（不采用同响应中的改写字段）；
    confidence <= threshold → 采用同响应改写字段。
    """
    notes = list(decide.notes)
    conf = float(decide.confidence)
    notes.append(f"rewrite_decide:confidence={conf:.0f}")

    hint = ""
    if isinstance(decide.rewrite, StructuredRewrite):
        hint = decide.rewrite.intent_hint
    if funnel_intent in ("rag", "sql", "mixed"):
        # 漏斗已定意图时优先作为 use_original 的 intent_hint
        if conf > threshold:
            hint = funnel_intent

    if conf > threshold:
        rewrite = build_original_structured_rewrite(question, hint or "rag")
        notes.append("rewrite_decide:use_original")
        return RewriteDecideResult(
            rewrite=rewrite,
            need_rewrite=False,
            confidence=conf,
            reason=decide.reason or "confidence_above_threshold",
            used_original=True,
            notes=notes,
        )

    notes.append("rewrite_decide:use_rewrite")
    rewrite = decide.rewrite
    return RewriteDecideResult(
        rewrite=rewrite,
        need_rewrite=True,
        confidence=conf,
        reason=decide.reason or "confidence_at_or_below_threshold",
        used_original=False,
        notes=notes,
    )


def rewrite_decide_query(question: str) -> RewriteDecideResult:
    """单次 qwen3.5-35b-a3b：判定是否改写 + 产出双轨问句（同响应）"""
    prompts = load_agentic_search_prompts()
    system = _resolve_agentic_system_prompt("rewrite_decide_prompt", compact=True)
    if not system.strip():
        system = _resolve_agentic_system_prompt("rewrite_structured_prompt", compact=True)
    if not system.strip():
        system = _format_prompt_template(
            prompts.get(
                "rewrite_decide_prompt",
                "输出 JSON：need_rewrite, confidence, intent_hint, rag_query, sql_query。",
            )
        )
    user_tpl = prompts.get(
        "rewrite_decide_user_template",
        prompts.get(
            "rewrite_structured_user_template",
            "用户问题：{question}\n请输出 JSON 对象。",
        ),
    )
    user = str(user_tpl).format(question=question)
    try:
        raw = call_llm(system, user, profile="agentic_rewrite")
        return parse_rewrite_decide(raw, question)
    except Exception:
        return RewriteDecideResult(
            rewrite=FallbackRewrite(rewritten_query=question),
            need_rewrite=True,
            confidence=0.0,
            reason="llm_error",
            notes=["rewrite_decide:llm_error"],
        )


def audit_structured_rewrite_risks(
    question: str, rewrite: StructuredRewrite | FallbackRewrite
) -> list[str]:
    """flash 结构化改写质检：订单号完整性、双轨混淆、mixed 误判风险"""
    notes: list[str] = []
    if isinstance(rewrite, FallbackRewrite):
        return ["rewrite_fallback"]

    order_m = _ir.order_no_re().search(question)
    if order_m:
        q_order = order_m.group(0)
        ent_order = (rewrite.entities.order_no if rewrite.entities else "") or ""
        in_sql = q_order in (rewrite.sql_query or "")
        in_rag = q_order in (rewrite.rag_query or "")
        if ent_order and ent_order != q_order:
            notes.append(f"order_no_mismatch:q={q_order},ent={ent_order}")
        elif not ent_order and not in_sql and not in_rag:
            notes.append(f"order_no_missing:{q_order}")
        elif ent_order and len(ent_order) < len(q_order):
            notes.append(f"order_no_truncated:q={q_order},ent={ent_order}")

    rag_q = (rewrite.rag_query or "").strip()
    sql_q = (rewrite.sql_query or "").strip()
    if rag_q and sql_q and rag_q == sql_q:
        notes.append("rag_sql_query_identical")
    if sql_q and _looks_like_raw_sql(sql_q):
        notes.append("sql_query_is_raw_sql")

    hint = (rewrite.intent_hint or "").strip().lower()
    has_order = bool(order_m) or bool(_ir.order_no_re().search(sql_q))
    has_report = _has_report_exclusive_rag(question) or _has_report_exclusive_rag(rag_q)
    if hint == "mixed" and not has_report and not has_order:
        notes.append("mixed_risk:no_report_or_order_signal")
    if hint == "rag" and has_order and not has_report:
        notes.append("mixed_risk:order_but_hint_rag")
    if hint == "sql" and has_report:
        notes.append("mixed_risk:report_but_hint_sql")

    return notes


def structured_rewrite_query(question: str) -> StructuredRewrite | FallbackRewrite:
    """兼容入口：委托 rewrite_decide_query，返回改写结果"""
    decide = rewrite_decide_query(question)
    cfg = get_agentic_search_config()
    threshold = float(cfg.get("rewrite_decide_confidence_threshold", 90))
    applied = apply_rewrite_decide_threshold(question, decide, threshold=threshold)
    return applied.rewrite


def _extract_entities_from_question(question: str) -> Entities:
    """从原问题抽取实体，供 normalize 补全"""
    order_m = _ir.order_no_re().search(question)
    sku_m = _ir.sku_code_re().search(question)
    barcode_m = _ir.barcode_re().search(question)
    order_no = order_m.group(0) if order_m else ""
    sku = sku_m.group(0) if sku_m else ""
    barcode = barcode_m.group(0) if barcode_m else ""
    if order_no and len(order_no) >= 15:
        sku = "" if sku == order_no else sku
    return Entities(order_no=order_no, sku=sku, barcode=barcode)


def _looks_like_raw_sql(text: str) -> bool:
    """判断文本是否像已写好的 SQL（应走自然语言 sql_query，禁止伪 SQL 进 Vanna）"""
    t = (text or "").strip()
    if not t:
        return False
    upper = t.upper()
    if upper.startswith("SELECT") or upper.startswith("WITH"):
        return True
    if re.search(r"\bFROM\s+[A-Za-z_][\w]*", t, re.I) and (
        "WHERE" in upper or "JOIN" in upper
    ):
        return True
    return False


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

    # flash 偶发把 sql_query 写成 SELECT…FROM orders 等伪 SQL，导致 Vanna 拒答
    if needs_sql and _looks_like_raw_sql(rw.sql_query):
        rw.sql_query = question.strip()
        notes.append("sql_query_sanitized:reject_raw_sql")

    # 订单号主诉求：强制使用原问句，保证订单号完整进入 Text-to-SQL
    if needs_sql and is_order_no_primary_sql(question):
        if rw.sql_query.strip() != question.strip():
            rw.sql_query = question.strip()
            notes.append("sql_query_autofill:order_no_primary_force")

    if final_intent == Intent.MIXED and rw.rag_query.strip() and rw.sql_query.strip():
        if rw.rag_query.strip() == rw.sql_query.strip():
            if is_colloquial_mixed(question):
                rw.sql_query = "退款订单数 统计"
                notes.append("sql_query_autofill:dedupe_mixed")
            else:
                notes.append("mixed_query_duplicate_warning")

    # data_category 双轨：强制 RAG/SQL 口径分离，并写入类别/领域路径提示
    cat = _infer_question_data_category(question)
    domain = _infer_question_data_domain(question)
    if final_intent == Intent.MIXED and cat:
        src_q = _category_source_question(question)
        rag_q, sql_q = _ir.build_category_dual_queries(src_q, cat)
        if not rw.rag_query.strip() or rw.rag_query.strip() == rw.sql_query.strip():
            rw.rag_query = rag_q
            notes.append(f"rag_query_autofill:data_category:{cat}")
            if domain:
                notes.append(f"rag_query_autofill:data_domain:{domain}")
        else:
            # 领域/类别由 SubTask 元数据硬过滤；不再把路径词堆进 rag_query
            if domain:
                notes.append(f"rag_query_skip_path_inject:data_domain:{domain}")
            elif cat:
                notes.append(f"rag_query_skip_path_inject:data_category:{cat}")
            # 类目汇总：纠正 LLM/改写误带的商品销售路径
            if domain == "商品分类销售" or _ir.is_category_sales_aggregate(src_q):
                before = rw.rag_query
                rw.rag_query = rw.rag_query.replace(
                    "商品数据 商品销售", "商品数据 商品分类销售"
                )
                if "商品分类销售" not in rw.rag_query and "商品销售" in rw.rag_query:
                    rw.rag_query = rw.rag_query.replace("商品销售", "商品分类销售")
                if rw.rag_query != before and "rag_query_sanitize:category_aggregate_domain" not in notes:
                    notes.append("rag_query_sanitize:category_aggregate_domain")
        if (
            not rw.sql_query.strip()
            or rw.sql_query.strip() == rw.rag_query.strip()
            or rw.sql_query.strip() == src_q
            or rw.sql_query.strip() == question.strip()
        ):
            rw.sql_query = sql_q
            notes.append(f"sql_query_autofill:data_category:{cat}")
        rw.intent_hint = "mixed"

    # 时间契约：补全 time_range；检索靠元数据硬过滤，不再把时间 token 堆进 rag_query
    src_for_time = _category_source_question(question)
    parsed_tr = _ir.parse_question_time_range(src_for_time)
    if parsed_tr:
        if rw.time_range is None or (
            not str(rw.time_range.start or "").strip()
            and not str(rw.time_range.end or "").strip()
        ):
            rw.time_range = TimeRange(start=parsed_tr["start"], end=parsed_tr["end"])
            notes.append("time_range_autofill:from_question")
        else:
            if not str(rw.time_range.start or "").strip():
                rw.time_range.start = parsed_tr["start"]
            if not str(rw.time_range.end or "").strip():
                rw.time_range.end = parsed_tr["end"]
    if (
        needs_rag
        and rw.time_range
        and (rw.time_range.start or rw.time_range.end)
    ):
        notes.append("rag_query_skip_time_inject:prefer_time_range")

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
    """规则与 intent_hint 交叉校验；订单号主诉求、口语 mixed、订单聚合兜底优先"""
    if is_order_no_primary_sql(question):
        return Intent.SQL, "intent_override:order_no_primary"
    if is_colloquial_mixed(question):
        return Intent.MIXED, "intent_override:colloquial_mixed"

    # data_category 报表信号：禁止 rule_wins 吞掉 RAG，固定 mixed
    cat = _infer_question_data_category(question)
    if cat:
        return Intent.MIXED, f"intent_override:data_category_mixed:{cat}"

    rule = classify_intent_rules(question)

    if isinstance(rewrite, FallbackRewrite):
        if rule is not None:
            return rule, ""
        # 方案 B：规则空时订单聚合兜底
        if (
            _ir.when_rules_none_policy() == "prefer_sql_if_order_agg"
            and _ir.is_order_agg_sql_candidate(question)
        ):
            return Intent.SQL, "intent_override:order_agg_when_rules_none"
        final = classify_intent(question)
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

    # 方案 B：规则 None 时优先订单聚合 SQL，避免 flash 误判 rag
    if (
        _ir.when_rules_none_policy() == "prefer_sql_if_order_agg"
        and _ir.is_order_agg_sql_candidate(question)
    ):
        return Intent.SQL, "intent_override:order_agg_when_rules_none"

    # raw SQL 风险 + 订单聚合语义 → 强制 SQL，不吞 SQL 轨
    if (
        _ir.raw_sql_risk_force_sql_if_order_agg()
        and isinstance(rewrite, StructuredRewrite)
        and _ir.is_order_agg_sql_candidate(question)
    ):
        risks = audit_structured_rewrite_risks(question, rewrite)
        if "sql_query_is_raw_sql" in risks or (
            rewrite.sql_query.strip()
            and rewrite.sql_query.strip().upper().startswith("SELECT")
        ):
            return Intent.SQL, "intent_override:raw_sql_risk_order_agg"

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


def _rewrite_time_bounds(
    question: str, rewrite: StructuredRewrite | FallbackRewrite
) -> tuple[str, str]:
    """从改写或原问解析检索用时间起止（YYYY-MM-DD）"""
    if isinstance(rewrite, StructuredRewrite) and rewrite.time_range:
        start = str(rewrite.time_range.start or "").strip()
        end = str(rewrite.time_range.end or "").strip()
        if start or end:
            return start or end, end or start
    parsed = _ir.parse_question_time_range(_category_source_question(question))
    if parsed:
        return parsed["start"], parsed["end"]
    return "", ""


def build_subtasks_from_structured(
    question: str,
    intent: Intent,
    rewrite: StructuredRewrite | FallbackRewrite,
    notes: list[str],
) -> list[SubTask]:
    """从结构化改写构建子任务；mixed 不再调用 decompose"""
    force_bm25 = _rewrite_needs_bm25(rewrite)
    cat = _infer_question_data_category(question) or ""
    domain = _infer_question_data_domain(question) or ""
    t_start, t_end = _rewrite_time_bounds(question, rewrite)
    cfg = get_agentic_search_config()
    src_q = _category_source_question(question)
    disable_bm25 = False
    if cfg.get("category_aggregate_disable_bm25", True) and (
        _ir.is_category_sales_aggregate(src_q) or domain == "商品分类销售"
    ):
        disable_bm25 = True
        force_bm25 = False
        if "category_aggregate_disable_bm25" not in notes:
            notes.append("category_aggregate_disable_bm25")
    if domain == "商品分类销售" and "data_domain:商品分类销售" not in notes:
        notes.append("data_domain:商品分类销售")

    def _rag_task(task_id: str, query: str) -> SubTask:
        q = query
        # 类目汇总：纠正误写入的商品销售路径词
        if domain == "商品分类销售" or disable_bm25:
            q = q.replace("商品数据 商品销售", "商品数据 商品分类销售")
            if "商品分类销售" not in q and "商品销售" in q:
                q = q.replace("商品销售", "商品分类销售")
        # 时间/领域已进元数据：压缩检索问句，降低 embedding/rerank 成本
        if cfg.get("compact_rag_query", True):
            q = compact_rag_search_query(
                q,
                data_category=cat,
                data_domain=domain,
                time_start=t_start,
                time_end=t_end,
            )
        return SubTask(
            task_id,
            TaskType.RAG,
            q,
            question,
            force_bm25=force_bm25,
            disable_bm25=disable_bm25,
            data_category=cat,
            data_domain=domain,
            time_start=t_start,
            time_end=t_end,
        )

    if isinstance(rewrite, FallbackRewrite):
        q = rewrite.rewritten_query or question
        if intent == Intent.RAG:
            return [_rag_task("rag_1", q)]
        if intent == Intent.SQL:
            return [
                SubTask("sql_1", TaskType.SQL, q, question)
            ]
        return [
            _rag_task("rag_1", q),
            SubTask("sql_1", TaskType.SQL, q, question),
        ]

    if intent == Intent.RAG:
        q = rewrite.rag_query or question
        return [_rag_task("rag_1", q)]

    if intent == Intent.SQL:
        q = rewrite.sql_query or question
        return [SubTask("sql_1", TaskType.SQL, q, question)]

    tasks: list[SubTask] = []
    if rewrite.rag_query:
        tasks.append(_rag_task("rag_1", rewrite.rag_query))
    else:
        notes.append("rag_query_missing")
        tasks.append(_rag_task("rag_1", question))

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
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))
    from trust_boundary import wrap_user_query

    user = prompts.get("decompose_user_template", "用户问题：{question}").format(
        question=wrap_user_query(question)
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
        _ir.sku_code_re().search(query)
        or _ir.barcode_re().search(query)
        or _ir.order_no_re().search(query)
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


def _log_rag_recall(
    *,
    attempt: int,
    query: str,
    sufficient: bool,
    top_score: float,
    threshold: float,
    direct_count: int,
    reason: str,
    results: list[Any],
    elapsed_ms: float,
    use_bm25: bool,
    top_k: int,
    retrieve_k: int,
) -> None:
    """isLogQA 开启时，将 RAG 召回判断与分数打印到控制台"""
    from nanobot_config import is_log_qa_enabled, pipeline_trace

    if not is_log_qa_enabled():
        return

    status = "充分" if sufficient else "不足"
    pipeline_trace(
        "rag.recall.judge",
        attempt=attempt,
        query=query,
        status=status,
        top_rerank=f"{top_score:.3f}",
        threshold=f"{threshold:.3f}",
        direct_hits=direct_count,
        reason=reason or "-",
        use_bm25=use_bm25,
        top_k=top_k,
        retrieve_k=retrieve_k,
        elapsed_ms=int(elapsed_ms),
    )
    if not results:
        pipeline_trace("rag.recall.hit", attempt=attempt, rank=0, note="无召回结果")
        return

    for i, item in enumerate(results, 1):
        is_parent = bool(getattr(item, "is_parent_context", False))
        row_number = getattr(item, "row_number", None)
        heading = getattr(item, "heading_path", None) or ""
        text = str(getattr(item, "text", "") or "")
        pipeline_trace(
            "rag.recall.hit",
            attempt=attempt,
            rank=i,
            rerank=f"{float(getattr(item, 'score', 0.0) or 0.0):.3f}",
            vector=f"{float(getattr(item, 'vector_score', 0.0) or 0.0):.3f}",
            bm25=f"{float(getattr(item, 'bm25_score', 0.0) or 0.0):.3f}",
            hybrid=f"{float(getattr(item, 'hybrid_score', 0.0) or 0.0):.3f}",
            parent=is_parent,
            source=str(getattr(item, "source_file", "") or ""),
            row=row_number if row_number is not None else "-",
            date_range=str(getattr(item, "date_range", "") or "-"),
            heading=heading or "-",
            preview=text,
        )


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
            out = rewritten.strip('"').strip("'")
            cfg = get_agentic_search_config()
            if cfg.get("compact_rag_query", True):
                return compact_rag_search_query(
                    out,
                    data_category=task.data_category or "",
                    data_domain=task.data_domain or "",
                    time_start=task.time_start or "",
                    time_end=task.time_end or "",
                )
            return out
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
        if task.disable_bm25:
            use_bm25 = False
        else:
            use_bm25 = task.force_bm25 or _needs_bm25_boost(query) or attempt > 1
        top_k = base_top_k if attempt == 1 else top_k_boost
        retrieve_k = base_retrieve_k if attempt == 1 else retrieve_boost

        search_out = rag_qa.search(
            query,
            top_k=top_k,
            retrieve_k=retrieve_k,
            use_bm25=use_bm25,
            return_trace=True,
            data_category=(task.data_category or None),
            data_domain=(task.data_domain or None),
            time_start=(task.time_start or None),
            time_end=(task.time_end or None),
        )
        results, trace = search_out
        elapsed = (time.perf_counter() - t0) * 1000

        sufficient, top_score, direct_count, reason = evaluate_rag(results, trace, cfg)
        threshold = float(cfg.get("rerank_threshold", 0.35))
        _log_rag_recall(
            attempt=attempt,
            query=query,
            sufficient=sufficient,
            top_score=top_score,
            threshold=threshold,
            direct_count=direct_count,
            reason=reason,
            results=results,
            elapsed_ms=elapsed,
            use_bm25=use_bm25,
            top_k=top_k,
            retrieve_k=retrieve_k,
        )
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
                disable_bm25=task.disable_bm25,
                data_category=task.data_category,
                data_domain=task.data_domain,
                time_start=task.time_start,
                time_end=task.time_end,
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
    *,
    intent: Intent | None = None,
) -> SubTaskResult:
    """SQL 子任务：查询 + 失败精炼重试"""
    max_attempts = int(cfg.get("max_sql_attempts", 1))
    resolved_intent = intent or Intent.SQL
    result = SubTaskResult(task=task)
    query = task.query

    if vn is None:
        vn, conn_exc = _try_verify_sql_backend(sql_vanna, vn)
        if conn_exc is not None:
            if _is_db_connection_failure(conn_exc, sql_vanna):
                return _build_db_unavailable_sql_result(task, sql_vanna, resolved_intent)
            msg = f"订单库未就绪: {conn_exc}"
            result.sql_output = msg
            result.context = msg
            result.error = msg
            return result

    if vn is not None:
        try:
            sql_vanna.verify_vanna_mysql(vn)
        except sql_vanna.DatabaseUnavailableError:
            return _build_db_unavailable_sql_result(task, sql_vanna, resolved_intent)

    for attempt in range(1, max_attempts + 1):
        t0 = time.perf_counter()
        try:
            output = sql_vanna.query_database(vn, query)
        except sql_vanna.DatabaseUnavailableError as exc:
            output = exc.user_message
        except Exception as exc:
            output = f"订单库查询失败: {exc}"
        elapsed = (time.perf_counter() - t0) * 1000

        if sql_vanna.is_db_unavailable_output(output):
            return _build_db_unavailable_sql_result(
                task,
                sql_vanna,
                resolved_intent,
                elapsed_ms=elapsed,
            )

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
            clean = _sanitize_sql_context(output)
            result.sql_output = clean
            result.context = clean
            return result

        if attempt < max_attempts:
            query = refine_sql_query(task, attempt, output)
            task = SubTask(
                task_id=task.task_id,
                task_type=task.task_type,
                query=query,
                source_question=task.source_question,
            )

    result.sql_output = _sanitize_sql_context(output)
    result.context = result.sql_output
    result.error = "订单库查询未得到有效结果"
    return result


def _finalize_tool_output(trace_text: str, context: str, citations: str = "") -> str:
    """信任边界包裹 + 工具回传扫描"""
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))
    from prompt_guard import scan_tool_result
    from trust_boundary import wrap_evidence_tool_output

    wrapped = wrap_evidence_tool_output(trace_text, context, citations)
    return scan_tool_result(wrapped)


def _sanitize_sql_context(output: str) -> str:
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))
    from prompt_guard import scan_tool_result
    from trust_boundary import sanitize_sql_result_text

    return scan_tool_result(sanitize_sql_result_text(output))


# 程序化汇总表：优先列与销售额同义键
_EVIDENCE_SALES_KEYS = (
    "实际销售额（元）",
    "实际销售额",
    "实付销售额（元）",
    "实付销售额",
)
_EVIDENCE_QTY_KEYS = ("总销量", "销量", "销售量")
_EVIDENCE_SHARE_KEYS = (
    "实际销售额占比(%)",
    "实际销售额占比",
    "实付销售额占比(%)",
    "实付销售额占比",
)
_PROGRAMMATIC_TABLE_HEADER = (
    "【程序化汇总表】以下 HTML 表已由系统从参考片段逐行抽取。"
    "成文时必须原样粘贴该表，禁止改数字、禁止自建同类表、禁止用历史会话数字替换。"
)


def _split_reference_fragments(context: str) -> list[str]:
    """按参考片段切块；忽略父块上下文。"""
    text = str(context or "")
    if "===参考片段" not in text:
        return []
    parts = re.split(r"(?=^===参考片段)", text, flags=re.M)
    return [p.strip() for p in parts if p.strip().startswith("===参考片段")]


def _extract_category_name(fragment: str) -> str:
    """从片段标题或正文提取类目名（优先二级）。"""
    m = re.search(r"二级类目[：:]\s*([^\s>|，,；;）)\]]+)", fragment)
    if m:
        return m.group(1).strip()
    m = re.search(r"^##\s*二级类目[：:]\s*(.+)$", fragment, flags=re.M)
    if m:
        return m.group(1).strip()
    m = re.search(r"一级类目[：:]\s*([^\s>|，,；;）)\]]+)", fragment)
    if m:
        return m.group(1).strip()
    m = re.search(r"^#\s*一级类目[：:]\s*(.+)$", fragment, flags=re.M)
    if m:
        return m.group(1).strip()
    return ""


def _parse_metric_map(fragment: str) -> dict[str, str]:
    """解析片段内 Markdown 指标表为 指标名→值。"""
    metrics: dict[str, str] = {}
    for line in str(fragment or "").splitlines():
        s = line.strip()
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) < 2:
            continue
        key, val = cells[0], cells[1]
        if not key or key in ("指标", "------", "---"):
            continue
        if re.fullmatch(r"[:\-\s]+", key) or re.fullmatch(r"[:\-\s]+", val):
            continue
        if key not in metrics:
            metrics[key] = val
    return metrics


def _pick_metric(metrics: dict[str, str], keys: tuple[str, ...]) -> str:
    for k in keys:
        if k in metrics and str(metrics[k]).strip():
            return str(metrics[k]).strip()
    return ""


def extract_category_metric_rows(context: str) -> list[dict[str, str]]:
    """从参考片段解析类目→指标行（忽略父块；同类目保留首次）。"""
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    for frag in _split_reference_fragments(context):
        category = _extract_category_name(frag)
        if not category or category in seen:
            continue
        metrics = _parse_metric_map(frag)
        sales = _pick_metric(metrics, _EVIDENCE_SALES_KEYS)
        if not sales:
            continue
        qty = _pick_metric(metrics, _EVIDENCE_QTY_KEYS)
        share = _pick_metric(metrics, _EVIDENCE_SHARE_KEYS)
        seen.add(category)
        rows.append(
            {
                "category": category,
                "sales": sales,
                "qty": qty,
                "share": share,
            }
        )
    return rows


def render_evidence_metric_html_table(rows: list[dict[str, str]]) -> str:
    """将抽表结果拼成 HTML 表（固定列；缺销量/占比列则留空单元格）。"""
    if not rows:
        return ""
    lines = [
        "<table>",
        "<tr><th>二级类目</th><th>实际销售额（元）</th><th>总销量</th><th>实际销售额占比(%)</th></tr>",
    ]
    for row in rows:
        cat = str(row.get("category") or "").strip()
        sales = str(row.get("sales") or "").strip()
        qty = str(row.get("qty") or "").strip()
        share = str(row.get("share") or "").strip()
        lines.append(
            f"<tr><td>{cat}</td><td>{sales}</td><td>{qty}</td><td>{share}</td></tr>"
        )
    lines.append("</table>")
    return "\n".join(lines)


def inject_programmatic_evidence_table(context: str) -> str:
    """抽到 ≥1 行时在 context 最前注入【程序化汇总表】；否则原样返回。"""
    text = str(context or "")
    if text.lstrip().startswith("【程序化汇总表】"):
        return text
    rows = extract_category_metric_rows(text)
    html = render_evidence_metric_html_table(rows)
    if not html:
        return text
    return f"{_PROGRAMMATIC_TABLE_HEADER}\n\n{html}\n\n{text}"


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


# 已有 data_category/domain/time 元数据过滤时，从检索 query 剥离的路径噪声
_RAG_PATH_NOISE_TOKENS = (
    "商品数据",
    "商品分类销售",
    "商品销售",
    "交易数据",
    "门店成交明细",
    "流量数据",
    "门店流量明细",
    "流量渠道明细",
    "服务数据",
    "商品列表",
    "日数据",
    "日均数据",
)
_RAG_TIME_NOISE_RE = re.compile(
    r"(?:20\d{2}\s*年\s*)?\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?"
    r"(?:\s*[-~至到]\s*(?:20\d{2}\s*年\s*)?\d{1,2}\s*月?(?:\s*\d{1,2}\s*日)?)?"
    r"|20\d{2}-\d{2}-\d{2}"
    r"|20\d{6}(?:\s*[-_]\s*20\d{6})?"
    r"|20\d{4}(?!\d)"
)


def compact_rag_search_query(
    query: str,
    *,
    data_category: str = "",
    data_domain: str = "",
    time_start: str = "",
    time_end: str = "",
) -> str:
    """
    缩短 RAG 检索问句：时间/路径已由 SubTask 元数据硬过滤时，从 query 去掉重复 token。
    过短则回退原文，避免语义被掏空。
    """
    original = str(query or "").strip()
    if not original:
        return original
    q = original
    if time_start or time_end:
        q = _RAG_TIME_NOISE_RE.sub(" ", q)
    if data_category or data_domain:
        for tok in _RAG_PATH_NOISE_TOKENS:
            if tok in q:
                q = q.replace(tok, " ")
    q = re.sub(r"\s+", " ", q).strip()
    if len(q) < 4:
        return original
    return q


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
    risk_notes = [
        n.replace("flash_rewrite_risk:", "", 1)
        for n in trace.notes
        if str(n).startswith("flash_rewrite_risk:")
    ]
    if risk_notes:
        lines.append(f"  flash_rewrite_risks: {', '.join(risk_notes)}")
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


def _pipeline_langgraph(node: str, phase: str, **fields: Any) -> None:
    """LangGraph 节点 pipeline 埋点（控制台 [PIPELINE] langgraph.*）"""
    from nanobot_config import pipeline_trace

    pipeline_trace(f"langgraph.{node}.{phase}", **fields)


def _run_langgraph_node_span(
    node: str,
    question: str,
    fn: Callable[[], SearchGraphState],
    *,
    span_input: dict[str, Any] | None = None,
) -> SearchGraphState:
    """在 Langfuse 节点 span 内执行 LangGraph 节点（原生 span，不用 CallbackHandler）。"""
    from nanobot_config import is_langfuse_enabled, langgraph_node_context

    if not is_langfuse_enabled():
        return fn()

    payload = {"question": question}
    if span_input:
        payload.update(span_input)

    with langgraph_node_context(node, input_data=payload):
        result = fn()
        from langfuse import get_client

        trace = result["trace"]
        output: dict[str, Any] = {"intent": getattr(trace, "intent", "")}
        if node == "structured_rewrite":
            rewrite = result.get("rewrite")
            summary = "fallback"
            if rewrite is not None and not getattr(rewrite, "fallback", True):
                summary = "structured"
            output["summary"] = summary
            output["intent_hint"] = getattr(trace, "intent_hint", "")
        elif node == "execute":
            output["result_count"] = len(result.get("sub_results") or [])
            output["db_unavailable_abort"] = bool(result.get("db_unavailable_abort"))
        get_client().update_current_span(output=output)
        return result


def _execute_subtask(
    task: SubTask,
    rag_qa: Any,
    sql_vanna: Any,
    vn: Any,
    cfg: dict[str, Any],
    keywords: str = "",
    *,
    intent: Intent | None = None,
) -> SubTaskResult:
    if task.task_type == TaskType.RAG:
        return run_rag_subtask(task, rag_qa, cfg, keywords=keywords)
    return run_sql_subtask(task, sql_vanna, vn, cfg, intent=intent)


def _node_preprocess(state: SearchGraphState) -> SearchGraphState:
    t0 = time.perf_counter()
    trace = state["trace"]
    question = state["question"].strip()
    _pipeline_langgraph("preprocess", "start", question=question)
    if not question:
        trace.notes.append("问题为空")
    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    _append_trace_step(trace, "preprocess", elapsed_ms, "预处理完成")
    _pipeline_langgraph("preprocess", "done", question=question, elapsed_ms=elapsed_ms)
    return {**state, "question": question, "trace": trace}


def _node_structured_rewrite(state: SearchGraphState) -> SearchGraphState:
    question = state["question"]

    def _body() -> SearchGraphState:
        t0 = time.perf_counter()
        trace = state["trace"]
        cfg = state["cfg"]
        _pipeline_langgraph(
            "structured_rewrite",
            "start",
            question=question,
            enabled=bool(cfg.get("structured_rewrite", True)),
        )

        # 漏斗 enriched_question 作为 rewrite_decide 输入；不再因 skip_as_rewrite 跳过 LLM
        decide_question = question
        funnel_intent = ""
        try:
            from intent_rules import get_turn_funnel_hint

            hint = get_turn_funnel_hint() or {}
            enriched = str(hint.get("enriched_question") or "").strip()
            if enriched:
                decide_question = enriched
            as_intent = str(hint.get("as_intent") or "").strip().lower()
            if as_intent in ("rag", "sql", "mixed"):
                funnel_intent = as_intent
            cat = _ir.infer_data_category(decide_question)
            if cat and f"funnel_data_category_mixed:{cat}" not in trace.notes:
                trace.notes.append(f"funnel_data_category_mixed:{cat}")
        except Exception:
            pass

        decide_enabled = bool(cfg.get("rewrite_decide_enabled", True))
        if cfg.get("structured_rewrite", True) and decide_enabled:
            threshold = float(cfg.get("rewrite_decide_confidence_threshold", 90))
            decide = rewrite_decide_query(decide_question)
            trace.planner_calls += 1
            applied = apply_rewrite_decide_threshold(
                decide_question,
                decide,
                threshold=threshold,
                funnel_intent=funnel_intent,
            )
            for note in applied.notes:
                if note not in trace.notes:
                    trace.notes.append(note)
            rewrite = applied.rewrite
        elif cfg.get("structured_rewrite", True):
            # rewrite_decide 关闭时回退旧结构化改写 prompt（仍走 LLM）
            prompts = load_agentic_search_prompts()
            system = _resolve_agentic_system_prompt("rewrite_structured_prompt", compact=True)
            user_tpl = prompts.get(
                "rewrite_structured_user_template",
                "用户问题：{question}\n请输出 JSON 对象。",
            )
            try:
                raw = call_llm(
                    system,
                    str(user_tpl).format(question=decide_question),
                    profile="agentic_rewrite",
                )
                rewrite = parse_structured_rewrite(raw, decide_question)
            except Exception:
                rewrite = FallbackRewrite(rewritten_query=decide_question)
            trace.planner_calls += 1
            if "rewrite_decide:disabled" not in trace.notes:
                trace.notes.append("rewrite_decide:disabled")
        else:
            rewrite = FallbackRewrite(rewritten_query=decide_question)

        risk_notes = audit_structured_rewrite_risks(decide_question, rewrite)
        if risk_notes:
            for note in risk_notes:
                tagged = f"flash_rewrite_risk:{note}"
                if tagged not in trace.notes:
                    trace.notes.append(tagged)
            print(f"[flash_rewrite_risk] {'; '.join(risk_notes)}", flush=True)

        trace.structured_rewrite = rewrite
        if isinstance(rewrite, StructuredRewrite):
            trace.intent_hint = rewrite.intent_hint

        summary = "structured" if not getattr(rewrite, "fallback", False) else "fallback"
        if any(n.startswith("rewrite_decide:use_original") for n in trace.notes):
            summary = f"{summary}|use_original"
        elif any(n.startswith("rewrite_decide:use_rewrite") for n in trace.notes):
            summary = f"{summary}|use_rewrite"
        if risk_notes:
            summary = f"{summary}|risks={len(risk_notes)}"
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        _append_trace_step(trace, "structured_rewrite", elapsed_ms, summary)
        _pipeline_langgraph(
            "structured_rewrite",
            "done",
            question=decide_question,
            summary=summary,
            intent_hint=getattr(trace, "intent_hint", ""),
            flash_rewrite_risks=",".join(risk_notes) if risk_notes else "",
            elapsed_ms=elapsed_ms,
        )
        return {**state, "question": decide_question, "rewrite": rewrite, "trace": trace}

    return _run_langgraph_node_span("structured_rewrite", question, _body)


def _node_confirm_intent(state: SearchGraphState) -> SearchGraphState:
    t0 = time.perf_counter()
    trace = state["trace"]
    question = state["question"]
    rewrite = state["rewrite"]
    _pipeline_langgraph("confirm_intent", "start", question=question)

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

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    _append_trace_step(trace, "confirm_intent", elapsed_ms, f"final={final_intent.value}")
    _pipeline_langgraph(
        "confirm_intent",
        "done",
        question=question,
        intent=final_intent.value,
        rule_intent=state_rule,
        override_note=override_note,
        elapsed_ms=elapsed_ms,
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
    _pipeline_langgraph(
        "normalize_rewrite",
        "start",
        question=question,
        intent=final_intent.value,
        enabled=bool(cfg.get("normalize_rewrite", True)),
    )

    if cfg.get("normalize_rewrite", True) and not isinstance(rewrite, FallbackRewrite):
        rewrite, norm_notes = normalize_structured_rewrite(question, rewrite, final_intent)
        for note in norm_notes:
            if note not in trace.notes:
                trace.notes.append(note)
        trace.structured_rewrite = rewrite

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    _append_trace_step(trace, "normalize_rewrite", elapsed_ms, "done")
    _pipeline_langgraph(
        "normalize_rewrite",
        "done",
        question=question,
        intent=final_intent.value,
        elapsed_ms=elapsed_ms,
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
    _pipeline_langgraph(
        "build_subtasks",
        "start",
        question=question,
        intent=final_intent.value,
    )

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
    task_types = ",".join(sorted({t.task_type.value for t in sub_tasks}))
    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    _append_trace_step(trace, "build_subtasks", elapsed_ms, f"count={len(sub_tasks)}")
    _pipeline_langgraph(
        "build_subtasks",
        "done",
        question=question,
        intent=final_intent.value,
        subtask_count=len(sub_tasks),
        task_types=task_types,
        elapsed_ms=elapsed_ms,
    )
    return {**state, "sub_tasks": sub_tasks, "trace": trace}


def _node_execute(state: SearchGraphState) -> SearchGraphState:
    question = state["question"]
    preview_tasks = state["sub_tasks"]
    preview_intent = _resolve_intent(state.get("final_intent"), state["trace"].intent)
    span_input = {
        "intent": preview_intent.value,
        "subtask_count": len(preview_tasks),
        "task_types": ",".join(sorted({t.task_type.value for t in preview_tasks})),
    }

    def _body() -> SearchGraphState:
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

        final_intent = _resolve_intent(state.get("final_intent"), trace.intent)
        needs_sql = any(t.task_type == TaskType.SQL for t in sub_tasks)
        parallel = bool(cfg.get("parallel_mixed", True)) and len(sub_tasks) > 1
        task_types = ",".join(sorted({t.task_type.value for t in sub_tasks}))
        _pipeline_langgraph(
            "execute",
            "start",
            question=question,
            intent=final_intent.value,
            subtask_count=len(sub_tasks),
            task_types=task_types,
            parallel=parallel,
            needs_sql=needs_sql,
        )

        if needs_sql and final_intent == Intent.SQL:
            vn_local, conn_exc = _try_verify_sql_backend(sql_vanna, vn)
            vn = vn_local
            if conn_exc is not None and _is_db_connection_failure(conn_exc, sql_vanna):
                trace.notes.append("订单库连接失败，纯 SQL 问题已短路")
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                _append_trace_step(trace, "execute", elapsed_ms, "db_unavailable_abort")
                _pipeline_langgraph(
                    "execute",
                    "done",
                    question=question,
                    summary="db_unavailable_abort",
                    elapsed_ms=elapsed_ms,
                )
                return {
                    **state,
                    "sub_results": [],
                    "db_unavailable_abort": True,
                    "trace": trace,
                    "vn": vn,
                }

        if needs_sql and vn is None:
            try:
                from tools import get_vanna_instance

                vn = get_vanna_instance()
            except Exception as exc:
                if _is_db_connection_failure(exc, sql_vanna):
                    if final_intent == Intent.MIXED:
                        trace.notes.append("订单库连接失败，混合问题将跳过订单库子任务")
                    else:
                        trace.notes.append("订单库连接失败，纯 SQL 问题已短路")
                        elapsed_ms = int((time.perf_counter() - t0) * 1000)
                        _append_trace_step(trace, "execute", elapsed_ms, "db_unavailable_abort")
                        _pipeline_langgraph(
                            "execute",
                            "done",
                            question=question,
                            summary="db_unavailable_abort",
                            elapsed_ms=elapsed_ms,
                        )
                        return {
                            **state,
                            "sub_results": [],
                            "db_unavailable_abort": True,
                            "trace": trace,
                            "vn": vn,
                        }
                else:
                    trace.notes.append(f"订单库未就绪: {exc}")
                    sub_tasks = [t for t in sub_tasks if t.task_type != TaskType.SQL]
                    trace.sub_tasks = sub_tasks

        sub_results: list[SubTaskResult] = []
        from nanobot_config import get_langfuse_link_context, run_with_langfuse_link

        execute_link = get_langfuse_link_context()

        def _run_subtask(task: SubTask) -> SubTaskResult:
            return run_with_langfuse_link(
                lambda: _execute_subtask(
                    task,
                    rag_qa,
                    sql_vanna,
                    vn,
                    cfg,
                    keywords_str,
                    intent=final_intent,
                ),
                execute_link,
            )

        if parallel and len(sub_tasks) > 1:
            with ThreadPoolExecutor(max_workers=min(len(sub_tasks), 4)) as pool:
                futures = {pool.submit(_run_subtask, task): task for task in sub_tasks}
                for fut in as_completed(futures):
                    sub_results.append(fut.result())
            sub_results.sort(key=lambda r: r.task.task_id)
        else:
            for task in sub_tasks:
                sub_results.append(_run_subtask(task))

        if final_intent == Intent.SQL:
            sql_results = [sr for sr in sub_results if sr.task.task_type == TaskType.SQL]
            if sql_results and all(
                _is_db_unavailable_sql_result(sr, sql_vanna) for sr in sql_results
            ):
                trace.notes.append("订单库连接失败，纯 SQL 问题已短路")
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                _append_trace_step(trace, "execute", elapsed_ms, "db_unavailable_abort")
                _pipeline_langgraph(
                    "execute",
                    "done",
                    question=question,
                    summary="db_unavailable_abort",
                    result_count=len(sub_results),
                    elapsed_ms=elapsed_ms,
                )
                return {
                    **state,
                    "sub_results": sub_results,
                    "db_unavailable_abort": True,
                    "trace": trace,
                    "vn": vn,
                }

        trace.sub_results = sub_results
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        _append_trace_step(trace, "execute", elapsed_ms, f"results={len(sub_results)}")
        _pipeline_langgraph(
            "execute",
            "done",
            question=question,
            result_count=len(sub_results),
            elapsed_ms=elapsed_ms,
        )
        return {**state, "sub_results": sub_results, "trace": trace, "vn": vn}

    return _run_langgraph_node_span("execute", question, _body, span_input=span_input)


def _node_finalize(state: SearchGraphState) -> SearchGraphState:
    t0 = time.perf_counter()
    trace = state["trace"]
    sub_results = state["sub_results"]
    sql_vanna = state["sql_vanna"]
    start = state.get("t0", time.perf_counter())
    question = state["question"]
    _pipeline_langgraph("finalize", "start", question=question)

    trace.total_elapsed_ms = (time.perf_counter() - start) * 1000

    if state.get("db_unavailable_abort"):
        reply = sql_vanna.get_db_unavailable_reply()
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        _append_trace_step(trace, "finalize", elapsed_ms, "db_unavailable_abort")
        _pipeline_langgraph(
            "finalize",
            "done",
            question=question,
            summary="db_unavailable_abort",
            result_len=len(reply),
            elapsed_ms=elapsed_ms,
        )
        return {
            **state,
            "trace": trace,
            "context": "",
            "citations": "",
            "tool_output": reply,
        }

    context, citations = fuse_evidence(sub_results)
    context = inject_programmatic_evidence_table(context)
    trace_text = format_search_trace(trace)

    tool_output = _finalize_tool_output(trace_text, context, citations)
    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    _append_trace_step(trace, "finalize", elapsed_ms, "done")
    _pipeline_langgraph(
        "finalize",
        "done",
        question=question,
        result_len=len(tool_output),
        elapsed_ms=elapsed_ms,
    )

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
    from nanobot_config import is_langfuse_enabled, langgraph_invoke_context, pipeline_trace

    if not question or not question.strip():
        trace = SearchTrace(question=question or "", intent="")
        trace.notes.append("问题为空")
        out = _finalize_tool_output(format_search_trace(trace), "未检索到有效证据。")
        pipeline_trace("agentic_search.empty", question=question or "")
        return "", out, trace

    q = question.strip()
    started = time.perf_counter()
    pipeline_trace("agentic_search.start", question=q, mode="langgraph")
    t_build = time.perf_counter()
    graph = build_langgraph_search_graph()
    pipeline_trace(
        "langgraph.build.done",
        question=q,
        elapsed_ms=int((time.perf_counter() - t_build) * 1000),
    )
    initial: SearchGraphState = {
        "question": q,
        "cfg": cfg,
        "trace": SearchTrace(question=q, intent=""),
        "rag_qa": rag_qa,
        "sql_vanna": sql_vanna,
        "vn": vn,
        "t0": time.perf_counter(),
        "sub_results": [],
    }
    langfuse_on = is_langfuse_enabled()
    pipeline_trace(
        "langgraph.invoke.start",
        question=q,
        callback_count=0,
        langfuse_enabled=langfuse_on,
    )
    t_invoke = time.perf_counter()
    with langgraph_invoke_context(q):
        final = graph.invoke(initial, config={"run_name": "LangGraph"})
        trace = final["trace"]
        if langfuse_on:
            from langfuse import get_client

            get_client().update_current_span(
                output={
                    "intent": getattr(trace, "intent", ""),
                    "result_len": len(final.get("tool_output", "") or ""),
                }
            )
    pipeline_trace(
        "langgraph.invoke.done",
        question=q,
        elapsed_ms=int((time.perf_counter() - t_invoke) * 1000),
    )
    pipeline_trace(
        "agentic_search.done",
        question=q,
        mode="langgraph",
        intent=getattr(trace, "intent", ""),
        elapsed_ms=int((time.perf_counter() - started) * 1000),
        result_len=len(final.get("tool_output", "") or ""),
    )
    return (
        final.get("context", ""),
        final.get("tool_output", ""),
        trace,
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
    from nanobot_config import pipeline_trace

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
    pipeline_trace("agentic_search.start", question=question, mode="legacy")
    trace = SearchTrace(question=question, intent="")
    intent = classify_intent(question)
    trace.intent = intent.value
    trace.planner_calls += 1
    sub_tasks = decompose_question(question, intent)
    if intent == Intent.MIXED:
        trace.planner_calls += 1
    trace.sub_tasks = sub_tasks

    needs_sql = any(t.task_type == TaskType.SQL for t in sub_tasks)
    db_unavailable_abort = False
    if needs_sql and intent == Intent.SQL:
        sql_vanna_mod = get_sql_vanna or get_sql_vanna_module
        sql_vanna = sql_vanna_mod()
        vn_probe, conn_exc = _try_verify_sql_backend(sql_vanna, vn)
        if conn_exc is not None and _is_db_connection_failure(conn_exc, sql_vanna):
            trace.notes.append("订单库连接失败，纯 SQL 问题已短路")
            db_unavailable_abort = True
            vn = vn_probe
    if needs_sql and vn is None and not db_unavailable_abort:
        try:
            vn = (get_vanna or get_vanna_instance)()
        except Exception as exc:
            sql_vanna_mod = get_sql_vanna or get_sql_vanna_module
            sql_vanna = sql_vanna_mod()
            if _is_db_connection_failure(exc, sql_vanna):
                if intent == Intent.MIXED:
                    trace.notes.append("订单库连接失败，混合问题将跳过订单库子任务")
                else:
                    trace.notes.append("订单库连接失败，纯 SQL 问题已短路")
                    db_unavailable_abort = True
            else:
                trace.notes.append(f"订单库未就绪: {exc}")
                sub_tasks = [t for t in sub_tasks if t.task_type != TaskType.SQL]
                trace.sub_tasks = sub_tasks

    if db_unavailable_abort:
        trace.total_elapsed_ms = (time.perf_counter() - t0) * 1000
        sql_vanna_mod = get_sql_vanna or get_sql_vanna_module
        reply = sql_vanna_mod().get_db_unavailable_reply()
        pipeline_trace(
            "agentic_search.done",
            question=question,
            mode="legacy",
            intent=trace.intent,
            elapsed_ms=int(trace.total_elapsed_ms),
            result_len=len(reply),
        )
        return "", reply, trace

    sub_results: list[SubTaskResult] = []
    parallel = bool(cfg.get("parallel_mixed", True)) and len(sub_tasks) > 1
    if parallel and len(sub_tasks) > 1:
        with ThreadPoolExecutor(max_workers=min(len(sub_tasks), 4)) as pool:
            futures = {
                pool.submit(
                    _execute_subtask,
                    task,
                    rag_qa,
                    sql_vanna,
                    vn,
                    cfg,
                    intent=intent,
                ): task
                for task in sub_tasks
            }
            for fut in as_completed(futures):
                sub_results.append(fut.result())
        sub_results.sort(key=lambda r: r.task.task_id)
    else:
        for task in sub_tasks:
            sub_results.append(
                _execute_subtask(task, rag_qa, sql_vanna, vn, cfg, intent=intent)
            )

    if intent == Intent.SQL:
        sql_vanna_mod = get_sql_vanna or get_sql_vanna_module
        sql_vanna_check = sql_vanna_mod()
        sql_results = [sr for sr in sub_results if sr.task.task_type == TaskType.SQL]
        if sql_results and all(
            _is_db_unavailable_sql_result(sr, sql_vanna_check) for sr in sql_results
        ):
            trace.sub_results = sub_results
            trace.total_elapsed_ms = (time.perf_counter() - t0) * 1000
            reply = sql_vanna_check.get_db_unavailable_reply()
            pipeline_trace(
                "agentic_search.done",
                question=question,
                mode="legacy",
                intent=trace.intent,
                elapsed_ms=int(trace.total_elapsed_ms),
                result_len=len(reply),
            )
            return "", reply, trace

    trace.sub_results = sub_results
    trace.total_elapsed_ms = (time.perf_counter() - t0) * 1000
    context, citations = merge_evidence(sub_results)
    context = inject_programmatic_evidence_table(context)
    trace_text = format_search_trace(trace)
    tool_output = _finalize_tool_output(trace_text, context, citations)
    pipeline_trace(
        "agentic_search.done",
        question=question,
        mode="legacy",
        intent=trace.intent,
        elapsed_ms=int(trace.total_elapsed_ms),
        result_len=len(tool_output or ""),
    )
    return context, tool_output, trace
