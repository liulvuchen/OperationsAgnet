# -*- coding: utf-8 -*-
"""美团数据清洗统一入口：清洗 → RAG 建库 → MySQL 导入 → TDD 验证"""

from __future__ import annotations

import argparse
import importlib
import json
import subprocess
import sys
import time
from pathlib import Path

from data_sync import (
    SyncReport,
    backfill_chunk_registry_from_index,
    backfill_order_row_registry_from_mysql,
    build_data_manifest,
    build_file_snapshots,
    check_partition_gate_thresholds,
    crosscheck_manifest,
    diff_sync_state,
    filter_order_csv_paths,
    init_sync_state_baseline,
    load_data_manifest,
    load_sync_state,
    map_files_to_stages,
    save_data_manifest_atomic,
    save_sync_state,
)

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


def run_rag_build_stages(stages: list[str] | None = None, force: bool = False) -> None:
    """分阶段 RAG 建库；可指定 stage 列表与 force-stage"""
    cmd = [sys.executable, str(DATA_DIR / "rag" / "rag_qa.py"), "build", "--stages"]
    if stages and len(stages) == 1:
        cmd.extend(["--stage", stages[0]])
        if force:
            cmd.append("--force-stage")
    elif stages:
        for stage in stages:
            stage_cmd = cmd + ["--stage", stage, "--force-stage"]
            print("执行:", " ".join(stage_cmd))
            subprocess.run(stage_cmd, check=True, cwd=PROJECT_ROOT)
        return
    print("执行:", " ".join(cmd))
    subprocess.run(cmd, check=True, cwd=PROJECT_ROOT)


def run_rag_build() -> None:
    run_rag_build_stages()


def run_mysql_import(files: list[str] | None = None) -> None:
    """批量或选择性导入订单 CSV 到 MySQL"""
    cmd = [sys.executable, str(DATA_DIR / "import_order_data_to_mysql.py")]
    if files:
        cmd.extend(["--files", *files])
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


def run_sync_scan(dry_run: bool = False) -> tuple[SyncReport, dict]:
    """扫描变更并输出 SyncReport"""
    current = build_file_snapshots()
    previous = load_sync_state()
    diff = diff_sync_state(current, previous)
    report = SyncReport(
        changed_files=len(diff.touched),
        rag_stages=map_files_to_stages(diff.touched),
        sql_files=filter_order_csv_paths(diff.touched),
    )
    print("=== Sync 扫描报告 ===")
    print(f"变更/新增文件: {len(diff.touched)}")
    print(f"  changed: {len(diff.changed)}")
    print(f"  new: {len(diff.new)}")
    print(f"  deleted: {len(diff.deleted)}")
    print(f"  unchanged: {len(diff.unchanged)}")
    if diff.touched:
        print("受影响文件:")
        for rel in diff.touched[:20]:
            print(f"  - {rel}")
        if len(diff.touched) > 20:
            print(f"  ... 共 {len(diff.touched)} 个")
    print(f"RAG stages: {report.rag_stages or '(无)'}")
    print(f"SQL files: {len(report.sql_files)} 个")
    if dry_run:
        print("\n(--dry-run 模式，未写入 sync_state)")
    return report, current


def run_backfill() -> None:
    """一次性回填 chunk_registry + order_row_registry + sync_state 基线"""
    print("=== Phase0 回填 ===")
    try:
        before, added = backfill_chunk_registry_from_index()
        print(f"chunk_registry: 原有 {before} 条, 新增 {added} 条")
    except FileNotFoundError as exc:
        print(f"chunk_registry 跳过: {exc}")

    cmd = [sys.executable, str(DATA_DIR / "import_order_data_to_mysql.py"), "--backfill-registry"]
    print("执行:", " ".join(cmd))
    result = subprocess.run(cmd, cwd=PROJECT_ROOT)
    if result.returncode != 0:
        raise SystemExit(result.returncode)

    count = init_sync_state_baseline()
    print(f"sync_state 基线: {count} 个文件")


def run_manifest_only() -> None:
    """从现有索引/registry 反查生成 manifest"""
    manifest = build_data_manifest()
    prev = load_data_manifest()
    errors = crosscheck_manifest(manifest, prev)
    path = save_data_manifest_atomic(manifest)
    print(f"manifest 已写入: {path}")
    if errors:
        print("CrossCheck 警告:")
        for err in errors:
            print(f"  - {err}")
    else:
        print("CrossCheck 通过")


