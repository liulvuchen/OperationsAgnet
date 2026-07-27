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

from project_paths import CONFIG_TOML_PATH, PROMPT_YAML_PATH

PROJECT_ROOT = Path(__file__).resolve().parent.parent

PROFILE_MAIN_TURN1 = "main_agent_turn1"
PROFILE_MAIN_TOOL_LOOP = "main_agent_tool_loop"
PROFILE_MAIN_DINGTALK_GROUP = "main_agent_dingtalk_group"
PROFILE_CLASSIFY = "agentic_classify"
PROFILE_REWRITE = "agentic_rewrite"
PROFILE_RAG = "rag_answer"
PROFILE_SQL = "sql_generate"
PROFILE_SQL_REFINE = "sql_refine"

PROFILE_GUARD = "guard_classify"
PROFILE_INTENT_CONTEXT = "intent_context_classify"
PROFILE_WEATHER_POLISH = "weather_polish"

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
    PROFILE_MAIN_TOOL_LOOP: ["agentic_search", "反幻觉", "温暖事务风", "工具路由", "<table>"],
    PROFILE_MAIN_TURN1: ["agentic_search", "反幻觉", "温暖事务风", "内部 COT", "防注入", "untrusted", "<table>"],
    PROFILE_MAIN_DINGTALK_GROUP: ["agentic_search", "反幻觉", "温暖事务风", "工具路由", "<table>"],
    PROFILE_GUARD: ["allow", "block", "sanitize", "leak"],
    PROFILE_INTENT_CONTEXT: ["continue", "new", "intent", "confidence"],
    PROFILE_WEATHER_POLISH: ["温暖事务风", "天气"],
}


def is_dingtalk_group_session(session_key: str | None) -> bool:
    """钉钉群聊会话键（用于更强上下文裁剪）"""
    key = str(session_key or "").lower()
    return "dingtalk" in key and "group" in key


def resolve_main_agent_profile(iteration: int, *, session_key: str | None = None) -> str:
    """主 Agent 按迭代轮次与会话类型选择压缩 profile。"""
    if is_dingtalk_group_session(session_key):
        return PROFILE_MAIN_DINGTALK_GROUP
    return PROFILE_MAIN_TURN1 if iteration <= 0 else PROFILE_MAIN_TOOL_LOOP


def _load_project_config() -> dict[str, Any]:
    if not CONFIG_TOML_PATH.is_file():
        return {}
    with CONFIG_TOML_PATH.open("rb") as f:
        return tomllib.load(f) or {}


def get_main_agent_turn1_model() -> str:
    """主 Agent 首轮规划模型（rag_qa.llm_model）"""
    rag = _load_project_config().get("rag_qa", {}) or {}
    model = str(rag.get("llm_model", "qwen3.7-plus")).strip()
    return model or "qwen3.7-plus"


def get_main_agent_tool_loop_model() -> str:
    """主 Agent 工具循环成文模型（rag_qa.main_agent_tool_loop_model）"""
    rag = _load_project_config().get("rag_qa", {}) or {}
    model = str(rag.get("main_agent_tool_loop_model", "qwen3.5-35b-a3b")).strip()
    return model or "qwen3.5-35b-a3b"


def resolve_main_agent_model(profile: str) -> str:
    """按主 Agent profile 选择模型：turn1=plus，tool_loop=flash"""
    if profile == PROFILE_MAIN_TOOL_LOOP:
        return get_main_agent_tool_loop_model()
    return get_main_agent_turn1_model()


def apply_prompt_runtime_to_runner() -> None:
    """Patch nanobot AgentRunner._request_model：压缩 prompt，并按轮次切换模型。"""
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
        iteration = int(getattr(context, "iteration", 0) or 0)
        session_key = getattr(context, "session_key", None)
        profile = resolve_main_agent_profile(iteration, session_key=session_key)
        compressed = compress_messages(list(messages), profile)
        # 群聊工具轮仍用 tool_loop 模型；首轮非群聊用 turn1
        model_profile = (
            PROFILE_MAIN_TOOL_LOOP
            if profile == PROFILE_MAIN_DINGTALK_GROUP and iteration > 0
            else (PROFILE_MAIN_TURN1 if iteration <= 0 else PROFILE_MAIN_TOOL_LOOP)
        )
        model = resolve_main_agent_model(model_profile)
        from nanobot_config import pipeline_trace

        pipeline_trace(
            "agent.llm.request",
            profile=profile,
            model=model,
            iteration=iteration,
            session_key=session_key,
            msg_count=len(compressed),
        )
        # 按轮次临时切换模型（turn1=plus，tool_loop=flash）
        original_model = getattr(spec, "model", None)
        try:
            if original_model is not None:
                spec.model = model
            return await original_request_model(self, spec, compressed, hook, context)
        finally:
            if original_model is not None:
                spec.model = original_model

    AgentRunner._request_model = _request_model_with_prompt_compress  # type: ignore[method-assign]
    AgentRunner._prompt_runtime_patched = True


