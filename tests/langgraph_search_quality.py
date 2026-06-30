# -*- coding: utf-8 -*-
"""Agentic Search 集成质量评估：SQS 打分与防假通过（通用规则，非 case_id 硬编码）"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class IntegrationCaseLike(Protocol):
    case_id: str
    question: str
    expected_intent: str
    rag_query_contains: list[str]
    sql_query_contains: list[str]
    require_dual_query: bool
    min_sqs: int
    forbid_pure_fallback: bool
    allow_debt: bool


RAG_AUTOFILL_PREFIX = "rag_query_autofill:"
SQL_AUTOFILL_PREFIX = "sql_query_autofill:"
WEAK_AUTOFILL_SUFFIX = "from_raw_question"


@dataclass
class QualityVerdict:
    """结构化质量评估结果"""

    sqs: int
    pure_fallback_rag: bool
    pure_fallback_sql: bool
    failures: list[str] = field(default_factory=list)
    debt_notes: list[str] = field(default_factory=list)
    passed: bool = False


def _autofill_notes(notes: list[str], prefix: str) -> list[str]:
    return [n for n in notes if n.startswith(prefix)]


def _is_weak_autofill(autofill_notes: list[str]) -> bool:
    if not autofill_notes:
        return True
    return all(n.endswith(WEAK_AUTOFILL_SUFFIX) for n in autofill_notes)


def get_structured_rewrite(trace: Any) -> Any | None:
    return trace.structured_rewrite


def get_effective_rag_query(trace: Any, TaskType: Any, StructuredRewrite: Any) -> str:
    rw = get_structured_rewrite(trace)
    if rw is not None and getattr(rw, "rag_query", ""):
        q = str(rw.rag_query).strip()
        if q:
            return q
    for sr in trace.sub_results:
        if sr.task.task_type == TaskType.RAG:
            return sr.task.query.strip()
    for st in trace.sub_tasks:
        if st.task_type == TaskType.RAG:
            return st.query.strip()
    return ""


def get_effective_sql_query(trace: Any, TaskType: Any, StructuredRewrite: Any) -> str:
    rw = get_structured_rewrite(trace)
    if rw is not None and getattr(rw, "sql_query", ""):
        q = str(rw.sql_query).strip()
        if q:
            return q
    for sr in trace.sub_results:
        if sr.task.task_type == TaskType.SQL:
            return sr.task.query.strip()
    for st in trace.sub_tasks:
        if st.task_type == TaskType.SQL:
            return st.query.strip()
    return ""


def is_pure_fallback_rag(trace: Any, raw_question: str, expected_intent: str) -> bool:
    """无有效改写、仅原问题兜底且无强 autofill"""
    if expected_intent not in ("rag", "mixed"):
        return False
    rw = get_structured_rewrite(trace)
    if rw is None or getattr(rw, "fallback", False):
        return expected_intent == "rag"
    if not hasattr(rw, "rag_query"):
        return False
    autofill = _autofill_notes(trace.notes, RAG_AUTOFILL_PREFIX)
    weak = _is_weak_autofill(autofill)
    rag_q = str(rw.rag_query).strip()
    raw = raw_question.strip()
    if weak and (not rag_q or rag_q == raw):
        return True
    return False


def is_pure_fallback_sql(trace: Any, raw_question: str, expected_intent: str) -> bool:
    if expected_intent not in ("sql", "mixed"):
        return False
    rw = get_structured_rewrite(trace)
    if rw is None or getattr(rw, "fallback", False):
        return expected_intent == "sql"
    if not hasattr(rw, "sql_query"):
        return False

    sql_q = str(rw.sql_query).strip()
    raw = raw_question.strip()
    if not sql_q:
        return True

    autofill = _autofill_notes(trace.notes, SQL_AUTOFILL_PREFIX)
    if autofill:
        if _is_weak_autofill(autofill):
            return sql_q == raw
        return False

    # 纯 SQL：LLM 直接输出 sql_query（即使与原问题相同）视为有效改写
    if expected_intent == "sql":
        return False

    return False


def _contains_all(text: str, keywords: list[str]) -> bool:
    lower = text.lower()
    return all(kw.lower() in lower for kw in keywords)


def _score_intent(trace: Any, case: IntegrationCaseLike) -> tuple[int, list[str]]:
    if trace.intent == case.expected_intent:
        return 15, []
    return 0, [f"intent 期望 {case.expected_intent} 实际 {trace.intent}"]


def _score_primary_queries(
    trace: Any, case: IntegrationCaseLike, TaskType: Any, StructuredRewrite: Any
) -> tuple[int, list[str], list[str]]:
    score = 20
    failures: list[str] = []
    debt: list[str] = []
    intent = case.expected_intent

    if intent in ("rag", "mixed"):
        rag_eff = get_effective_rag_query(trace, TaskType, StructuredRewrite)
        if not rag_eff:
            score = 0
            failures.append("RAG 有效 query 为空")
        else:
            rag_autofill = _autofill_notes(trace.notes, RAG_AUTOFILL_PREFIX)
            if _is_weak_autofill(rag_autofill) and rag_autofill:
                score = min(score, 10)
                debt.append("RAG 使用 from_raw_question 弱 autofill")

    if intent in ("sql", "mixed"):
        sql_eff = get_effective_sql_query(trace, TaskType, StructuredRewrite)
        if not sql_eff:
            score = min(score, 0)
            failures.append("SQL 有效 query 为空")
        else:
            sql_autofill = _autofill_notes(trace.notes, SQL_AUTOFILL_PREFIX)
            if _is_weak_autofill(sql_autofill) and sql_autofill and intent == "sql":
                score = min(score, 10)
                debt.append("SQL 使用 from_raw_question 弱 autofill")

    return score, failures, debt


def _score_keywords(
    trace: Any, case: IntegrationCaseLike, TaskType: Any, StructuredRewrite: Any
) -> tuple[int, list[str]]:
    score = 25
    failures: list[str] = []
    if case.rag_query_contains:
        rag_eff = get_effective_rag_query(trace, TaskType, StructuredRewrite)
        if not _contains_all(rag_eff, case.rag_query_contains):
            score = 0
            failures.append(
                f"RAG 有效 query 缺少关键词 {case.rag_query_contains}: {rag_eff!r}"
            )
    if case.sql_query_contains:
        sql_eff = get_effective_sql_query(trace, TaskType, StructuredRewrite)
        if not _contains_all(sql_eff, case.sql_query_contains):
            score = 0
            failures.append(
                f"SQL 有效 query 缺少关键词 {case.sql_query_contains}: {sql_eff!r}"
            )
    return score, failures


def _score_dual_track(trace: Any, case: IntegrationCaseLike) -> tuple[int, list[str]]:
    if not case.require_dual_query:
        return 20, []
    rw = get_structured_rewrite(trace)
    if rw is None or not hasattr(rw, "rag_query"):
        return 0, ["mixed 缺少 StructuredRewrite"]
    rag_q = str(rw.rag_query).strip()
    sql_q = str(rw.sql_query).strip()
    if not rag_q or not sql_q:
        return 0, ["mixed 双轨 query 存在空值"]
    if rag_q == sql_q:
        return 0, ["mixed rag_query 与 sql_query 相同"]
    return 20, []


def _score_autofill_trace(trace: Any) -> int:
    has_rag = bool(_autofill_notes(trace.notes, RAG_AUTOFILL_PREFIX))
    has_sql = bool(_autofill_notes(trace.notes, SQL_AUTOFILL_PREFIX))
    if has_rag or has_sql:
        return 10
    rw = get_structured_rewrite(trace)
    if rw is not None and hasattr(rw, "partial") and not rw.partial:
        return 10
    return 5


def _score_partial(trace: Any) -> tuple[int, list[str]]:
    rw = get_structured_rewrite(trace)
    if rw is not None and getattr(rw, "partial", False):
        return 0, ["structured_rewrite.partial 仍为 true"]
    return 10, []


def compute_sqs(trace: Any, case: IntegrationCaseLike, as_mod: Any) -> QualityVerdict:
    """计算 Structured Quality Score（0~100）"""
    failures: list[str] = []
    debt: list[str] = []

    s1, f1 = _score_intent(trace, case)
    failures.extend(f1)

    s2, f2, d2 = _score_primary_queries(
        trace, case, as_mod.TaskType, as_mod.StructuredRewrite
    )
    failures.extend(f2)
    debt.extend(d2)

    s3, f3 = _score_keywords(trace, case, as_mod.TaskType, as_mod.StructuredRewrite)
    failures.extend(f3)

    s4, f4 = _score_dual_track(trace, case)
    failures.extend(f4)

    s5 = _score_autofill_trace(trace)
    s6, f6 = _score_partial(trace)
    failures.extend(f6)

    sqs = s1 + s2 + s3 + s4 + s5 + s6

    pure_rag = is_pure_fallback_rag(trace, case.question, case.expected_intent)
    pure_sql = is_pure_fallback_sql(trace, case.question, case.expected_intent)

    if case.forbid_pure_fallback:
        if pure_rag:
            failures.append("PureFallback(rag)")
        if pure_sql:
            failures.append("PureFallback(sql)")

    passed = (
        sqs >= case.min_sqs
        and not failures
        and not (case.forbid_pure_fallback and (pure_rag or pure_sql))
    )
    if case.allow_debt and not passed and sqs >= case.min_sqs - 10 and not (
        pure_rag or pure_sql
    ):
        debt.append("PASS_WITH_DEBT 候选")
        passed = True

    return QualityVerdict(
        sqs=sqs,
        pure_fallback_rag=pure_rag,
        pure_fallback_sql=pure_sql,
        failures=failures,
        debt_notes=debt,
        passed=passed,
    )


def assert_integration_quality(trace: Any, case: IntegrationCaseLike, as_mod: Any) -> QualityVerdict:
    """集成测试统一质量断言"""
    verdict = compute_sqs(trace, case, as_mod)
    if not verdict.passed:
        detail = "; ".join(verdict.failures) or "SQS 未达标"
        raise AssertionError(
            f"[{case.case_id}] SQS={verdict.sqs} min={case.min_sqs} | {detail}"
        )
    return verdict


def evaluate_l3_behavior(trace: Any, case: IntegrationCaseLike, as_mod: Any) -> list[str]:
    """L3 行为层：引擎调用与基本结果（通用）"""
    issues: list[str] = []
    intent = case.expected_intent
    rag_called = any(
        sr.task.task_type == as_mod.TaskType.RAG for sr in trace.sub_results
    )
    sql_called = any(
        sr.task.task_type == as_mod.TaskType.SQL for sr in trace.sub_results
    )

    if intent == "rag" and sql_called:
        issues.append("纯 RAG 不应调用 SQL")
    if intent == "sql" and rag_called:
        issues.append("纯 SQL 不应调用 RAG")
    if intent == "mixed" and not (rag_called and sql_called):
        issues.append("mixed 应同时调用 RAG 与 SQL")

    if intent in ("rag", "mixed") and rag_called:
        rag_sr = next(
            sr for sr in trace.sub_results if sr.task.task_type == as_mod.TaskType.RAG
        )
        if not rag_sr.rag_attempts:
            issues.append("RAG 无尝试记录")

    if intent in ("sql", "mixed") and sql_called:
        sql_sr = next(
            sr for sr in trace.sub_results if sr.task.task_type == as_mod.TaskType.SQL
        )
        if not sql_sr.sql_attempts:
            issues.append("SQL 无尝试记录")

    return issues
