# -*- coding: utf-8 -*-
"""数据清洗脚本公共工具：编码检测、列扫描、安全保存、批量处理"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 订单类 CSV 中即使全行相同也保留的店铺列
KEEP_SAME_COLUMNS = frozenset({"店铺名称", "店铺ID", "店铺所在城市"})


def configure_pandas_display() -> None:
    """统一 pandas 控制台展示宽度"""
    pd.set_option("display.max_columns", None)
    pd.set_option("display.width", None)
    pd.set_option("display.max_colwidth", None)


def detect_source_encoding(csv_path: Path) -> str:
    """检测 CSV 文件当前编码"""
    try:
        with csv_path.open(encoding="utf-8") as f:
            f.read(4096)
        return "utf-8"
    except UnicodeDecodeError:
        return "gbk"


def read_csv_file(csv_path: Path, encoding: str | None = None) -> pd.DataFrame:
    """读取 CSV，兼容 GBK 与 UTF-8 编码"""
    file_encoding = encoding or detect_source_encoding(csv_path)
    return pd.read_csv(csv_path, encoding=file_encoding)


def save_csv_file(df: pd.DataFrame, csv_path: Path, encoding: str = "utf-8") -> None:
    """先写入临时文件再替换，避免直接覆盖导致权限冲突或文件损坏"""
    tmp_path = csv_path.with_suffix(f"{csv_path.suffix}.tmp")
    try:
        df.to_csv(tmp_path, index=False, encoding=encoding)
        tmp_path.replace(csv_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def normalize_cell(value: Any, *, strip: bool = True) -> str | None:
    """将单元格标准化：空值、--、仅空白返回 None，否则返回清洗后的字符串"""
    if pd.isna(value):
        return None
    text = str(value)
    if strip:
        text = text.strip()
    text = text.replace("\t", "")
    if text == "" or text == "--":
        return None
    return text


def format_date_yyyymmdd(value: Any) -> str:
    """将日期格式化为 yyyy-mm-dd，优先解析 YYYYMMDD"""
    text = str(value).strip().replace("\t", "")
    if pd.isna(value) or text == "":
        return ""
    parsed = pd.to_datetime(text, format="%Y%m%d", errors="coerce")
    if pd.isna(parsed):
        parsed = pd.to_datetime(text, errors="coerce")
    if pd.isna(parsed):
        return text
    return parsed.strftime("%Y-%m-%d")


def format_date_from_datetime(value: Any) -> str:
    """从下单时间等 datetime 字符串提取日期 yyyy-mm-dd"""
    text = str(value).strip().replace("\t", "")
    if pd.isna(value) or text == "":
        return ""
    parsed = pd.to_datetime(text, errors="coerce")
    if pd.isna(parsed):
        return text
    return parsed.strftime("%Y-%m-%d")


def clean_string_columns(df: pd.DataFrame, *, strip: bool = True) -> pd.DataFrame:
    """清洗字符串列中的制表符与首尾空白"""
    for col in df.columns:
        if df[col].dtype == object:
            df[col] = df[col].apply(
                lambda v, s=strip: (str(v).strip() if s else str(v)).replace("\t", "")
                if pd.notna(v)
                else v
            )
    return df


def get_columns_to_drop(
    df: pd.DataFrame,
    *,
    keep_same_columns: frozenset[str] | None = None,
    scan_df: pd.DataFrame | None = None,
    check_empty: bool = True,
    strip: bool = True,
) -> tuple[list[str], list[str]]:
    """扫描行，返回需删除的全空列名与全相同列名"""
    target = scan_df if scan_df is not None else df
    keep = keep_same_columns or frozenset()
    empty_columns: list[str] = []
    same_columns: list[str] = []

    for col in df.columns:
        if col in keep:
            continue
        normalized = [normalize_cell(v, strip=strip) for v in target[col]]
        if check_empty and all(v is None for v in normalized):
            empty_columns.append(col)
            continue
        if len(set(normalized)) == 1:
            same_columns.append(col)

    return empty_columns, same_columns


def has_tab_characters(df: pd.DataFrame) -> bool:
    """判断数据是否仍含制表符"""
    for col in df.columns:
        if df[col].dtype == object:
            series = df[col].dropna().astype(str)
            if series.str.contains("\t", regex=False).any():
                return True
    return False


def has_whitespace_issues(df: pd.DataFrame) -> bool:
    """判断字符串列是否仍含首尾空白"""
    for col in df.columns:
        if df[col].dtype == object:
            series = df[col].dropna().astype(str)
            if (series != series.str.strip()).any():
                return True
    return False


def has_unformatted_date_columns(
    df: pd.DataFrame,
    date_columns: list[str],
    formatter: Callable[[Any], str],
) -> bool:
    """判断日期列是否尚未按 formatter 格式化"""
    for col in date_columns:
        if col not in df.columns:
            continue
        expected = df[col].apply(formatter)
        if not df[col].equals(expected):
            return True
    return False


def process_csv_file(
    csv_path: Path,
    clean_fn: Callable[[pd.DataFrame], tuple[pd.DataFrame, list[str], list[str]]],
    needs_save_fn: Callable[[pd.DataFrame, str, list[str], list[str]], bool],
    *,
    output_encoding: str = "utf-8",
) -> bool:
    """读取单个 CSV、清洗、按需保存，返回是否成功"""
    source_encoding = detect_source_encoding(csv_path)
    df_before = read_csv_file(csv_path, source_encoding)
    rows_before = len(df_before)
    cols_before = len(df_before.columns)

    df_after, empty_columns, same_columns = clean_fn(df_before)
    needs_save = needs_save_fn(df_before, source_encoding, empty_columns, same_columns)

    print(f"\nCSV: {csv_path.name}")
    print(f"清洗前: {rows_before} 行, {cols_before} 列")
    print(f"删除列数: {len(empty_columns) + len(same_columns)}")
    if empty_columns:
        print(f"  全空列 ({len(empty_columns)}): {empty_columns}")
    print(f"  全相同列 ({len(same_columns)}): {same_columns}")
    print(f"清洗后: {len(df_after)} 行, {len(df_after.columns)} 列")

    if not needs_save:
        print("  已是清洗后数据，跳过保存")
        return True

    try:
        save_csv_file(df_after, csv_path, encoding=output_encoding)
        print("  保存成功")
        return True
    except PermissionError:
        print("  保存失败: 文件被占用，请关闭 Excel 或其他程序后重试")
        return False


def clean_date_column_report(
    df: pd.DataFrame,
    date_columns: list[str],
    formatter: Callable[[Any], str] | None = None,
) -> tuple[pd.DataFrame, list[str], list[str]]:
    """通用报表清洗：格式化日期列、删除全空/全相同列、清洗字符串"""
    fmt = formatter or format_date_yyyymmdd
    df = df.copy()
    for col in date_columns:
        if col in df.columns:
            df[col] = df[col].apply(fmt)

    empty_columns, same_columns = get_columns_to_drop(df)
    df = df.drop(columns=empty_columns + same_columns)
    df = clean_string_columns(df)
    return df, empty_columns, same_columns


def make_date_clean_needs_save(
    date_columns: list[str],
    formatter: Callable[[Any], str] | None = None,
) -> Callable[[pd.DataFrame, str, list[str], list[str]], bool]:
    """生成「日期格式化 + 删列 + 去空白」类 CSV 的 needs_save 判断函数"""
    fmt = formatter or format_date_yyyymmdd

    def needs_save(
        df_before: pd.DataFrame,
        source_encoding: str,
        empty_columns: list[str],
        same_columns: list[str],
    ) -> bool:
        if source_encoding != "utf-8" or empty_columns or same_columns:
            return True
        if has_tab_characters(df_before) or has_whitespace_issues(df_before):
            return True
        return has_unformatted_date_columns(df_before, date_columns, fmt)

    return needs_save


def run_csv_batch(
    csv_dir: Path,
    clean_fn: Callable[[pd.DataFrame], tuple[pd.DataFrame, list[str], list[str]]],
    needs_save_fn: Callable[[pd.DataFrame, str, list[str], list[str]], bool],
    *,
    output_encoding: str = "utf-8",
) -> None:
    """批量清洗目录下全部 CSV 文件"""
    configure_pandas_display()

    csv_files = sorted(csv_dir.glob("*.csv"))
    if not csv_files:
        print(f"未找到 CSV 文件: {csv_dir}")
        return

    print(f"扫描目录: {csv_dir}")
    print(f"共 {len(csv_files)} 个 CSV 文件")

    success_count = 0
    failed_files: list[str] = []

    for csv_path in csv_files:
        if process_csv_file(
            csv_path,
            clean_fn,
            needs_save_fn,
            output_encoding=output_encoding,
        ):
            success_count += 1
        else:
            failed_files.append(csv_path.name)

    print(f"\n全部处理完成: 成功 {success_count}/{len(csv_files)} 个文件")
    if failed_files:
        print(f"保存失败 ({len(failed_files)}): {failed_files}")
