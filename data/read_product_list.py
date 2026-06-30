# -*- coding: utf-8 -*-
"""读取并清洗美团商品列表 Excel 文件"""

from pathlib import Path

import pandas as pd

from read_common import configure_pandas_display, get_columns_to_drop

EXCEL_PATH = Path(__file__).resolve().parent.parent / "美团" / "商品列表.xlsx"


def detect_data_start_index(df: pd.DataFrame) -> int:
    """自动识别数据起始行：第2行为字段说明时返回1，否则从第1行数据开始返回0"""
    first_value = df.iloc[0]["sku_id"]
    if pd.isna(first_value):
        return 0
    text = str(first_value).strip()
    if text.isdigit():
        return 0
    return 1


def clean_product_list() -> pd.DataFrame:
    """清洗商品列表：删无用列、删第2行说明（若存在）、覆盖写回原文件"""
    df = pd.read_excel(EXCEL_PATH)
    rows_before = len(df)
    cols_before = len(df.columns)
    data_start_index = detect_data_start_index(df)
    scan_df = df.iloc[data_start_index:]

    empty_columns, same_columns = get_columns_to_drop(df, scan_df=scan_df)
    drop_columns = empty_columns + same_columns
    df = df.drop(columns=drop_columns)
    if data_start_index > 0:
        df = df.iloc[data_start_index:].reset_index(drop=True)

    df.to_excel(EXCEL_PATH, index=False)

    rows_after = len(df)
    cols_after = len(df.columns)

    print(f"文件路径: {EXCEL_PATH}")
    print(f"数据扫描起始行: Excel 第 {data_start_index + 2} 行")
    print(f"\n清洗前: {rows_before} 行, {cols_before} 列")
    print(f"删除列数: {len(drop_columns)}")
    print(f"  全空列 ({len(empty_columns)}): {empty_columns}")
    print(f"  全相同列 ({len(same_columns)}): {same_columns}")
    print(f"\n清洗后: {rows_after} 行, {cols_after} 列")
    print(f"保留列: {list(df.columns)}")

    return df


def main() -> None:
    configure_pandas_display()

    df = clean_product_list()
    print("\n清洗后前 20 行数据:")
    print(df.head(20).to_string(index=False))


if __name__ == "__main__":
    main()
