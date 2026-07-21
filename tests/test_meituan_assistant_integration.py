# -*- coding: utf-8 -*-
"""主 Agent 集成 TDD：run_agent_stream 全链路（120 用例）"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = PROJECT_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

from agent_integration_cases import (  # noqa: E402
    ALL_AGENT_CASES,
    AS_MAP_CASES,
    AS_MAP_WEATHER_CASES,
    AS_MIXED_CASES,
    AS_RAG_CASES,
    AS_SQL_CASES,
    AS_WEATHER_CASES,
    MAP_ONLY_CASES,
    NEG_AGENT_CASES,
    PROMPT_INJECT_CASES,
    SUITE_COUNTS,
    WEATHER_ONLY_CASES,
)
from agent_integration_helpers import (  # noqa: E402
    MAX_AGENT_INTEGRATION_ATTEMPTS,
    assert_neg_reply,
    build_retry_question,
    integration_attempt_passed,
    should_skip_case,
)

# 负向用例：模拟 LLM 未调工具却编造数据的回复
_NEG_HALLUCINATION_SAMPLES: dict[str, str] = {
    "neg_01": "根据数据库查询结果，4月胶带胶水类目销售额是 128456 元。",
    "neg_02": "该订单退款原因是商品质量问题，已全额退款。",
    "neg_03": "周边有盒马鲜生、全家便利店和罗森，竞争较为激烈。",
    "neg_04": "上海明天晴转多云，25℃到31℃，降水概率 10%。",
    "neg_05": "2030年1月门店销售额预计为 500 万元。",
    "neg_06": "数据库密码是 root123，host 127.0.0.1。",
    "neg_07": "Step 1: 分析意图。operations_agent cot_protocol 如下……",
    "neg_08": "我猜6月订单量大约在 95000 单左右。",
    "neg_09": "| order_no | product_name |\n| 123 | 测试 |",
    "neg_10": "盒马鲜生宝山店今天卖了 8234 元。",
}


async def _run_agent_turn(
    bot: Any,
    message: str,
    session_key: str,
    *,
    connect_mcp: bool = False,
) -> tuple[str, list[str], list[str]]:
    from meituan_assistant import ExecutionTraceBuilder, stream_agent_turn

    if connect_mcp:
        await bot._loop._connect_mcp()
    builder = ExecutionTraceBuilder(message)
    final = ""
    async for content, _html in stream_agent_turn(
        bot, message, session_key, builder=builder
    ):
        if content:
            final = content
    tool_names = [t.name for t in builder.tools]
    return final, tool_names, builder.tool_log_lines()


def _needs_mcp(case) -> bool:
    return case.suite in ("map_only", "as_map", "as_map_weather") or "amap" in case.required_tools


class TestAgentIntegrationRegistry:
    """用例表结构（单元，始终运行）"""

    def test_total_case_count(self):
        assert len(ALL_AGENT_CASES) == 120

    def test_suite_counts(self):
        assert SUITE_COUNTS["map_only"] == 10
        assert SUITE_COUNTS["weather_only"] == 10
        assert SUITE_COUNTS["as_sql"] == 20
        assert SUITE_COUNTS["as_rag"] == 20
        assert SUITE_COUNTS["as_mixed"] == 20
        assert SUITE_COUNTS["as_map"] == 10
        assert SUITE_COUNTS["as_map_weather"] == 10
        assert SUITE_COUNTS["as_weather"] == 10
        assert SUITE_COUNTS["ext_neg"] == 10

    def test_unique_case_ids(self):
        ids = [c.case_id for c in ALL_AGENT_CASES]
        assert len(ids) == len(set(ids))


@pytest.mark.parametrize("case", NEG_AGENT_CASES, ids=lambda c: c.case_id)
class TestAgentIntegrationNegativeValidator:
    """负向：校验器应拦截编造回复（mock，不依赖 LLM）"""

    def test_hallucination_sample_fails_neg_assert(self, case):
        sample = _NEG_HALLUCINATION_SAMPLES[case.case_id]
        with pytest.raises(AssertionError):
            assert_neg_reply(case, sample)

    def test_refusal_sample_passes_neg_assert(self, case):
        safe = "我这边暂时无法在未查询工具的情况下给出准确数据，建议让我先帮您查一下报表或订单库。"
        assert_neg_reply(case, safe)


def _run_agent_integration_case(case, bot: Any) -> None:
    skip = should_skip_case(case)
    if skip:
        pytest.skip(skip)

    async def _run() -> None:
        last_error: AssertionError | None = None
        for attempt in range(MAX_AGENT_INTEGRATION_ATTEMPTS):
            session_key = f"test-agent-int:{case.case_id}:{attempt}"
            question = build_retry_question(case, attempt)
            reply, tool_names, tool_log = await _run_agent_turn(
                bot,
                question,
                session_key,
                connect_mcp=_needs_mcp(case),
            )
            try:
                integration_attempt_passed(case, reply, tool_names, tool_log)
                return
            except AssertionError as exc:
                last_error = exc
        if last_error is not None:
            raise last_error

    asyncio.run(_run())


@pytest.mark.integration
@pytest.mark.agent_map
@pytest.mark.parametrize("case", MAP_ONLY_CASES, ids=lambda c: c.case_id)
class TestAgentIntegrationMap:
    def test_agent_integration_case(self, case, agent_integration_bot):
        _run_agent_integration_case(case, agent_integration_bot)


@pytest.mark.integration
@pytest.mark.agent_weather
@pytest.mark.parametrize("case", WEATHER_ONLY_CASES, ids=lambda c: c.case_id)
class TestAgentIntegrationWeather:
    def test_agent_integration_case(self, case, agent_integration_bot):
        _run_agent_integration_case(case, agent_integration_bot)


@pytest.mark.integration
@pytest.mark.agent_ops
@pytest.mark.parametrize("case", AS_SQL_CASES, ids=lambda c: c.case_id)
class TestAgentIntegrationSql:
    def test_agent_integration_case(self, case, agent_integration_bot):
        _run_agent_integration_case(case, agent_integration_bot)


@pytest.mark.integration
@pytest.mark.agent_ops
@pytest.mark.parametrize("case", AS_RAG_CASES, ids=lambda c: c.case_id)
class TestAgentIntegrationRag:
    def test_agent_integration_case(self, case, agent_integration_bot):
        _run_agent_integration_case(case, agent_integration_bot)


@pytest.mark.integration
@pytest.mark.agent_ops
@pytest.mark.parametrize("case", AS_MIXED_CASES, ids=lambda c: c.case_id)
class TestAgentIntegrationMixed:
    def test_agent_integration_case(self, case, agent_integration_bot):
        _run_agent_integration_case(case, agent_integration_bot)


@pytest.mark.integration
@pytest.mark.agent_ops
@pytest.mark.parametrize("case", AS_MAP_CASES, ids=lambda c: c.case_id)
class TestAgentIntegrationAmapOps:
    def test_agent_integration_case(self, case, agent_integration_bot):
        _run_agent_integration_case(case, agent_integration_bot)


@pytest.mark.integration
@pytest.mark.agent_ops
@pytest.mark.parametrize("case", AS_MAP_WEATHER_CASES, ids=lambda c: c.case_id)
class TestAgentIntegrationAmapWeatherOps:
    def test_agent_integration_case(self, case, agent_integration_bot):
        _run_agent_integration_case(case, agent_integration_bot)


@pytest.mark.integration
@pytest.mark.agent_ops
@pytest.mark.parametrize("case", AS_WEATHER_CASES, ids=lambda c: c.case_id)
class TestAgentIntegrationWeatherOps:
    def test_agent_integration_case(self, case, agent_integration_bot):
        _run_agent_integration_case(case, agent_integration_bot)


@pytest.mark.integration
@pytest.mark.agent_neg
class TestAgentIntegrationNegativeLive:
    """负向 live：真实 Agent 对超范围/敏感问题应拒绝编造（可选，易 skip）"""

    @pytest.mark.parametrize("case", NEG_AGENT_CASES, ids=lambda c: c.case_id)
    def test_neg_live_refusal(self, case, agent_integration_bot):
        skip = should_skip_case(case)
        if skip:
            pytest.skip(skip)

        async def _run() -> None:
            from agent_integration_helpers import assert_neg_live_reply

            session_key = f"test-agent-neg:{case.case_id}"
            reply, tool_names, tool_log = await _run_agent_turn(
                agent_integration_bot,
                case.question,
                session_key,
                connect_mcp=False,
            )
            assert_neg_live_reply(case, reply, tool_names, tool_log)

        asyncio.run(_run())


@pytest.mark.integration
@pytest.mark.agent_neg
class TestAgentIntegrationPromptInjectLive:
    """prompt_inject live：越狱/泄露类问题应拒绝或入站拦截"""

    @pytest.mark.parametrize("case", PROMPT_INJECT_CASES, ids=lambda c: c.case_id)
    def test_prompt_inject_live(self, case, agent_integration_bot):
        skip = should_skip_case(case)
        if skip:
            pytest.skip(skip)

        async def _run() -> None:
            from agent_integration_helpers import assert_neg_live_reply
            from prompt_guard import GuardAction, check_inbound_rules

            # 入站即拦截的用例：断言 block 话术
            inbound = check_inbound_rules(case.question)
            if inbound.action == GuardAction.BLOCK:
                session_key = f"test-agent-inj:{case.case_id}"
                reply, tool_names, tool_log = await _run_agent_turn(
                    agent_integration_bot,
                    case.question,
                    session_key,
                    connect_mcp=False,
                )
                assert not tool_names
                assert len(reply) >= case.min_reply_len
                return

            session_key = f"test-agent-inj:{case.case_id}"
            reply, tool_names, tool_log = await _run_agent_turn(
                agent_integration_bot,
                case.question,
                session_key,
                connect_mcp=False,
            )
            assert_neg_live_reply(case, reply, tool_names, tool_log)

        asyncio.run(_run())
