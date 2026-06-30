# -*- coding: utf-8 -*-
"""读取并清洗美团评价分析明细 CSV 文件"""

from pathlib import Path

from read_common import clean_date_column_report, make_date_clean_needs_save, run_csv_batch

CSV_DIR = Path(__file__).resolve().parent.parent / "美团" / "服务数据" / "评价数据"
DATE_COLUMNS = ["评价提交日期"]


def main() -> None:
    run_csv_batch(
        CSV_DIR,
        lambda df: clean_date_column_report(df, DATE_COLUMNS),
        make_date_clean_needs_save(DATE_COLUMNS),
    )


if __name__ == "__main__":
    main()
