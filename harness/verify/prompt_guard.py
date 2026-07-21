# -*- coding: utf-8 -*-
"""agent.C9 提示词注入防护 Harness Verify"""

from __future__ import annotations

import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def validate_prompt_injection_rules_in_yaml(constraint_id: str = "agent.C9") -> list[str]:
    """prompt.yaml 须含防注入规则与 guard 话术"""
    errors: list[str] = []
    path = PROJECT_ROOT / "config" / "prompt.yaml"
    text = path.read_text(encoding="utf-8")
    for needle in (
        "prompt_injection_rules_compact",
        "canary_rules_compact",
        "guard_classify_system",
        "prompt_guard_block_reply",
    ):
        if needle not in text:
            errors.append(f"[{constraint_id}] prompt.yaml 缺少 {needle}")
    return errors


def validate_trust_boundary_module(constraint_id: str = "agent.C9") -> list[str]:
    """trust_boundary / prompt_guard 模块存在且含关键 API"""
    errors: list[str] = []
    tb = PROJECT_ROOT / "agent" / "trust_boundary.py"
    pg = PROJECT_ROOT / "agent" / "prompt_guard.py"
    if not tb.is_file():
        errors.append(f"[{constraint_id}] 缺少 agent/trust_boundary.py")
    if not pg.is_file():
        errors.append(f"[{constraint_id}] 缺少 agent/prompt_guard.py")
        return errors
    pg_text = pg.read_text(encoding="utf-8")
    for fn in ("guard_inbound_message", "guard_outbound_reply", "scan_injection_risk"):
        if f"def {fn}" not in pg_text:
            errors.append(f"[{constraint_id}] prompt_guard.py 缺少 {fn}")
    tb_text = tb.read_text(encoding="utf-8")
    for fn in ("wrap_untrusted_evidence", "wrap_user_query", "has_untrusted_fencing"):
        if f"def {fn}" not in tb_text:
            errors.append(f"[{constraint_id}] trust_boundary.py 缺少 {fn}")
    return errors


def validate_agentic_search_fencing(constraint_id: str = "agent.C9") -> list[str]:
    """agentic_search 工具输出须经 _finalize_tool_output 包裹"""
    path = PROJECT_ROOT / "agent" / "agentic_search.py"
    text = path.read_text(encoding="utf-8")
    if "_finalize_tool_output" not in text:
        return [f"[{constraint_id}] agentic_search.py 缺少 _finalize_tool_output"]
    if "wrap_evidence_tool_output" not in text:
        return [f"[{constraint_id}] agentic_search.py 未引用 wrap_evidence_tool_output"]
    return []


def validate_prompt_inject_suite(constraint_id: str = "agent.C9") -> list[str]:
    """prompt_inject 用例表存在且不少于 20 条"""
    path = PROJECT_ROOT / "tests" / "agent_integration_cases.py"
    text = path.read_text(encoding="utf-8")
    if "PROMPT_INJECT_CASES" not in text:
        return [f"[{constraint_id}] 缺少 PROMPT_INJECT_CASES"]
    m = re.search(r"PROMPT_INJECT_CASES\s*=\s*_build\(", text)
    if not m:
        return [f"[{constraint_id}] PROMPT_INJECT_CASES 定义异常"]
    # 运行时计数
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location("agent_cases_c9", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["agent_cases_c9"] = mod
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    count = len(getattr(mod, "PROMPT_INJECT_CASES", []))
    if count < 20:
        return [f"[{constraint_id}] prompt_inject 用例仅 {count} 条，须 >= 20"]
    return []
