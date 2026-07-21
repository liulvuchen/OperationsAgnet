# -*- coding: utf-8 -*-
"""TOML 管配置、YAML 管长文本 prompt 的分层校验"""

from __future__ import annotations

import importlib.util
import sys
import tomllib
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_TOML_PATH = PROJECT_ROOT / "config" / "config.toml"
PROMPT_YAML_PATH = PROJECT_ROOT / "config" / "prompt.yaml"
SQL_VANNA_PATH = PROJECT_ROOT / "data" / "sql" / "sql_vanna.py"
RAG_QA_PATH = PROJECT_ROOT / "data" / "rag" / "rag_qa.py"


def _load_module(name: str, file_path: Path):
    spec = importlib.util.spec_from_file_location(name, file_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载模块: {file_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestConfigToml:
    """config.toml 应包含运行时配置，不含长文本 prompt"""

    def test_config_file_exists(self):
        assert CONFIG_TOML_PATH.is_file()

    def test_rag_qa_and_vanna_sql_sections(self):
        with CONFIG_TOML_PATH.open("rb") as f:
            cfg = tomllib.load(f)
        assert "rag_qa" in cfg
        assert cfg["rag_qa"]["default_store_id"] == "29800447"
        assert cfg["rag_qa"]["store"]["store_id"] == "29800447"
        assert "vanna_sql" in cfg
        assert cfg["vanna_sql"]["db_name"] == "operationsdb"

    def test_business_tables_and_samples_in_config(self):
        with CONFIG_TOML_PATH.open("rb") as f:
            cfg = tomllib.load(f)
        tables = cfg["business_tables"]
        assert "order_product_item" in tables
        # 方案 B：样例外置 sql_examples.yaml；toml 可为空占位
        examples_path = PROJECT_ROOT / "config" / "sql_examples.yaml"
        assert examples_path.is_file()
        with examples_path.open(encoding="utf-8") as f:
            examples = yaml.safe_load(f) or {}
        assert len(examples.get("pairs") or []) >= 30
        assert "example_question" in cfg["demo"]


class TestPromptYaml:
    """prompt.yaml 应包含长文本 prompt，不含运行时配置"""

    def test_prompt_file_exists(self):
        assert PROMPT_YAML_PATH.is_file()

    def test_rag_and_sql_prompts_present(self):
        with PROMPT_YAML_PATH.open(encoding="utf-8") as f:
            prompts = yaml.safe_load(f)
        assert "rag_qa" in prompts
        assert "反幻觉约束" in prompts["rag_qa"]["anti_hallucination_rules"]
        assert "sql_system_prompt" in prompts
        assert "operations_agent" in prompts

    def test_config_keys_not_in_prompt(self):
        with PROMPT_YAML_PATH.open(encoding="utf-8") as f:
            prompts = yaml.safe_load(f)
        assert "business_tables" not in prompts
        assert "sample_sql_pairs" not in prompts
        assert "demo" not in prompts


class TestModuleLoaders:
    """各模块应从 config.toml / prompt.yaml 正确读取"""

    def test_sql_vanna_load_config_and_prompts(self):
        sql_vanna = _load_module("sql_vanna_cfg_test", SQL_VANNA_PATH)
        sql_vanna._config_cache = None
        sql_vanna._config_mtime = 0.0
        sql_vanna._prompts_cache = None
        sql_vanna._prompts_mtime = 0.0

        cfg = sql_vanna.load_config()
        prompts = sql_vanna.load_prompts()

        assert cfg["vanna_sql"]["db_user"] == "root"
        assert len(sql_vanna.get_business_tables()) == 4
        assert "SELECT" in sql_vanna.get_sample_sql_pairs()[0][1]
        assert "1902125673135767127" in sql_vanna.get_demo_example_question()
        assert "反幻觉约束" in sql_vanna.build_sql_system_prompt()
        assert "table_documentation" in prompts

    def test_rag_qa_load_config_and_prompts(self):
        rag_qa = _load_module("rag_qa_cfg_test", RAG_QA_PATH)
        rag_qa._config_cache = None
        rag_qa._config_mtime = 0.0
        rag_qa._prompts_cache = None
        rag_qa._prompts_mtime = 0.0

        cfg = rag_qa.load_config()
        assert cfg["rag_qa"]["scan_root"] == "美团"
        assert "反幻觉约束" in rag_qa.build_rag_system_prompt()