def _load_runtime_config() -> dict[str, Any]:
    return (_load_project_config().get("prompt_runtime", {}) or {})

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


def _max_tool_chars_for_profile(profile: str) -> int | None:
    raw = _load_runtime_config().get("max_tool_chars") or {}
    if not isinstance(raw, dict):
        return None
    value = raw.get(profile) or raw.get("default")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _truncate_tool_content(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    import hashlib

    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    head = text[: max_chars // 2].rstrip()
    tail = text[-(max_chars // 2) :].lstrip()
    return f"{head}\n...[tool_truncated len={len(text)} sha256={digest}]...\n{tail}"


def compress_messages(messages: list[dict[str, Any]], profile: str) -> list[dict[str, Any]]:
    """压缩 messages：system 去空行截断；tool 大块截断"""
    if not is_enabled():
        return messages
    result: list[dict[str, Any]] = []
    tool_limit = _max_tool_chars_for_profile(profile)
    for msg in messages:
        item = dict(msg)
        content = item.get("content")
        role = item.get("role")
        if role == "system" and isinstance(content, str):
            item["content"] = compress_system_text(content, profile)
        elif role == "tool" and isinstance(content, str) and tool_limit and tool_limit > 0:
            if len(content) > tool_limit:
                item["content"] = _truncate_tool_content(content, tool_limit)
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


def iter_prompt_yaml_blocks(data: dict[str, Any] | None = None) -> list[tuple[str, str]]:
    """遍历 prompt.yaml 叶节点字符串，返回 (dotted_path, text)。"""
    root = data if data is not None else load_prompts()
    out: list[tuple[str, str]] = []

    def _walk(node: Any, prefix: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                path = f"{prefix}.{key}" if prefix else str(key)
                _walk(value, path)
            return
        if isinstance(node, str):
            text = node.strip()
            if text:
                out.append((prefix, text))

    if isinstance(root, dict):
        _walk(root, "")
    return out


def _int_map_config(section: str) -> dict[str, int]:
    raw = _load_runtime_config().get(section) or {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for key, value in raw.items():
        try:
            out[str(key)] = int(value)
        except (TypeError, ValueError):
            continue
    return out


def check_prompt_block_sizes(data: dict[str, Any] | None = None) -> list[str]:
    """校验单条 prompt 体积：须精简且足以表达意图（上限 + 关键下限）。

    上限：config.toml → [prompt_runtime.max_prompt_block_chars]
    下限：config.toml → [prompt_runtime.min_prompt_block_chars]
    不限制 prompt.yaml 总行数。
    """
    max_map = _int_map_config("max_prompt_block_chars")
    min_map = _int_map_config("min_prompt_block_chars")
    default_max = int(max_map.get("default", 1200))
    # 过短叶子仅在显式配置上限时检查
    scan_floor = 40
    violations: list[str] = []

    blocks = {path: text for path, text in iter_prompt_yaml_blocks(data)}
    for path, text in blocks.items():
        n = len(text)
        if path in max_map:
            limit = max_map[path]
        elif n >= scan_floor:
            limit = default_max
        else:
            limit = 0
        if limit > 0 and n > limit:
            violations.append(f"{path}: {n} chars > max {limit}")
        if path in min_map and n < min_map[path]:
            violations.append(
                f"{path}: {n} chars < min {min_map[path]}（过度精简，恐损模型理解）"
            )

    # compact 须短于同名 full（若两者均存在）
    for path, text in blocks.items():
        if not path.endswith("_compact"):
            continue
        full_path = path[: -len("_compact")]
        full = blocks.get(full_path)
        if full and len(text) >= len(full):
            violations.append(
                f"{path}: compact({len(text)}) 未短于 full({len(full)})"
            )
    return violations
