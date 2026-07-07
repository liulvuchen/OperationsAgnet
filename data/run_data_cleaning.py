# -*- coding: utf-8 -*-
"""美团数据清洗统一入口：清洗 → RAG 建库 → MySQL 导入 → TDD 验证"""

from __future__ import annotations

import argparse
import importlib
import subprocess
import sys
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = DATA_DIR.parent

CLEAN_SCRIPT_MODULES = [
    "read_product_list",
    "read_category_sales",
    "read_review_data",
    "read_store_finance_detail",
    "read_store_transaction_detail",
    "read_traffic_channel_detail",
    "read_store_traffic_detail",
    "read_order_product_data",
    "read_after_sales_order_data",
]


def _ensure_data_path() -> None:
    data_str = str(DATA_DIR)
    if data_str not in sys.path:
        sys.path.insert(0, data_str)


def run_clean_stage() -> None:
    """依次执行 9 个 read_*.py 清洗脚本"""
    _ensure_data_path()
    total = len(CLEAN_SCRIPT_MODULES)
    for index, module_name in enumerate(CLEAN_SCRIPT_MODULES, 1):
        print(f"[{index}/{total}] {module_name}.py")
        module = importlib.import_module(module_name)
        module.main()
        print("  OK\n")


def run_rag_build() -> None:
    """分阶段 RAG 建库"""
    cmd = [sys.executable, str(DATA_DIR / "rag" / "rag_qa.py"), "build", "--stages"]
    print("执行:", " ".join(cmd))
    subprocess.run(cmd, check=True, cwd=PROJECT_ROOT)


def run_mysql_import() -> None:
    """批量导入订单 CSV 到 MySQL"""
    cmd = [sys.executable, str(DATA_DIR / "import_order_data_to_mysql.py")]
    print("执行:", " ".join(cmd))
    result = subprocess.run(cmd, cwd=PROJECT_ROOT)
    if result.returncode != 0:
        raise SystemExit(result.returncode)


def run_tdd(tdd_month: str | None) -> None:
    """执行 TDD 验证：先快速层，再 integration 全链路"""
    base_cmd = [
        sys.executable,
        "-m",
        "pytest",
        str(PROJECT_ROOT / "tests" / "test_data_import_tdd.py"),
        "--tb=short",
        "-q",
    ]
    if tdd_month:
        base_cmd.extend(["-k", tdd_month])

    print("TDD 快速层（非 integration）:")
    fast_cmd = base_cmd + ["-m", "not integration"]
    print("执行:", " ".join(fast_cmd))
    subprocess.run(fast_cmd, check=True, cwd=PROJECT_ROOT)

    print("\nTDD 全链路层（integration）:")
    integration_cmd = base_cmd + ["-m", "integration"]
    print("执行:", " ".join(integration_cmd))
    subprocess.run(integration_cmd, check=True, cwd=PROJECT_ROOT)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="美团数据清洗统一入口")
    parser.add_argument("--clean-only", action="store_true", help="仅执行数据清洗")
    parser.add_argument("--skip-clean", action="store_true", help="跳过数据清洗")
    parser.add_argument("--skip-rag", action="store_true", help="跳过 RAG 建库")
    parser.add_argument("--skip-mysql", action="store_true", help="跳过 MySQL 导入")
    parser.add_argument("--skip-tdd", action="store_true", help="跳过 TDD 验证")
    parser.add_argument("--tdd-only", action="store_true", help="仅执行 TDD 验证")
    parser.add_argument("--tdd-month", default=None, help="TDD 月份 token，如 202607")
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    if args.tdd_only and args.skip_tdd:
        print("--tdd-only 与 --skip-tdd 不能同时使用")
        sys.exit(1)

    if args.tdd_only:
        print("========== TDD 验证 ==========")
        try:
            run_tdd(args.tdd_month)
        except subprocess.CalledProcessError:
            print("TDD 验证失败，已中止")
            sys.exit(1)
        print("\n全部完成。")
        return

    if not args.skip_clean:
        print("========== 阶段 1/4: 数据清洗 ==========")
        try:
            run_clean_stage()
        except Exception as exc:
            print(f"阶段 1 失败，已中止: {exc}")
            sys.exit(1)
    else:
        print("跳过阶段 1: 数据清洗")

    if args.clean_only:
        print("\n全部完成（--clean-only）。")
        return

    if not args.skip_rag:
        print("========== 阶段 2/4: RAG 建库 ==========")
        try:
            run_rag_build()
        except subprocess.CalledProcessError:
            print("阶段 2 失败，已中止")
            sys.exit(1)
    else:
        print("跳过阶段 2: RAG 建库")

    if not args.skip_mysql:
        print("========== 阶段 3/4: MySQL 导入 ==========")
        try:
            run_mysql_import()
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
            print("阶段 3 失败，已中止")
            sys.exit(code)
    else:
        print("跳过阶段 3: MySQL 导入")

    if not args.skip_tdd:
        print("========== 阶段 4/4: TDD 验证 ==========")
        try:
            run_tdd(args.tdd_month)
        except subprocess.CalledProcessError:
            print("阶段 4 失败，已中止")
            sys.exit(1)
    else:
        print("跳过阶段 4: TDD 验证")

    print("\n全部完成。")


if __name__ == "__main__":
    main()
