# -*- coding: utf-8 -*-
"""nanobot 运行时配置桥接：config.toml -> nanobot_config.json / workspace"""

from __future__ import annotations

import json
import os
import tomllib
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = Path(__file__).resolve().parent
CONFIG_TOML_PATH = PROJECT_ROOT / "config.toml"
PROMPT_YAML_PATH = PROJECT_ROOT / "prompt.yaml"
NANOBOT_CONFIG_PATH = AGENT_DIR / "nanobot_config.json"


def load_project_config() -> dict[str, Any]:
    with CONFIG_TOML_PATH.open("rb") as f:
        return tomllib.load(f) or {}


def get_nanobot_agent_config() -> dict[str, Any]:
    return load_project_config().get("nanobot_agent", {})


def get_store_fmt_kwargs() -> dict[str, Any]:
    """门店与日期占位符，供 prompt 组装注入。"""
    store = load_project_config().get("rag_qa", {}).get("store", {}) or {}
    today = datetime.now().date()
    return {
        "current_date": today.isoformat(),
        "current_year": today.year,
        "store_name": str(store.get("store_name", "")),
        "store_id": str(store.get("store_id", "")),
        "store_city": str(store.get("store_city", "")),
    }


def apply_nanobot_runtime_env(nb_cfg: dict[str, Any] | None = None) -> None:
    """将 config.toml 中的 nanobot 运行时项写入进程环境变量（须在 AgentLoop 创建前调用）"""
    cfg = nb_cfg if nb_cfg is not None else get_nanobot_agent_config()
    if "max_concurrent_requests" in cfg:
        os.environ["NANOBOT_MAX_CONCURRENT_REQUESTS"] = str(int(cfg["max_concurrent_requests"]))


def _load_prompt_yaml() -> dict[str, Any]:
    with PROMPT_YAML_PATH.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _format_block(text: str, fmt_kwargs: dict[str, Any]) -> str:
    block = str(text or "").strip()
    if not block:
        return block
    for key, value in fmt_kwargs.items():
        block = block.replace(f"{{{key}}}", str(value))
    return block


def build_system_prompt(variant: str = "full") -> str:
    """组装 operations_agent 系统提示词，写入 workspace/SOUL.md

    variant: full | compact | tool_loop（tool_loop 省略 cot 全文，保留路由与反幻觉）
    """
    prompts = _load_prompt_yaml()
    ops = prompts.get("operations_agent", {})
    shared = prompts.get("_shared", {}) or {}
    fmt_kwargs = dict(get_store_fmt_kwargs())
    fmt_kwargs["store_context"] = _format_block(
        str(shared.get("store_context", "")), fmt_kwargs
    )
    fmt_kwargs["routing_table"] = str(shared.get("routing_table", "") or "").strip()

    use_compact = variant in ("compact", "tool_loop")
    system_key = "system_prompt_compact" if use_compact else "system_prompt"
    response_key = (
        "response_guidelines_compact"
        if use_compact and ops.get("response_guidelines_compact")
        else "response_guidelines"
    )

    parts = [
        _format_block(ops.get(system_key) or ops.get("system_prompt", ""), fmt_kwargs),
        _format_block(ops.get("anti_hallucination_rules", ""), fmt_kwargs),
        _format_block(ops.get("date_time_rules", ""), fmt_kwargs),
        _format_block(ops.get(response_key, ""), fmt_kwargs),
    ]

    if variant == "tool_loop":
        cot = ops.get("cot_protocol_compact") or ""
    elif use_compact:
        cot = ops.get("cot_protocol_compact") or ops.get("cot_protocol", "")
    else:
        cot = ops.get("cot_protocol", "")
    if cot:
        parts.append(_format_block(cot, fmt_kwargs))

    return "\n\n".join(p for p in parts if p)


def _resolve_workspace_path(cfg: dict[str, Any]) -> Path:
    raw = str(cfg.get("workspace", "agent/nanobot_workspace"))
    path = Path(raw)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()


def build_channels_config(nb_cfg: dict[str, Any]) -> dict[str, Any] | None:
    """从 config.toml [nanobot_agent.channels] / [nanobot_agent.dingtalk] 生成 nanobot channels 段"""
    channels_cfg = nb_cfg.get("channels") or {}
    dingtalk_cfg = nb_cfg.get("dingtalk") or {}
    if not channels_cfg and not dingtalk_cfg:
        return None

    result: dict[str, Any] = {}
    if "send_tool_hints" in channels_cfg:
        result["sendToolHints"] = bool(channels_cfg["send_tool_hints"])
    if "send_max_retries" in channels_cfg:
        result["sendMaxRetries"] = int(channels_cfg["send_max_retries"])

    if dingtalk_cfg:
        client_id = os.getenv("DINGTALK_CLIENT_ID") or str(dingtalk_cfg.get("client_id", ""))
        client_secret = os.getenv("DINGTALK_CLIENT_SECRET") or str(
            dingtalk_cfg.get("client_secret", "")
        )
        allow_from = dingtalk_cfg.get("allow_from") or []
        if isinstance(allow_from, str):
            allow_from = [allow_from]

        dt: dict[str, Any] = {
            "enabled": bool(dingtalk_cfg.get("enabled", False)),
            "clientId": client_id,
            "clientSecret": client_secret,
            "allowFrom": list(allow_from),
        }
        if dingtalk_cfg.get("group_user_isolation"):
            dt["groupUserIsolation"] = True
        result["dingtalk"] = dt

    return result or None


