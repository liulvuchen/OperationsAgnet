# -*- coding: utf-8 -*-
"""
Harness 统一门禁：Guides + Sensors 闭环
Inform -> Constrain -> Verify
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _run_cmd(cmd: list[str], label: str) -> bool:
    print(f"\n========== {label} ==========")
    result = subprocess.run(cmd, cwd=PROJECT_ROOT)
    if result.returncode != 0:
        print(f"{label} 失败 (exit {result.returncode})")
        return False
    print(f"{label} 通过")
    return True


def run_lint() -> bool:
    """Constrain：项目结构 Lint"""
    return _run_cmd([sys.executable, str(PROJECT_ROOT / "harness" / "constrain.py")], "Constrain Lint")


def run_verify_tests(integration: bool = False) -> bool:
    """Verify：Harness TDD 测试"""
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "tests/test_harness_constrain.py",
        "tests/test_harness_coverage.py",
        "tests/test_harness_verify_rag.py",
        "tests/test_harness_verify_sql.py",
        "tests/test_harness_verify_as.py",
        "tests/test_harness_verify_agent.py",
        "tests/test_harness_verify_cleaning.py",
        "-v",
    ]
    if not integration:
        cmd.extend(["-m", "not integration"])
    return _run_cmd(cmd, "Verify Harness Tests")


def run_pytest_fast() -> bool:
    """Verify：全项目单元测试（不含 integration）"""
    return _run_cmd(
        [sys.executable, "-m", "pytest", "tests/", "-v", "-m", "not integration", "-q"],
        "Verify pytest (not integration)",
    )


def run_pytest_all() -> bool:
    """Verify：全项目测试含 integration"""
    return _run_cmd(
        [sys.executable, "-m", "pytest", "tests/", "-v"],
        "Verify pytest (all)",
    )


def run_agent_integration_tests() -> bool:
    """Verify：主 Agent 集成 TDD 用例表与负向校验（不含 live integration）"""
    return _run_cmd(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/test_meituan_assistant_integration.py",
            "-v",
            "-m",
            "not integration or agent_neg",
            "-q",
        ],
        "Verify Agent Integration (unit+neg)",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Harness 统一门禁")
    parser.add_argument("--lint", action="store_true", help="运行 Constrain Lint")
    parser.add_argument("--verify", action="store_true", help="运行 Harness Verify 测试")
    parser.add_argument("--pytest-fast", action="store_true", help="运行全项目单元测试")
    parser.add_argument("--integration", action="store_true", help="含 integration 标记")
    parser.add_argument("--all", action="store_true", help="lint + verify + pytest-fast")
    args = parser.parse_args()

    if not any([args.lint, args.verify, args.pytest_fast, args.all]):
        args.all = True

    ok = True
    if args.lint or args.all:
        ok = run_lint() and ok
    if args.verify or args.all:
        ok = run_verify_tests(integration=args.integration) and ok
    if args.pytest_fast or args.all:
        ok = run_pytest_fast() and ok
    if args.integration and args.all:
        ok = run_agent_integration_tests() and ok
        ok = run_pytest_all() and ok

    if ok:
        print("\n========== Harness 门禁全部通过 ==========")
        return 0
    print("\n========== Harness 门禁失败 ==========")
    return 1


if __name__ == "__main__":
    sys.exit(main())
