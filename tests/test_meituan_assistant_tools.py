# -*- coding: utf-8 -*-
"""美团助手 nanobot 工具层单元测试"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = PROJECT_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

import tools as tools_mod  # noqa: E402


class TestOperationsToolSchemas:
    def test_tool_names(self):
        tools = tools_mod.build_operations_tools()
        assert [t.name for t in tools] == [
            "agentic_search",
            "search_native_rag",
            "query_operations_db",
        ]

    def test_schema_has_question_param(self):
        for tool in tools_mod.build_operations_tools():
            schema = tool.to_schema()
            params = schema["function"]["parameters"]
            assert "question" in params["properties"]
            assert "query" in params["properties"]

    def test_normalize_accepts_query_alias(self):
        tool = tools_mod.AgenticSearchTool()
        with patch("agentic_search.agentic_search", return_value=("", "ok", MagicMock())) as mocked:
            asyncio.run(tool.execute(query="5月份订单数"))
        mocked.assert_called_once_with("5月份订单数")


class TestOperationsToolExecute:
    def test_agentic_search_empty_question(self):
        tool = tools_mod.AgenticSearchTool()
        with pytest.raises(ValueError, match="问题不能为空"):
            asyncio.run(tool.execute(question="  "))

    def test_agentic_search_calls_backend(self):
        tool = tools_mod.AgenticSearchTool()
        with patch("agentic_search.agentic_search", return_value=("", "trace-out", MagicMock())) as mocked:
            out = asyncio.run(tool.execute(question="4月销售额"))
        mocked.assert_called_once_with("4月销售额")
        assert out == "trace-out"

    def test_search_native_rag_no_results(self):
        tool = tools_mod.SearchNativeRagTool()
        rag = MagicMock()
        rag.search.return_value = []
        with patch.object(tools_mod, "get_rag_qa_module", return_value=rag):
            out = asyncio.run(tool.execute(question="SKU TJ13204"))
        assert "未检索到" in out

    def test_query_operations_db_wraps_output(self):
        tool = tools_mod.QueryOperationsDbTool()
        sql_vanna = MagicMock()
        sql_vanna.query_database.return_value = "查询结果:\n| a |\n| 1 |"
        with patch.object(tools_mod, "get_sql_vanna_module", return_value=sql_vanna), patch.object(
            tools_mod, "get_vanna_instance", return_value=MagicMock()
        ):
            out = asyncio.run(tool.execute(question="统计订单数"))
        assert out.startswith("===订单库查询结果===")
        assert "查询结果" in out


class TestNanobotConfigBridge:
    def test_build_nanobot_config_dict_structure(self):
        from nanobot_config import build_nanobot_config_dict

        cfg = build_nanobot_config_dict()
        assert "providers" in cfg
        assert "modelPresets" in cfg
        assert cfg["modelPresets"]["primary"]["model"] == "qwen3.7-plus"
        assert cfg["agents"]["defaults"]["dream"]["enabled"] is True
        assert "channels" in cfg
        dt = cfg["channels"]["dingtalk"]
        assert dt["enabled"] is True
        assert dt["clientId"]
        assert dt["allowFrom"]
        amap = cfg["tools"]["mcpServers"]["amap-maps"]
        assert amap["command"] == "npx"
        assert "@amap/amap-maps-mcp-server" in amap["args"]
        assert amap["env"]["AMAP_MAPS_API_KEY"]

    def test_build_system_prompt_contains_routing(self):
        from nanobot_config import build_system_prompt

        text = build_system_prompt()
        assert "agentic_search" in text
        assert "禁止" in text
        assert "COT 推理协议" in text
        assert "Step 1" in text
