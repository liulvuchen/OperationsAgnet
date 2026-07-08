# -*- coding: utf-8 -*-
"""高德地图 MCP 连通性与上海一日游攻略 smoke test"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = PROJECT_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

TRAVEL_PROMPT = None  # 延迟加载，与 agent_integration_cases map_03 对齐


def _travel_prompt() -> str:
    global TRAVEL_PROMPT
    if TRAVEL_PROMPT is None:
        tests_dir = Path(__file__).resolve().parent
        if str(tests_dir) not in sys.path:
            sys.path.insert(0, str(tests_dir))
        from agent_integration_cases import MAP_03_QUESTION

        TRAVEL_PROMPT = MAP_03_QUESTION
    return TRAVEL_PROMPT


async def _run_amap_mcp_smoke(bot) -> None:
    from meituan_assistant import run_agent_stream

    await bot._loop._connect_mcp()
    names = sorted(bot._loop.tools.tool_names)
    amap_tools = [n for n in names if "amap" in n.lower() or "maps_" in n.lower()]
    print(f"MCP 已连接，高德相关工具 {len(amap_tools)} 个:")
    for name in amap_tools:
        print(f"  - {name}")
    if not amap_tools:
        pytest.fail("未发现高德 MCP 工具，请检查 config.toml 与 npx 环境")

    print("\n正在生成上海一日游攻略...\n")
    reply, tool_log = await run_agent_stream(
        bot,
        _travel_prompt(),
        session_key="test-amap-mcp",
        print_text=True,
    )
    print("\n--- 工具调用 ---")
    for line in tool_log:
        print(line)
    if not reply.strip():
        pytest.fail("模型未返回内容")
    print("\n测试完成。")


@pytest.mark.integration
def test_amap_mcp_shanghai_travel_guide(agent_integration_bot):
    """高德 MCP 连通 + 上海一日游攻略全链路 smoke test"""
    asyncio.run(_run_amap_mcp_smoke(agent_integration_bot))


if __name__ == "__main__":
    async def _main() -> None:
        from meituan_assistant import create_nanobot

        bot = create_nanobot()
        try:
            await _run_amap_mcp_smoke(bot)
        finally:
            await bot.aclose()

    asyncio.run(_main())
