# -*- coding: utf-8 -*-
"""data_cleaning / 数据.md 约束验证"""

from __future__ import annotations

import inspect
from pathlib import Path


def validate_atomic_write_in_save_csv(source: str, constraint_id: str = "data_cleaning.C2") -> list[str]:
    """C2: save_csv_file 须使用临时文件再 rename"""
    errors: list[str] = []
    if ".tmp" not in source and "tmp_path" not in source:
        errors.append(
            f"[{constraint_id}] save_csv_file 应经临时文件再 replace，避免半写 corrupt"
        )
    if "replace(" not in source and "rename(" not in source:
        errors.append(f"[{constraint_id}] save_csv_file 缺少原子替换逻辑 replace/rename")
    return errors


def validate_detect_encoding_present(source: str, constraint_id: str = "data_cleaning.C1") -> list[str]:
    """C1: 须有 detect_source_encoding"""
    if "detect_source_encoding" in source:
        return []
    return [f"[{constraint_id}] read_common 缺少 detect_source_encoding 编码检测"]


def validate_run_data_cleaning_has_tdd(source: str, constraint_id: str = "data_cleaning.C6") -> list[str]:
    """C6: run_data_cleaning 须含 TDD 阶段"""
    if "TDD" in source or "run_tdd" in source or "test_data_import_tdd" in source:
        return []
    return [f"[{constraint_id}] run_data_cleaning.py 缺少 TDD 验证阶段"]


def validate_category_sales_deletes_csv(source: str, constraint_id: str = "data_cleaning.C4") -> list[str]:
    """C4: read_category_sales 成功导出 MD 后删除 CSV"""
    if "unlink" in source or "remove" in source or "delete" in source.lower():
        return []
    return [f"[{constraint_id}] read_category_sales 应在 MD 导出后删除源 CSV"]


def read_module_source(relative_path: str) -> str:
    """读取项目内模块源码"""
    root = Path(__file__).resolve().parent.parent.parent
    path = root / relative_path.replace("/", "\\")
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8")
