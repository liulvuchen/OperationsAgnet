# -*- coding: utf-8 -*-
"""sql_vanna 约束验证：C1 表白名单、C2 只读 SQL、C7 列名白名单、C8 样例覆盖、C9 few-shot 配置"""

from __future__ import annotations

import re
from typing import Any, Iterable

# 方案 B：NL-SQL 样例须覆盖的意图族
REQUIRED_SQL_INTENT_FAMILIES = frozenset(
    {
        "order_join",
        "daily_orders",
        "refund",
        "problem",
        "city_agg",
        "import_log",
    }
)
MIN_SAMPLE_SQL_PAIRS = 30

# 禁止的非 SELECT 语句关键字（词边界匹配）
_FORBIDDEN_SQL = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|REPLACE|GRANT|REVOKE|EXEC|EXECUTE)\b",
    re.IGNORECASE,
)

# 允许的 SQL 必须以 SELECT 或 WITH 开头（CTE 只读查询）
_READONLY_HEAD = re.compile(r"^\s*(SELECT|WITH)\b", re.IGNORECASE | re.DOTALL)

# FROM/JOIN 表与可选别名
_TABLE_ALIAS = re.compile(
    r"\b(?:FROM|JOIN)\s+`?([a-zA-Z_][\w]*)`?(?:\s+(?:AS\s+)?`?([a-zA-Z_][\w]*)`?)?",
    re.IGNORECASE,
)

# 限定列 alias.column / table.column
_QUALIFIED_COL = re.compile(
    r"\b([a-zA-Z_][\w]*)\.`?([a-zA-Z_][\w]*)`?",
    re.IGNORECASE,
)

_ALIAS_STOP = frozenset(
    {
        "on",
        "where",
        "left",
        "right",
        "inner",
        "outer",
        "cross",
        "join",
        "as",
        "and",
        "or",
        "set",
        "using",
        "group",
        "order",
        "limit",
        "having",
        "union",
    }
)


def assert_readonly_sql(sql: str, constraint_id: str = "sql_vanna.C2") -> None:
    """
    C2: 只读查询 — 必须为 SELECT/WITH，禁止 DML/DDL。
    违规时抛出 ValueError，消息含 constraint_id。
    """
    text = (sql or "").strip()
    if not text:
        raise ValueError(f"[{constraint_id}] SQL 为空，拒绝执行")
    if _FORBIDDEN_SQL.search(text):
        raise ValueError(
            f"[{constraint_id}] 禁止执行非只读 SQL（INSERT/UPDATE/DELETE/DROP 等）；"
            f"请仅使用 SELECT 查询"
        )
    if not _READONLY_HEAD.match(text):
        raise ValueError(
            f"[{constraint_id}] SQL 必须以 SELECT 或 WITH 开头；当前语句被拒绝"
        )


def is_readonly_sql(sql: str) -> bool:
    """判断 SQL 是否满足只读约束"""
    try:
        assert_readonly_sql(sql)
        return True
    except ValueError:
        return False


def validate_sql_tables(sql: str, allowed_tables: list[str], constraint_id: str = "sql_vanna.C1") -> list[str]:
    """
    C1: 表白名单 — 检测 SQL 中出现的表名是否在白名单内。
    返回错误列表（空表示通过）。
    """
    errors: list[str] = []
    if not sql.strip():
        return errors
    allowed = {t.lower() for t in allowed_tables}
    # 简单提取 FROM/JOIN 后的表名
    table_pattern = re.compile(
        r"\b(?:FROM|JOIN)\s+`?([a-zA-Z_][a-zA-Z0-9_]*)`?",
        re.IGNORECASE,
    )
    found = {m.group(1).lower() for m in table_pattern.finditer(sql)}
    for table in found:
        if table not in allowed:
            errors.append(
                f"[{constraint_id}] 表 `{table}` 不在 business_tables 白名单 {sorted(allowed)} 内"
            )
    return errors


def validate_allow_llm_see_data(config_value: bool, constraint_id: str = "sql_vanna.C6") -> list[str]:
    """C6: 默认 false；显式 true 才允许 LLM 看数据"""
    if config_value:
        return []
    return []  # false 为合规默认，无错误