def run_apply(args: argparse.Namespace) -> None:
    """变更扫描 → 选择性 RAG/SQL 更新 → 验收 → manifest"""
    t0 = time.perf_counter()
    report, current = run_sync_scan(dry_run=args.dry_run)
    touched = report.rag_stages or report.sql_files
    if not touched and not args.force:
        print("\n无变更文件，跳过 RAG/SQL 更新")
        if not args.dry_run:
            save_sync_state(current)
        return

    if args.dry_run:
        gate = check_partition_gate_thresholds()
        print(f"\nPhase3 门禁: recommend_partition={gate['recommend_partition_scheme']}")
        return

    if not args.skip_clean:
        print("\n========== 阶段 1: 数据清洗 ==========")
        run_clean_stage()

    if not args.skip_rag and report.rag_stages:
        print("\n========== 阶段 2: RAG 选择性建库 ==========")
        run_rag_build_stages(stages=report.rag_stages, force=True)
    elif args.skip_rag:
        print("跳过 RAG 建库")

    if not args.skip_mysql and report.sql_files:
        print("\n========== 阶段 3: SQL 选择性导入 ==========")
        run_mysql_import(files=report.sql_files)
    elif args.skip_mysql:
        print("跳过 MySQL 导入")

    save_sync_state(current)

    dedup_stats = {
        "rag_skipped": report.rag_skipped,
        "rag_added": report.rag_added,
        "sql_skipped": report.sql_skipped,
        "sql_added": report.sql_added,
    }
    manifest = build_data_manifest(dedup_stats=dedup_stats)
    prev = load_data_manifest()
    errors = crosscheck_manifest(manifest, prev)
    save_data_manifest_atomic(manifest)
    print(f"\nmanifest 已更新: {manifest.get('freshness', {}).get('aligned_months', [])}")
    if errors:
        print("CrossCheck 警告:")
        for err in errors:
            print(f"  - {err}")

    if not args.skip_tdd:
        print("\n========== 阶段 4: TDD 验证 ==========")
        run_tdd(args.tdd_month)

    elapsed = time.perf_counter() - t0
    gate = check_partition_gate_thresholds(last_apply_seconds=elapsed)
    print(f"\n=== SyncReport ===")
    print(json.dumps({**report.__dict__, "elapsed_sec": round(elapsed, 1)}, ensure_ascii=False, indent=2))
    print(f"Phase3 门禁: recommend_partition={gate['recommend_partition_scheme']}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="美团数据清洗统一入口")
    parser.add_argument("--clean-only", action="store_true", help="仅执行数据清洗")
    parser.add_argument("--skip-clean", action="store_true", help="跳过数据清洗")
    parser.add_argument("--skip-rag", action="store_true", help="跳过 RAG 建库")
    parser.add_argument("--skip-mysql", action="store_true", help="跳过 MySQL 导入")
    parser.add_argument("--skip-tdd", action="store_true", help="跳过 TDD 验证")
    parser.add_argument("--tdd-only", action="store_true", help="仅执行 TDD 验证")
    parser.add_argument("--tdd-month", default=None, help="TDD 月份 token，如 202607")
    parser.add_argument("--sync", action="store_true", help="仅扫描变更并输出报告")
    parser.add_argument("--apply", action="store_true", help="扫描并执行选择性更新")
    parser.add_argument("--dry-run", action="store_true", help="预览将更新的 stage 与 SQL 文件")
    parser.add_argument("--backfill", action="store_true", help="一次性回填 registry 与 sync_state 基线")
    parser.add_argument("--init-sync-state", action="store_true", help="仅初始化 sync_state 基线")
    parser.add_argument("--manifest-only", action="store_true", help="从现有索引反查生成 manifest")
    parser.add_argument("--force", action="store_true", help="--apply 时无变更也继续全流水线")
    return parser.parse_args()


def main() -> None:
    _ensure_data_path()
    args = parse_args()

    if args.backfill:
        run_backfill()
        print("\n回填完成。")
        return

    if args.init_sync_state:
        count = init_sync_state_baseline()
        print(f"sync_state 基线已写入: {count} 个文件")
        return

    if args.manifest_only:
        run_manifest_only()
        return

    if args.sync or args.dry_run:
        run_sync_scan(dry_run=args.dry_run)
        if not args.dry_run and args.sync and not args.apply:
            current = build_file_snapshots()
            save_sync_state(current)
            print("\nsync_state 已更新")
        return

    if args.apply:
        try:
            run_apply(args)
        except subprocess.CalledProcessError:
            print("选择性更新失败，已中止")
            sys.exit(1)
        print("\n全部完成。")
        return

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

    manifest = build_data_manifest()
    save_data_manifest_atomic(manifest)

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
