# -*- coding: utf-8 -*-
"""扫描美团订单数据 CSV 并导入 MySQL"""

import argparse
import hashlib
import os
import sys
from pathlib import Path
from typing import Any, Callable

import pandas as pd
import pymysql

from data_sync import (
    backfill_order_row_registry_from_mysql,
    load_order_row_registry,
    row_hash_from_db_row,
    save_order_row_registry,
)
from read_after_sales_order_data import clean_after_sales_order_data
from read_common import detect_source_encoding, read_csv_file
from read_order_product_data import clean_order_product_data

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ORDER_DATA_DIR = PROJECT_ROOT / "美团" / "订单数据"

PRODUCT_DIR = ORDER_DATA_DIR / "商品数据"
AFTER_SALES_DIR = ORDER_DATA_DIR / "售后订单数据"
PROBLEM_DIR = ORDER_DATA_DIR / "问题订单数据"

BATCH_SIZE = 500

PRODUCT_COLUMN_MAP: dict[str, str] = {
    "日期": "order_date",
    "订单编号": "order_no",
    "下单时间": "order_time",
    "店铺名称": "store_name",
    "店铺ID": "store_id",
    "店铺所在城市": "store_city",
    "接单时长": "accept_duration",
    "订单状态": "order_status",
    "订单配送状态": "delivery_status",
    "是否预订单": "is_preorder",
    "订单总金额": "order_total_amount",
    "订单折扣后金额": "order_discount_amount",
    "平台承担活动金额": "platform_promo_amount",
    "商家承担活动金额": "merchant_promo_amount",
    "商品分类": "product_category",
    "商品名称": "product_name",
    "UPC码": "upc_code",
    "商品SKU码": "product_sku_code",
    "商品销售数量": "product_qty",
    "商品原价销售额": "product_original_sales",
    "商品实付销售额": "product_actual_sales",
    "商品总补贴金额": "product_total_subsidy",
    "商品商家补贴金额": "product_merchant_subsidy",
    "商品平台补贴金额": "product_platform_subsidy",
    "是否部分退款商品": "is_partial_refund",
    "部分退款商品数量": "partial_refund_qty",
    "部分退款商品金额": "partial_refund_amount",
    "配送费": "delivery_fee",
    "是否活动订单": "is_promo_order",
    "优惠活动": "promo_activity",
    "是否催单": "is_urged",
    "回复状态": "reply_status",
    "商家回复内容": "merchant_reply",
    "配送时长": "delivery_duration",
    "订单完成时间": "order_complete_time",
    "订单取消原因（仅取消订单）": "order_cancel_reason",
    "是否超时配送": "is_overtime_delivery",
}

AFTER_SALES_COLUMN_MAP: dict[str, str] = {
    "店铺名称": "store_name",
    "店铺ID": "store_id",
    "店铺所在城市": "store_city",
    "下单时间": "order_time",
    "售后发起时间": "after_sales_start_time",
    "展示订单号": "display_order_no",
    "订单总金额（元）": "order_total_amount",
    "退款类型": "refund_type",
    "售后类型": "after_sales_type",
    "退款原因": "refund_reason",
    "成功退款金额（元）": "refund_success_amount",
    "退款商品": "refund_products",
    "退款发起方": "refund_initiator",
    "退款审核结果": "refund_audit_result",
    "退款处理时长（分钟）": "refund_process_minutes",
    "极速退款类型": "fast_refund_type",
}

PROBLEM_COLUMN_MAP: dict[str, str] = {
    "订单编号": "order_no",
    "下单时间": "order_time",
    "店铺名称": "store_name",
    "店铺ID": "store_id",
    "店铺所在城市": "store_city",
    "订单总金额（元）": "order_total_amount",
    "退款金额（元）": "refund_amount",
    "退款商品": "refund_products",
    "商家服务问题": "merchant_service_issue",
    "退款类型": "refund_type",
    "是否平台介入退款": "is_platform_intervene",
    "是否缺货退款": "is_out_of_stock_refund",
}

PRODUCT_DB_COLUMNS = list(PRODUCT_COLUMN_MAP.values()) + ["source_file", "source_row"]
AFTER_SALES_DB_COLUMNS = list(AFTER_SALES_COLUMN_MAP.values()) + ["source_file", "source_row"]
PROBLEM_DB_COLUMNS = list(PROBLEM_COLUMN_MAP.values()) + ["source_file", "source_row"]

