# -*- coding: utf-8 -*-
"""读取并清洗美团售后订单数据 CSV 文件"""

from pathlib import Path

import pandas as pd

from read_common import (
    KEEP_SAME_COLUMNS,
    clean_string_columns,
    get_columns_to_drop,
    has_tab_characters,
    run_csv_batch,
)

CSV_DIR = Path(__file__).resolve().parent.parent / "美团" / "订单数据" / "售后订单数据"


def clean_after_sales_order_data(df: pd.DataFrame) -> tuple[pd.DataFrame, list[str], list[str]]:
    """清洗售后订单数据：删除制表符、删除全相同列（店铺列保留）"""
    df = clean_string_columns(df.copy(), strip=False)
    _, same_columns = get_columns_to_drop(
        df,
        keep_same_columns=KEEP_SAME_COLUMNS,
        check_empty=False,
        strip=False,
    )
    df = df.drop(columns=same_columns)
    return df, [], same_columns


def needs_save(
    df_before: pd.DataFrame,
    source_encoding: str,
    empty_columns: list[str],
    same_columns: list[str],
) -> bool:
    return source_encoding != "utf-8" or bool(same_columns) or has_tab_characters(df_before)


def main() -> None:
    run_csv_batch(CSV_DIR, clean_after_sales_order_data, needs_save)


if __name__ == "__main__":
    main()
