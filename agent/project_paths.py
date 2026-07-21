# -*- coding: utf-8 -*-
"""项目配置路径统一入口：config/ 下的 toml / yaml。"""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
CONFIG_TOML_PATH = CONFIG_DIR / "config.toml"
PROMPT_YAML_PATH = CONFIG_DIR / "prompt.yaml"
INTENT_RULES_PATH = CONFIG_DIR / "intent_rules.yaml"