DATE_COLUMNS = {"order_date"}
DATETIME_COLUMNS = {"order_time", "order_complete_time", "after_sales_start_time"}
DECIMAL_COLUMNS = {
    "order_total_amount",
    "order_discount_amount",
    "platform_promo_amount",
    "merchant_promo_amount",
    "product_original_sales",
    "product_actual_sales",
    "product_total_subsidy",
    "product_merchant_subsidy",
    "product_platform_subsidy",
    "partial_refund_amount",
    "delivery_fee",
    "refund_success_amount",
    "refund_process_minutes",
    "refund_amount",
}
INT_COLUMNS = {"product_qty", "partial_refund_qty"}
ORDER_NO_COLUMNS = {"order_no", "display_order_no", "store_id", "upc_code", "product_sku_code"}


def get_mysql_config() -> dict[str, Any]:
    """从环境变量读取 MySQL 连接配置"""
    return {
        "host": os.getenv("MYSQL_HOST", "127.0.0.1"),
        "port": int(os.getenv("MYSQL_PORT", "3306")),
        "user": os.getenv("MYSQL_USER", "root"),
        "password": os.getenv("MYSQL_PASSWORD", ""),
        "database": os.getenv("MYSQL_DATABASE", "operationsdb"),
        "charset": "utf8mb4",
    }


def clean_problem_order_data(df: pd.DataFrame) -> pd.DataFrame:
    """清洗问题订单数据：删除制表符与首尾空白"""
    df = df.copy()
    for col in df.columns:
        if df[col].dtype == object:
            df[col] = df[col].apply(
                lambda v: str(v).strip().replace("\t", "") if pd.notna(v) else v
            )
    return df


def calc_file_md5(file_path: Path) -> str:
    """计算文件 MD5"""
    md5 = hashlib.md5()
    with file_path.open("rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            md5.update(chunk)
    return md5.hexdigest()


def is_empty_value(value: Any) -> bool:
    """判断是否为空值或占位符"""
    if value is None or pd.isna(value):
        return True
    text = str(value).strip()
    return text == "" or text == "--"


def to_db_value(value: Any, column: str) -> Any:
    """将单元格转换为数据库可写入的值"""
    if is_empty_value(value):
        return None

    if column in ORDER_NO_COLUMNS:
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value).strip().replace("\t", "")

    if column in DATE_COLUMNS:
        parsed = pd.to_datetime(value, errors="coerce")
        if pd.isna(parsed):
            return None
        return parsed.strftime("%Y-%m-%d")

    if column in DATETIME_COLUMNS:
        parsed = pd.to_datetime(value, errors="coerce")
        if pd.isna(parsed):
            return None
        return parsed.to_pydatetime()

    if column in DECIMAL_COLUMNS:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    if column in INT_COLUMNS:
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None

    return str(value).strip().replace("\t", "")


def map_dataframe_to_rows(
    df: pd.DataFrame,
    column_map: dict[str, str],
    db_columns: list[str],
    source_file: str,
) -> list[tuple[Any, ...]]:
    """将 DataFrame 映射为数据库行"""
    rows: list[tuple[Any, ...]] = []
    for row_idx, row in df.iterrows():
        source_row = int(row_idx) + 2
        record: dict[str, Any] = {}
        for csv_col, db_col in column_map.items():
            if csv_col in df.columns:
                record[db_col] = to_db_value(row[csv_col], db_col)
            else:
                record[db_col] = None
        record["source_file"] = source_file
        record["source_row"] = source_row
        rows.append(tuple(record[col] for col in db_columns))
    return rows


