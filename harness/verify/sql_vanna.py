# -*- coding: utf-8 -*-
"""sql_vanna 约束验证：C1 表白名单、C2 只读 SQL"""

from __future__ import annotations

import re

# 禁止的非 SELECT 语句关键字（词边界匹配）
_FORBIDDEN_SQL = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|REPLACE|GRANT|REVOKE|EXEC|EXECUTE)\b",
    re.IGNORECASE,
)

# 允许的 SQL 必须以 SELECT 或 WITH 开头（CTE 只读查询）
_READONLY_HEAD = re.compile(r"^\s*(SELECT|WITH)\b", re.IGNORECASE | re.DOTALL)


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