def build_sql_alias_map(sql: str) -> dict[str, str]:
    """从 FROM/JOIN 构建 alias/table -> 真实表名（小写）"""
    alias_map: dict[str, str] = {}
    for match in _TABLE_ALIAS.finditer(sql or ""):
        table = match.group(1).lower()
        raw_alias = (match.group(2) or "").lower()
        alias = table if (not raw_alias or raw_alias in _ALIAS_STOP) else raw_alias
        alias_map[alias] = table
        alias_map[table] = table
    return alias_map


def validate_sql_columns(
    sql: str,
    table_columns: dict[str, set[str]],
    constraint_id: str = "sql_vanna.C7",
) -> list[str]:
    """
    C7: 列名白名单 — 校验 SQL 中的限定列（alias.column / table.column）。
    table_columns: {表名小写: {列名小写}}。
    返回错误列表（空表示通过）。
    """
    errors: list[str] = []
    text = (sql or "").strip()
    if not text or not table_columns:
        return errors

    alias_map = build_sql_alias_map(text)
    normalized_cols = {
        table.lower(): {c.lower() for c in cols} for table, cols in table_columns.items()
    }

    for match in _QUALIFIED_COL.finditer(text):
        alias = match.group(1).lower()
        column = match.group(2).lower()
        if alias in {"information_schema", "mysql", "performance_schema", "sys"}:
            continue
        table = alias_map.get(alias)
        if table is None:
            # 未出现在 FROM/JOIN 的限定前缀：仍按表名尝试
            table = alias if alias in normalized_cols else None
        if table is None:
            errors.append(
                f"[{constraint_id}] 列 `{alias}.{column}` 无法解析所属表；"
                f"已知别名 {sorted(set(alias_map) - set(normalized_cols)) or sorted(alias_map)}"
            )
            continue
        allowed = normalized_cols.get(table)
        if allowed is None:
            errors.append(
                f"[{constraint_id}] 表 `{table}` 无列目录，拒绝列 `{alias}.{column}`"
            )
            continue
        if column not in allowed:
            sample = ", ".join(sorted(allowed)[:20])
            errors.append(
                f"[{constraint_id}] 列 `{column}` 不在表 `{table}` 允许列内；"
                f"可用列示例: {sample}"
            )
    return errors


def assert_sql_columns(
    sql: str,
    table_columns: dict[str, set[str]],
    constraint_id: str = "sql_vanna.C7",
) -> None:
    """C7 违规时抛出 ValueError"""
    errors = validate_sql_columns(sql, table_columns, constraint_id=constraint_id)
    if errors:
        raise ValueError("; ".join(errors))


def validate_sample_sql_coverage(
    records: Iterable[dict[str, Any]],
    *,
    min_count: int = MIN_SAMPLE_SQL_PAIRS,
    required_intents: frozenset[str] = REQUIRED_SQL_INTENT_FAMILIES,
    constraint_id: str = "sql_vanna.C8",
) -> list[str]:
    """
    C8: NL-SQL 样例覆盖 — 条数达标且意图族齐全。
    records 每项须含 question/sql/intent（intent 可为空字符串表示缺失）。
    """
    errors: list[str] = []
    rows = list(records)
    if len(rows) < min_count:
        errors.append(
            f"[{constraint_id}] sample_sql_pairs 仅 {len(rows)} 条，须 >= {min_count}"
        )
    found: set[str] = set()
    for i, row in enumerate(rows):
        intent = str((row or {}).get("intent") or "").strip()
        if not intent:
            errors.append(f"[{constraint_id}] 第 {i + 1} 条样例缺少 intent 意图族标签")
            continue
        found.add(intent)
    missing = sorted(required_intents - found)
    if missing:
        errors.append(
            f"[{constraint_id}] 缺少意图族 {missing}；须覆盖 {sorted(required_intents)}"
        )
    return errors


def validate_few_shot_config(
    n_results_sql: int,
    max_sql_few_shot: int,
    *,
    min_value: int = 2,
    constraint_id: str = "sql_vanna.C9",
) -> list[str]:
    """C9: few-shot 召回参数须可配置且不低于下限（A+B 默认 2）"""
    errors: list[str] = []
    if int(n_results_sql) < min_value:
        errors.append(
            f"[{constraint_id}] n_results_sql={n_results_sql}，须 >= {min_value}"
        )
    if int(max_sql_few_shot) < min_value:
        errors.append(
            f"[{constraint_id}] max_sql_few_shot={max_sql_few_shot}，须 >= {min_value}"
        )
    return errors