def is_file_imported(conn: pymysql.Connection, file_md5: str, table_name: str) -> bool:
    """检查相同 MD5 是否已成功导入"""
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT id FROM data_import_log
            WHERE file_md5 = %s AND table_name = %s AND status = 'success'
            LIMIT 1
            """,
            (file_md5, table_name),
        )
        return cursor.fetchone() is not None


def delete_by_source_file(conn: pymysql.Connection, table_name: str, source_file: str) -> None:
    """删除同一来源文件的历史数据"""
    with conn.cursor() as cursor:
        cursor.execute(
            f"DELETE FROM `{table_name}` WHERE source_file = %s",
            (source_file,),
        )


def write_import_log(
    conn: pymysql.Connection,
    file_path: str,
    file_name: str,
    table_name: str,
    file_md5: str,
    row_count: int,
    status: str,
    error_message: str | None = None,
) -> None:
    """写入导入日志"""
    with conn.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO data_import_log
            (file_path, file_name, table_name, file_md5, row_count, status, error_message)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (file_path, file_name, table_name, file_md5, row_count, status, error_message),
        )


def batch_insert(
    conn: pymysql.Connection,
    table_name: str,
    columns: list[str],
    rows: list[tuple[Any, ...]],
) -> None:
    """批量插入数据"""
    if not rows:
        return
    placeholders = ", ".join(["%s"] * len(columns))
    column_sql = ", ".join(f"`{col}`" for col in columns)
    sql = f"INSERT INTO `{table_name}` ({column_sql}) VALUES ({placeholders})"
    with conn.cursor() as cursor:
        for i in range(0, len(rows), BATCH_SIZE):
            cursor.executemany(sql, rows[i : i + BATCH_SIZE])


def apply_clean(df: pd.DataFrame, clean_func: Callable) -> pd.DataFrame:
    """执行清洗函数，兼容返回 DataFrame 或 (DataFrame, meta) 两种形式"""
    result = clean_func(df)
    if isinstance(result, tuple):
        return result[0]
    return result


def filter_rows_noadd(
    rows: list[tuple[Any, ...]],
    table_name: str,
    db_columns: list[str],
    registry: Any,
) -> tuple[list[tuple[Any, ...]], int]:
    """命中 row_hash 则完全跳过 INSERT（NoAdd）"""
    kept: list[tuple[Any, ...]] = []
    skipped = 0
    for row in rows:
        row_dict = dict(zip(db_columns, row))
        row_hash = row_hash_from_db_row(table_name, row_dict)
        if registry.has(row_hash):
            skipped += 1
            continue
        kept.append(row)
    return kept, skipped


def register_rows_after_insert(
    rows: list[tuple[Any, ...]],
    table_name: str,
    db_columns: list[str],
    registry: Any,
) -> int:
    added = 0
    for row in rows:
        row_dict = dict(zip(db_columns, row))
        row_hash = row_hash_from_db_row(table_name, row_dict)
        if registry.has(row_hash):
            continue
        registry.register(row_hash, table_name, str(row_dict.get("source_file", "")))
        added += 1
    return added


def import_csv_file(
    conn: pymysql.Connection,
    csv_path: Path,
    table_name: str,
    column_map: dict[str, str],
    db_columns: list[str],
    clean_func: Callable,
    registry: Any | None = None,
) -> tuple[bool, int, int]:
    """导入单个 CSV 文件；返回 (成功, 新增行数, NoAdd跳过行数)"""
    registry = registry or load_order_row_registry()
    relative_path = str(csv_path.relative_to(PROJECT_ROOT))
    file_md5 = calc_file_md5(csv_path)

    if is_file_imported(conn, file_md5, table_name):
        print(f"  跳过（已导入）: {csv_path.name}")
        return True, 0, 0

    encoding = detect_source_encoding(csv_path)
    df = read_csv_file(csv_path, encoding)
    df = apply_clean(df, clean_func)

    rows = map_dataframe_to_rows(df, column_map, db_columns, csv_path.name)
    rows, skipped = filter_rows_noadd(rows, table_name, db_columns, registry)

    try:
        delete_by_source_file(conn, table_name, csv_path.name)
        registry.remove_by_source_file(csv_path.name)
        batch_insert(conn, table_name, db_columns, rows)
        added = register_rows_after_insert(rows, table_name, db_columns, registry)
        save_order_row_registry(registry)
        write_import_log(
            conn,
            relative_path,
            csv_path.name,
            table_name,
            file_md5,
            len(rows),
            "success",
        )
        conn.commit()
        print(
            f"  导入成功: {csv_path.name}，新增 {len(rows)} 行, NoAdd跳过 {skipped} 行 -> {table_name}"
        )
        return True, len(rows), skipped
    except Exception as exc:
        conn.rollback()
        write_import_log(
            conn,
            relative_path,
            csv_path.name,
            table_name,
            file_md5,
            0,
            "failed",
            str(exc),
        )
        conn.commit()
        print(f"  导入失败: {csv_path.name}，原因: {exc}")
        return False, 0, skipped


def import_directory(
    conn: pymysql.Connection,
    directory: Path,
    table_name: str,
    column_map: dict[str, str],
    db_columns: list[str],
    clean_func: Callable,
    file_filter: set[str] | None = None,
    registry: Any | None = None,
) -> tuple[int, int, int, int]:
    """导入目录下 CSV；返回 (成功文件数, 失败文件数, 新增行数, NoAdd跳过行数)"""
    csv_files = sorted(directory.glob("*.csv"))
    if file_filter:
        csv_files = [p for p in csv_files if p.name in file_filter or str(p) in file_filter]
    if not csv_files:
        print(f"未找到 CSV: {directory}")
        return 0, 0, 0, 0

    success = 0
    failed = 0
    total_added = 0
    total_skipped = 0
    print(f"\n目录: {directory.name}，共 {len(csv_files)} 个文件")
    for csv_path in csv_files:
        ok, added, skipped = import_csv_file(
            conn, csv_path, table_name, column_map, db_columns, clean_func, registry=registry
        )
        total_added += added
        total_skipped += skipped
        if ok:
            success += 1
        else:
            failed += 1
    return success, failed, total_added, total_skipped


def print_summary(conn: pymysql.Connection) -> None:
    """打印表行数与导入日志摘要"""
    tables = ["order_product_item", "order_after_sales", "order_problem"]
    print("\n=== 表行数统计 ===")
    with conn.cursor() as cursor:
        for table in tables:
            cursor.execute(f"SELECT COUNT(*) FROM `{table}`")
            count = cursor.fetchone()[0]
            print(f"  {table}: {count}")

        cursor.execute(
            """
            SELECT table_name, SUM(row_count) AS total_rows, COUNT(*) AS file_count
            FROM data_import_log
            WHERE status = 'success'
            GROUP BY table_name
            """
        )
        print("\n=== 导入日志汇总 ===")
        for table_name, total_rows, file_count in cursor.fetchall():
            print(f"  {table_name}: {file_count} 个文件, {total_rows} 行")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="美团订单 CSV 导入 MySQL")
    parser.add_argument(
        "--files",
        nargs="*",
        default=None,
        help="仅导入指定 CSV 文件名或相对路径（可多个）",
    )
    parser.add_argument(
        "--backfill-registry",
        action="store_true",
        help="从 MySQL 现有行回填 order_row_registry",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = get_mysql_config()
    print(f"MySQL: {config['user']}@{config['host']}:{config['port']}/{config['database']}")
    print(f"扫描目录: {ORDER_DATA_DIR}")

    try:
        conn = pymysql.connect(
            **config,
            init_command="SET NAMES utf8mb4 COLLATE utf8mb4_unicode_ci",
        )
    except pymysql.Error as exc:
        print(f"连接 MySQL 失败: {exc}")
        print("请设置环境变量 MYSQL_HOST / MYSQL_PORT / MYSQL_USER / MYSQL_PASSWORD / MYSQL_DATABASE")
        sys.exit(1)

    if args.backfill_registry:
        try:
            before, added = backfill_order_row_registry_from_mysql(conn)
            print(f"order_row_registry 回填完成: 原有 {before} 条, 新增 {added} 条")
        finally:
            conn.close()
        return

    file_filter: set[str] | None = None
    if args.files:
        file_filter = set()
        for item in args.files:
            file_filter.add(Path(item).name)
            file_filter.add(item.replace("\\", "/"))

    total_success = 0
    total_failed = 0
    total_added = 0
    total_skipped = 0
    registry = load_order_row_registry()

    try:
        s, f, a, sk = import_directory(
            conn,
            PRODUCT_DIR,
            "order_product_item",
            PRODUCT_COLUMN_MAP,
            PRODUCT_DB_COLUMNS,
            clean_order_product_data,
            file_filter=file_filter,
            registry=registry,
        )
        total_success += s
        total_failed += f
        total_added += a
        total_skipped += sk

        s, f, a, sk = import_directory(
            conn,
            AFTER_SALES_DIR,
            "order_after_sales",
            AFTER_SALES_COLUMN_MAP,
            AFTER_SALES_DB_COLUMNS,
            clean_after_sales_order_data,
            file_filter=file_filter,
            registry=registry,
        )
        total_success += s
        total_failed += f
        total_added += a
        total_skipped += sk

        s, f, a, sk = import_directory(
            conn,
            PROBLEM_DIR,
            "order_problem",
            PROBLEM_COLUMN_MAP,
            PROBLEM_DB_COLUMNS,
            clean_problem_order_data,
            file_filter=file_filter,
            registry=registry,
        )
        total_success += s
        total_failed += f
        total_added += a
        total_skipped += sk

        print_summary(conn)
        print(
            f"\n全部完成: 成功 {total_success} 个文件, 失败 {total_failed} 个文件, "
            f"新增 {total_added} 行, NoAdd跳过 {total_skipped} 行"
        )
    finally:
        conn.close()


if __name__ == "__main__":
    main()
