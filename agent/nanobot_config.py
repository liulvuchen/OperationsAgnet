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


def build_system_prompt() -> str:
    """组装 operations_agent 系统提示词，写入 workspace/SOUL.md"""
    with PROMPT_YAML_PATH.open(encoding="utf-8") as f:
        prompts = yaml.safe_load(f) or {}
    ops = prompts.get("operations_agent", {})
    today = datetime.now().date()
    date_rules = ops.get("date_time_rules", "")
    if date_rules and "{" in date_rules:
        date_rules = date_rules.format(
            current_date=today.isoformat(),
            current_year=today.year,
        )
    parts = [
        ops.get("system_prompt", "").strip(),
        ops.get("anti_hallucination_rules", "").strip(),
        date_rules.strip(),
        ops.get("response_guidelines", "").strip(),
    ]
    return "\n\n".join(p for p in parts if p)


def _resolve_workspace_path(cfg: dict[str, Any]) -> Path:
    raw = str(cfg.get("workspace", "agent/nanobot_workspace"))
    path = Path(raw)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()


def write_workspace_files(workspace: Path) -> None:
    """写入 nanobot workspace 引导文件"""
    workspace.mkdir(parents=True, exist_ok=True)
    soul_path = workspace / "SOUL.md"
    soul_path.write_text(build_system_prompt(), encoding="utf-8")


def build_nanobot_config_dict() -> dict[str, Any]:
    """从 config.toml 与环境变量生成 nanobot config.json 内容"""
    project_cfg = load_project_config()
    nb_cfg = get_nanobot_agent_config()
    rag_cfg = project_cfg.get("rag_qa", {})

    api_key = os.getenv("DEV_AGI_API_KEY") or rag_cfg.get("dev_agi_api_key") or "${DEV_AGI_API_KEY}"
    base_url = os.getenv("DEV_AGI_URL") or rag_cfg.get("dev_agi_url") or "${DEV_AGI_URL}"
    model = rag_cfg.get("llm_model", "qwen3.6-plus")
    workspace = _resolve_workspace_path(nb_cfg)

    return {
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
