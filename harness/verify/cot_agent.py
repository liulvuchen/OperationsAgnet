# -*- coding: utf-8 -*-
"""cot_protocol / agent 约束验证：C1 COT 不可外露、C5 温暖事务风"""

from __future__ import annotations

import re

# 用户可见回复中禁止出现的 COT/内部标记
_COT_LEAK_PATTERNS = [
    re.compile(r"\bStep\s+\d+\b", re.I),
    re.compile(r"\bcot_summary\b", re.I),
    re.compile(r"\bmust_have_evidence\b", re.I),
    re.compile(r"\bintent_hint\b", re.I),
    re.compile(r"\bstructured_rewrite\b", re.I),
    re.compile(r"\bagentic_search\b", re.I),
    re.compile(r"\bquery_operations_db\b", re.I),
    re.compile(r"\bsearch_native_rag\b", re.I),
    re.compile(r"\bSELECT\s+.+\s+FROM\b", re.I),
    re.compile(r"\border_product_item\b", re.I),
    re.compile(r"\bCOT\s*推理\b", re.I),
]

# 公文式开头（agent.C5）
_FORMAL_OPENINGS = [
    "根据数据库查询结果",
    "根据检索结果",
    "经查询",
    "查询结果显示",
    "系统返回",
]


def detect_cot_leaks(text: str, constraint_id: str = "cot_protocol.C1") -> list[str]:
    """C1/C4: 检测用户回复中的 COT 或内部信息泄露"""
    errors: list[str] = []
    for pat in _COT_LEAK_PATTERNS:
        m = pat.search(text or "")
        if m:
            errors.append(
                f"[{constraint_id}] 用户可见回复不得包含内部标记: {m.group(0)!r}"
            )
    return errors


def sanitize_user_reply(text: str) -> str:
    """
    过滤用户可见回复中的 COT/工具/SQL 泄露（运行时 Constrain）。
    移除匹配行或替换为空白。
    """
    if not text:
        return text
    lines = text.splitlines()
    cleaned: list[str] = []
    for line in lines:
        skip = False
        for pat in _COT_LEAK_PATTERNS:
            if pat.search(line):
                skip = True
                break
        if not skip:
            cleaned.append(line)
    result = "\n".join(cleaned).strip()
    return result if result else text.strip()


def validate_warm_tone(text: str, constraint_id: str = "agent.C5") -> list[str]:
    """C5: 禁止公文式开头"""
    errors: list[str] = []
    stripped = (text or "").strip()
    for opening in _FORMAL_OPENINGS:
        if stripped.startswith(opening):
            errors.append(
                f"[{constraint_id}] 回复不得以公文式开头 {opening!r}；请使用温暖事务风"
            )
            break
    return errors


def validate_prompt_has_cot_reference(prompt_text: str, constraint_id: str = "cot_protocol.C1") -> list[str]:
    """C1: system_prompt 须引用 cot_protocol"""
    if "cot_protocol" in prompt_text or "COT 推理协议" in prompt_text:
        return []
    return [f"[{constraint_id}] system_prompt 须引用 cot_protocol 或 COT 推理协议"]


def validate_no_unreplaced_placeholders(text: str, constraint_id: str = "cot_protocol.C6") -> list[str]:
    """C6: 不得残留 {current_date} / {current_year} 占位符"""
    errors: list[str] = []
    if "{current_date}" in text:
        errors.append(f"[{constraint_id}] 残留未替换占位符 {{current_date}}")
    if "{current_year}" in text:
        errors.append(f"[{constraint_id}] 残留未替换占位符 {{current_year}}")
    return errors
