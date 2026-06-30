# -*- coding: utf-8 -*-
"""美团运营 AI 助手：qwen-agent 编排 RAG 知识库 + SQL 订单库"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
import tomllib
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from qwen_agent.agents import Assistant

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = Path(__file__).resolve().parent
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

PROMPT_YAML_PATH = PROJECT_ROOT / "prompt.yaml"
CONFIG_TOML_PATH = PROJECT_ROOT / "config.toml"

# 注册自定义工具（import 触发 @register_tool）
import tools as agent_tools  # noqa: E402

TOOL_NAMES = ["agentic_search", "search_native_rag", "query_operations_db"]

# WebUI 工具调用耗时（毫秒），每次 run 开始时清空
_tool_elapsed_ms: list[float] = []

# 匹配尚未注入耗时的工具调用 summary 行
_TOOL_SUMMARY_PENDING_RE = re.compile(
    r'(<summary>Start calling tool "[^"]+" \.\.\.)(?!\s*\(\d+(?:\.\d+)? ms\))(</summary>)'
)


def load_config() -> dict[str, Any]:
    with CONFIG_TOML_PATH.open("rb") as f:
        return tomllib.load(f) or {}


def build_llm_cfg() -> dict[str, Any]:
    """AGICTO OpenAI 兼容接口配置"""
    cfg = load_config().get("rag_qa", {})
    api_key = os.getenv("DEV_AGI_API_KEY") or cfg.get("dev_agi_api_key")
    base_url = os.getenv("DEV_AGI_URL") or cfg.get("dev_agi_url")
    if not api_key or not base_url:
        raise ValueError(
            "缺少 DEV_AGI_API_KEY 或 DEV_AGI_URL 环境变量（参考 at/DEV_AGI进行LLM请求.py）"
        )
    model = cfg.get("llm_model", "qwen3.6-plus")
    return {
        "model": model,
        "model_type": "oai",
        "model_server": base_url,
        "api_key": api_key,
        "generate_cfg": {"top_p": 0.8},
    }


def build_system_prompt() -> str:
    """组装 operations_agent 系统提示词"""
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


class TimedAssistant(Assistant):
    """记录每次工具调用的耗时，供 WebUI 展示"""

    def run(self, messages, **kwargs):
        _tool_elapsed_ms.clear()
        yield from super().run(messages, **kwargs)

    def _call_tool(self, tool_name: str, tool_args="{}", **kwargs):
        t0 = time.perf_counter()
        try:
            return super()._call_tool(tool_name, tool_args, **kwargs)
        finally:
            _tool_elapsed_ms.append((time.perf_counter() - t0) * 1000)


def _inject_next_tool_elapsed(content: str, elapsed_ms: float) -> tuple[str, bool]:
    """在第一个未标记耗时的 Start calling 行追加耗时（ms）"""
    match = _TOOL_SUMMARY_PENDING_RE.search(content)
    if not match:
        return content, False
    replacement = f'{match.group(1)} ({elapsed_ms:.0f} ms){match.group(2)}'
    return content[: match.start()] + replacement + content[match.end() :], True


def _convert_fncall_to_text_with_tool_timing(messages):
    """在 qwen-agent 默认转换基础上，为已完成的工具调用注入耗时"""
    import qwen_agent.gui.utils as gui_utils

    orig = gui_utils._orig_convert_fncall_to_text
    result = orig(messages)
    timing_idx = 0
    for msg in result:
        if msg.get("role") != "assistant":
            continue
        content = msg.get("content") or ""
        while timing_idx < len(_tool_elapsed_ms):
            content, injected = _inject_next_tool_elapsed(
                content, _tool_elapsed_ms[timing_idx]
            )
            if not injected:
                break
            timing_idx += 1
        msg["content"] = content
    return result


def _patch_web_ui_tool_timing() -> None:
    """Patch WebUI：在 Start calling 行展示工具耗时"""
    import qwen_agent.gui.utils as gui_utils

    if not getattr(gui_utils, "_tool_timing_patched", False):
        gui_utils._orig_convert_fncall_to_text = gui_utils.convert_fncall_to_text
        gui_utils.convert_fncall_to_text = _convert_fncall_to_text_with_tool_timing
        gui_utils._tool_timing_patched = True

    # web_ui 在 import 时会绑定 convert_fncall_to_text 引用，需同步更新
    import sys

    web_ui_mod = sys.modules.get("qwen_agent.gui.web_ui")
    if web_ui_mod is not None:
        web_ui_mod.convert_fncall_to_text = gui_utils.convert_fncall_to_text


def create_assistant() -> Assistant:
    """创建 qwen-agent Assistant"""
    llm_cfg = build_llm_cfg()
    system = build_system_prompt()
    return TimedAssistant(
        llm=llm_cfg,
        name="美团运营AI助手",
        description="鲸条甄选超市（大居店）运营报表与订单库 Agentic Search 问答",
        system_message=system,
        function_list=TOOL_NAMES,
    )


def _print_response(response: list[dict[str, Any]]) -> None:
    """打印 Agent 最后一轮回复"""
    if not response:
        return
    last = response[-1]
    content = last.get("content", "")
    if content:
        print(content)


def run_cli(bot: Assistant) -> None:
    """命令行多轮对话"""
    prompts = agent_tools.load_operations_agent_prompts()
    welcome = prompts.get("chat_welcome", "输入 exit 退出。").strip()
    print(welcome)
    messages: list[dict[str, str]] = []
    while True:
        try:
            query = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n再见。")
            break
        if query.lower() in ("exit", "quit", "q"):
            print("再见。")
            break
        if not query:
            continue
        messages.append({"role": "user", "content": query})
        try:
            response = []
            for chunk in bot.run(messages=messages):
                response = chunk
            if response:
                messages.extend(response)
            print("\n【回答】")
            _print_response(response)
        except Exception as exc:
            print(f"错误: {exc}")


def build_web_chatbot_config() -> dict[str, Any]:
    """WebUI 配置：推荐问题、输入框占位符"""
    prompts = agent_tools.load_operations_agent_prompts()
    suggestions = prompts.get("prompt_suggestions") or []
    if not isinstance(suggestions, list):
        suggestions = []
    suggestions = [str(s).strip() for s in suggestions if str(s).strip()]
    return {
        "input.placeholder": "输入运营或订单问题，或点击下方推荐问题…",
        "prompt.suggestions": suggestions,
    }


def run_web(bot: Assistant, host: str, port: int) -> None:
    """浏览器 WebUI"""
    _patch_web_ui_tool_timing()
    from qwen_agent.gui import WebUI

    _patch_web_ui_tool_timing()

    chatbot_config = build_web_chatbot_config()
    print(f"WebUI 启动: http://{host}:{port}", flush=True)
    WebUI(bot, chatbot_config=chatbot_config).run(server_name=host, server_port=port)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="美团运营 AI 助手（qwen-agent）")
    parser.add_argument(
        "--mode",
        choices=["cli", "web"],
        default="cli",
        help="运行模式：cli 命令行 / web 浏览器界面",
    )
    parser.add_argument("--host", default="127.0.0.1", help="WebUI 监听地址")
    parser.add_argument("--port", type=int, default=7860, help="WebUI 端口")
    parser.add_argument(
        "--no-rerank-warmup",
        action="store_true",
        help="预热时跳过 Rerank 模型（加快启动，首次 RAG 略慢）",
    )
    parser.add_argument(
        "--skip-sql-warmup",
        action="store_true",
        help="启动时不预热订单库（首次 SQL 查询时再连接）",
    )
    args = parser.parse_args(argv)

    print("正在预热知识库与订单库后端（首次启动较慢）...", flush=True)
    agent_tools.warmup_backends(
        include_rerank=not args.no_rerank_warmup,
        warmup_sql=not args.skip_sql_warmup,
    )
    bot = create_assistant()
    print("助手就绪。", flush=True)

    if args.mode == "web":
        run_web(bot, args.host, args.port)
    else:
        run_cli(bot)


if __name__ == "__main__":
    main()
