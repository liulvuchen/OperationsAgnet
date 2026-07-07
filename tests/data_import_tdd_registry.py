# -*- coding: utf-8 -*-
"""数据导入 TDD 月份用例注册表；新增月份时在此登记 MonthImportBundle"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import june_data_cases as june


@dataclass(frozen=True)
class MonthImportBundle:
    """单个月份的数据导入 TDD 用例包"""

    token: str
    file_token: str
    date_range: str
    order_date_start: str
    order_date_end: str
    rag_source_patterns: list[list[str]]
    search_cases: list[dict[str, Any]]
    prior_month_tokens: list[str]
    prior_mysql_date_ranges: dict[str, tuple[str, str]]
    prior_seed_regression_case: dict[str, Any]


JUNE_BUNDLE = MonthImportBundle(
    token=june.JUNE_FILE_TOKEN,
    file_token=june.JUNE_FILE_TOKEN,
    date_range=june.JUNE_DATE_RANGE,
    order_date_start=june.JUNE_ORDER_DATE_START,
    order_date_end=june.JUNE_ORDER_DATE_END,
    rag_source_patterns=june.JUNE_RAG_SOURCE_PATTERNS,
    search_cases=june.JUNE_SEARCH_CASES,
    prior_month_tokens=june.PRIOR_MONTH_TOKENS,
    prior_mysql_date_ranges=june.PRIOR_MYSQL_DATE_RANGES,
    prior_seed_regression_case=june.APRIL_SEED_REGRESSION_CASE,
)

REGISTERED_MONTHS: list[MonthImportBundle] = [JUNE_BUNDLE]

MONTH_IDS = [m.token for m in REGISTERED_MONTHS]


def get_registered_months(filter_token: str | None = None) -> list[MonthImportBundle]:
    """按 token 过滤已登记月份；None 表示全部"""
    if filter_token is None:
        return list(REGISTERED_MONTHS)
    return [m for m in REGISTERED_MONTHS if m.token == filter_token]
