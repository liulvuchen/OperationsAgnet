# -*- coding: utf-8 -*-
"""读取并清洗美团订单商品数据 CSV 文件"""

from pathlib import Path

import pandas as pd

from read_common import (
    KEEP_SAME_COLUMNS,
    clean_string_columns,
    format_date_from_datetime,
    get_columns_to_drop,
    has_tab_characters,
    has_unformatted_date_columns,
    has_whitespace_issues,
    run_csv_batch,
)

CSV_DIR = Path(__file__).resolve().parent.parent / "美团" / "订单数据" / "商品数据"

DATE_COLUMN = "日期"
ORDER_TIME_COLUMN = "下单时间"


def clean_order_product_data(df: pd.DataFrame) -> tuple[pd.DataFrame, list[str], list[str]]:
    """清洗订单商品数据：去空白、日期格式化、删除全相同列"""
    df = clean_string_columns(df.copy())

    if ORDER_TIME_COLUMN in df.columns and DATE_COLUMN in df.columns:
        df[DATE_COLUMN] = df[ORDER_TIME_COLUMN].apply(format_date_from_datetime)

    _, same_columns = get_columns_to_drop(
        df,
        keep_same_columns=KEEP_SAME_COLUMNS,
        check_empty=False,
    )
    df = df.drop(columns=same_columns)
    return df, [], same_columns


def needs_save(
    df_before: pd.DataFrame,
    source_encoding: str,
    empty_columns: list[str],
    same_columns: list[str],
) -> bool:
    if source_encoding != "utf-8" or same_columns:
        return True
    if has_tab_characters(df_before) or has_whitespace_issues(df_before):
        return True
    return has_unformatted_date_columns(
        df_before,
        [DATE_COLUMN],
        format_date_from_datetime,
    )


def main() -> None:
    run_csv_batch(CSV_DIR, clean_order_product_data, needs_save)


if __name__ == "__main__":
    main()
