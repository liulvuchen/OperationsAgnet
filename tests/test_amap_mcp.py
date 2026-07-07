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

TRAVEL_PROMPT = """请使用高德地图 MCP 工具，帮我制定一份上海一日游攻略。要求：
1. 包含外滩、豫园、南京路步行街等经典景点
2. 查询各景点 POI 信息并给出合理的游览顺序
3. 给出景点间交通方式建议（可步行/地铁/公交）
4. 推荐午餐和晚餐区域
请基于 MCP 工具返回的真实 POI 与路线数据回答，不要编造地址。"""


async def _run_amap_mcp_smoke() -> None:
    from meituan_assistant import create_nanobot, run_agent_stream

    bot = create_nanobot()
    try:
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
            TRAVEL_PROMPT,
            session_key="test-amap-mcp",
            print_text=True,
        )
        print("\n--- 工具调用 ---")
        for line in tool_log:
            print(line)
        if not reply.strip():
            pytest.fail("模型未返回内容")
        print("\n测试完成。")
    finally:
        await bot.aclose()


@pytest.mark.integration
def test_amap_mcp_shanghai_travel_guide():
    """高德 MCP 连通 + 上海一日游攻略全链路 smoke test"""
    asyncio.run(_run_amap_mcp_smoke())


if __name__ == "__main__":
    asyncio.run(_run_amap_mcp_smoke())
