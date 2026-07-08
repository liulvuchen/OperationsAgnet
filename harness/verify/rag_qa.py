# -*- coding: utf-8 -*-
"""rag_qa 约束验证：C1 扫描排除、C5 门店元数据"""

from __future__ import annotations

from pathlib import Path
from typing import Any

ORDER_DATA_EXCLUDE = "美团/订单数据"

DEFAULT_STORE = {
    "store_name": "鲸条甄选超市（大居店）",
    "store_id": "29800447",
    "city": "上海",
}


def path_is_order_data_excluded(rel_path: str) -> bool:
    """C1: 路径是否在订单数据排除范围内"""
    norm = rel_path.replace("\\", "/").lstrip("/")
    return norm.startswith(ORDER_DATA_EXCLUDE) or ORDER_DATA_EXCLUDE in norm


def validate_scan_files_no_order_data(files: list[Path | str]) -> list[str]:
    """C1: 扫描结果不得含订单数据目录"""
    errors: list[str] = []
    for fp in files:
        rel = str(fp).replace("\\", "/")
        if path_is_order_data_excluded(rel):
            errors.append(
                f"[rag_qa.C1] 扫描结果包含订单数据路径（应排除）: {rel}"
            )
    return errors


def validate_chunk_store_metadata(chunk: dict[str, Any]) -> list[str]:
    """C5: chunk 须含门店元数据"""
    errors: list[str] = []
    store_id = str(chunk.get("store_id") or chunk.get("metadata", {}).get("store_id") or "")
    store_name = str(chunk.get("store_name") or chunk.get("metadata", {}).get("store_name") or "")
    if store_id != DEFAULT_STORE["store_id"]:
        errors.append(
            f"[rag_qa.C5] store_id 应为 {DEFAULT_STORE['store_id']}，当前为 {store_id!r}"
        )
    if not store_name and "鲸条" not in str(chunk.get("text", "")):
        errors.append("[rag_qa.C5] chunk 缺少门店名称元数据")
    return errors
