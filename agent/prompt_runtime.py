# -*- coding: utf-8 -*-
"""请求时 Prompt 压缩网关：规则化裁剪、按 profile 选块，禁止 LLM 摘要 prompt。"""

from __future__ import annotations

import logging
import re
import tomllib
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_TOML_PATH = PROJECT_ROOT / "config.toml"
PROMPT_YAML_PATH = PROJECT_ROOT / "prompt.yaml"

PROFILE_MAIN_TURN1 = "main_agent_turn1"
PROFILE_MAIN_TOOL_LOOP = "main_agent_tool_loop"
PROFILE_CLASSIFY = "agentic_classify"
PROFILE_REWRITE = "agentic_rewrite"
PROFILE_RAG = "rag_answer"
PROFILE_SQL = "sql_generate"
PROFILE_SQL_REFINE = "sql_refine"

REDLINE_SUBSTRINGS: dict[str, list[str]] = {
    PROFILE_CLASSIFY: ["rag", "sql", "mixed"],
    PROFILE_REWRITE: [
        "intent_hint",
        "rag_query",
        "sql_query",
        "keywords",
        "time_range",
        "entities",
    ],
    PROFILE_RAG: ["反幻觉", "参考片段", "{current_date}"],
    PROFILE_SQL: ["反幻觉", "order_product_item", "SELECT"],
    PROFILE_SQL_REFINE: ["order_product_item", "order_no"],
    PROFILE_MAIN_TOOL_LOOP: ["agentic_search", "反幻觉", "温暖事务风"],
    PROFILE_MAIN_TURN1: ["agentic_search", "反幻觉", "温暖事务风", "内部 COT"],
}


def resolve_main_agent_profile(iteration: int) -> str:
    """主 Agent 按迭代轮次选择压缩 profile。"""
    return PROFILE_MAIN_TURN1 if iteration <= 0 else PROFILE_MAIN_TOOL_LOOP


def apply_prompt_runtime_to_runner() -> None:
    """Patch nanobot AgentRunner._request_model，在 LLM 请求前压缩 system prompt。"""
    from nanobot.agent.runner import AgentRunner

    if getattr(AgentRunner, "_prompt_runtime_patched", False):
        return

    original_request_model = AgentRunner._request_model

    async def _request_model_with_prompt_compress(
        self: Any,
        spec: Any,
        messages: list[dict[str, Any]],
        hook: Any,
        context: Any,
    ) -> Any:
        profile = resolve_main_agent_profile(int(getattr(context, "iteration", 0) or 0))
        compressed = compress_messages(list(messages), profile)
        return await original_request_model(self, spec, compressed, hook, context)

    AgentRunner._request_model = _request_model_with_prompt_compress  # type: ignore[method-assign]
    AgentRunner._prompt_runtime_patched = True


def _load_runtime_config() -> dict[str, Any]:
    if not CONFIG_TOML_PATH.is_file():
        return {}
    with CONFIG_TOML_PATH.open("rb") as f:
        cfg = tomllib.load(f) or {}
    return cfg.get("prompt_runtime", {}) or {}


def is_enabled() -> bool:
    return bool(_load_runtime_config().get("enabled", True))


def _prompt_mtime() -> float:
    return PROMPT_YAML_PATH.stat().st_mtime


@lru_cache(maxsize=4)
def _load_prompts_cached(mtime: float) -> dict[str, Any]:
    with PROMPT_YAML_PATH.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_prompts() -> dict[str, Any]:
    return _load_prompts_cached(_prompt_mtime())


def invalidate_prompt_cache() -> None:
    _load_prompts_cached.cache_clear()


def _normalize_whitespace(text: str) -> str:
    if not text:
        return ""
    lines: list[str] = []
    prev_blank = False
    for line in text.splitlines():
        stripped = line.rstrip()
        if not stripped:
            if not prev_blank:
                lines.append("")
            prev_blank = True
            continue
        prev_blank = False
        lines.append(stripped)
    result = "\n".join(lines).strip()
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result


def _max_chars_for_profile(profile: str) -> int | None:
    raw = _load_runtime_config().get("max_system_chars") or {}
    if not isinstance(raw, dict):
        return None
    value = raw.get(profile)
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _truncate_preserving_redlines(text: str, max_chars: int, redlines: list[str]) -> str:
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    for needle in redlines:
        if needle and needle not in cut and needle in text:
            idx = text.find(needle)
            if idx >= 0:
                start = max(0, idx - 80)
                snippet = text[start : start + max_chars]
                if needle in snippet:
                    return snippet.strip()
    return cut.rstrip() + "\n..."


def compress_system_text(text: str, profile: str) -> str:
    """规则化压缩 system 文本：去多余空行、按 profile 字符上限截断。"""
    if not is_enabled():
        return text
    before = len(text)
    normalized = _normalize_whitespace(text)
    max_chars = _max_chars_for_profile(profile)
    redlines = REDLINE_SUBSTRINGS.get(profile, [])
    if max_chars and max_chars > 0:
        normalized = _truncate_preserving_redlines(normalized, max_chars, redlines)
    after = len(normalized)
    if before != after:
        logger.debug(
            "prompt_runtime profile=%s prompt_chars_before=%d prompt_chars_after=%d",
            profile,
            before,
            after,
        )
    return normalized


def compress_messages(messages: list[dict[str, Any]], profile: str) -> list[dict[str, Any]]:
    """压缩 messages 列表中的 system 角色内容。"""
    if not is_enabled():
        return messages
    result: list[dict[str, Any]] = []
    for msg in messages:
        item = dict(msg)
        content = item.get("content")
        if item.get("role") == "system" and isinstance(content, str):
            item["content"] = compress_system_text(content, profile)
        result.append(item)
    return result


def pick_prompt_block(section: str, key: str, *, compact: bool = False) -> str:
    """从 prompt.yaml 选取 full 或 _compact 姊妹键。"""
    data = load_prompts()
    block = data.get(section) or {}
    if not isinstance(block, dict):
        return ""
    compact_key = f"{key}_compact"
    if compact and compact_key in block and block[compact_key]:
        return str(block[compact_key])
    return str(block.get(key, "") or "")


def assert_redlines(text: str, profile: str) -> list[str]:
    """单测用：检查压缩后是否仍含红线 substring。"""
    missing: list[str] = []
    for needle in REDLINE_SUBSTRINGS.get(profile, []):
        if needle.startswith("{") and needle.endswith("}"):
            continue
        if needle not in text:
            missing.append(needle)
    return missing