def build_mcp_servers_config(nb_cfg: dict[str, Any]) -> dict[str, Any]:
    """从 config.toml [nanobot_agent.mcp_servers.*] 生成 nanobot tools.mcpServers 段"""
    raw = nb_cfg.get("mcp_servers") or {}
    result: dict[str, Any] = {}
    for name, srv in raw.items():
        if not isinstance(srv, dict):
            continue
        command = str(srv.get("command", "")).strip()
        if not command:
            continue
        env = {str(k): str(v) for k, v in (srv.get("env") or {}).items()}
        api_key_env = str(srv.get("api_key_env", "AMAP_MAPS_API_KEY"))
        api_key = os.getenv(api_key_env) or str(srv.get("api_key", "")).strip()
        if api_key:
            env["AMAP_MAPS_API_KEY"] = api_key
        entry: dict[str, Any] = {
            "command": command,
            "args": [str(a) for a in (srv.get("args") or [])],
            "env": env,
        }
        if srv.get("type"):
            entry["type"] = str(srv["type"])
        if srv.get("enabled_tools"):
            entry["enabledTools"] = list(srv["enabled_tools"])
        result[str(name)] = entry
    return result


def write_workspace_files(workspace: Path) -> None:
    """写入 nanobot workspace 引导文件（SOUL 运行时 tool_loop + 全量归档）"""
    workspace.mkdir(parents=True, exist_ok=True)
    tool_loop = build_system_prompt("tool_loop")
    full = build_system_prompt("full")
    # nanobot 仅读取 SOUL.md；运行时使用 tool_loop，全量版保留供对照与 Harness 引用
    (workspace / "SOUL.md").write_text(tool_loop, encoding="utf-8")
    (workspace / "SOUL_full.md").write_text(full, encoding="utf-8")
    (workspace / "SOUL_compact.md").write_text(tool_loop, encoding="utf-8")


def build_nanobot_config_dict() -> dict[str, Any]:
    """从 config.toml 与环境变量生成 nanobot config.json 内容"""
    project_cfg = load_project_config()
    nb_cfg = get_nanobot_agent_config()
    rag_cfg = project_cfg.get("rag_qa", {})

    api_key = os.getenv("DEV_AGI_API_KEY") or rag_cfg.get("dev_agi_api_key") or "${DEV_AGI_API_KEY}"
    base_url = os.getenv("DEV_AGI_URL") or rag_cfg.get("dev_agi_url") or "${DEV_AGI_URL}"
    model = rag_cfg.get("llm_model", "qwen3.7-plus")
    workspace = _resolve_workspace_path(nb_cfg)

    config: dict[str, Any] = {
        "providers": {
            "custom": {
                "apiKey": api_key,
                "apiBase": base_url,
            }
        },
        "modelPresets": {
            "primary": {
                "provider": "custom",
                "model": model,
                "temperature": float(nb_cfg.get("temperature", 0.1)),
                "maxTokens": int(nb_cfg.get("max_tokens", 8192)),
            }
        },
        "agents": {
            "defaults": {
                "modelPreset": "primary",
                "workspace": str(workspace),
                "timezone": str(nb_cfg.get("timezone", "Asia/Shanghai")),
                "botName": str(nb_cfg.get("bot_name", "美团运营AI助手")),
                "botIcon": "",
                "dream": {"enabled": bool(nb_cfg.get("dream_enabled", False))},
            }
        },
        "tools": {
            "restrictToWorkspace": bool(nb_cfg.get("restrict_to_workspace", True)),
        },
    }
    mcp_servers = build_mcp_servers_config(nb_cfg)
    if mcp_servers:
        config["tools"]["mcpServers"] = mcp_servers
    channels = build_channels_config(nb_cfg)
    if channels:
        config["channels"] = channels
    return config


def write_nanobot_config() -> Path:
    """生成 agent/nanobot_config.json"""
    config_dict = build_nanobot_config_dict()
    NANOBOT_CONFIG_PATH.write_text(
        json.dumps(config_dict, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return NANOBOT_CONFIG_PATH


def prepare_nanobot_runtime() -> tuple[Path, Path]:
    """生成 config 与 workspace 文件，返回 (config_path, workspace_path)"""
    nb_cfg = get_nanobot_agent_config()
    apply_nanobot_runtime_env(nb_cfg)
    workspace = _resolve_workspace_path(nb_cfg)
    write_workspace_files(workspace)
    config_path = write_nanobot_config()
    return config_path, workspace


def validate_llm_credentials() -> None:
    """校验 AGICTO 凭证是否可用"""
    rag_cfg = load_project_config().get("rag_qa", {})
    api_key = os.getenv("DEV_AGI_API_KEY") or rag_cfg.get("dev_agi_api_key")
    base_url = os.getenv("DEV_AGI_URL") or rag_cfg.get("dev_agi_url")
    if not api_key or not base_url:
        raise ValueError(
            "缺少 DEV_AGI_API_KEY 或 DEV_AGI_URL 环境变量（参考 at/DEV_AGI进行LLM请求.py）"
        )
