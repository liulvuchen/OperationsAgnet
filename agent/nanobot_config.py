# -*- coding: utf-8 -*-
"""nanobot 运行时配置桥接：config.toml -> nanobot_config.json / workspace"""

from __future__ import annotations

import json
import os
import sys
import tomllib
from collections.abc import Callable
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = Path(__file__).resolve().parent
from project_paths import CONFIG_TOML_PATH, PROMPT_YAML_PATH  # noqa: E402
NANOBOT_CONFIG_PATH = AGENT_DIR / "nanobot_config.json"


def load_project_config() -> dict[str, Any]:
    with CONFIG_TOML_PATH.open("rb") as f:
        return tomllib.load(f) or {}


def get_nanobot_agent_config() -> dict[str, Any]:
    return load_project_config().get("nanobot_agent", {})


def is_log_qa_enabled() -> bool:
    """是否开启全流程 QA 日志（config.toml [nanobot_agent] isLogQA）"""
    return bool(get_nanobot_agent_config().get("isLogQA", False))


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


_langfuse_runtime_ready = False
# 整轮 agent_turn 固定 trace_id（LLM 结束后 get_current_trace_id 会失效，必须显式持有）
_langfuse_turn_trace: ContextVar[dict[str, str] | None] = ContextVar(
    "langfuse_turn_trace",
    default=None,
)
# asyncio 线程池 worker 入口继承主线程 link 上下文
_langfuse_worker_trace_context: ContextVar[dict[str, str] | None] = ContextVar(
    "langfuse_worker_trace_context",
    default=None,
)


def get_langfuse_link_context(*, parent_observation_id: str | None = None) -> dict[str, str] | None:
    """构建 Langfuse trace_context，供跨线程/跨 LLM 子 span 挂载到同一 trace。"""
    if not is_langfuse_enabled():
        return None
    ensure_langfuse_runtime_ready()
    from langfuse import get_client

    langfuse = get_client()
    turn = _langfuse_turn_trace.get() or {}
    worker = _langfuse_worker_trace_context.get() or {}
    trace_id = str(
        turn.get("trace_id")
        or worker.get("trace_id")
        or langfuse.get_current_trace_id()
        or ""
    )
    if not trace_id:
        return None
    parent = (
        parent_observation_id
        or langfuse.get_current_observation_id()
        or turn.get("root_observation_id")
        or worker.get("parent_span_id")
    )
    ctx: dict[str, str] = {"trace_id": trace_id}
    if parent:
        ctx["parent_span_id"] = str(parent)
    return ctx


def capture_langfuse_trace_context() -> dict[str, str] | None:
    """捕获当前 Langfuse link 上下文，供跨线程子 span 挂载到同一 trace。"""
    return get_langfuse_link_context()


def _set_langfuse_worker_trace_context(ctx: dict[str, str] | None) -> Any:
    return _langfuse_worker_trace_context.set(ctx)


def _reset_langfuse_worker_trace_context(token: Any) -> None:
    _langfuse_worker_trace_context.reset(token)


def bind_langfuse_link_to_callable(
    fn: Callable[[], Any],
    link_ctx: dict[str, str] | None,
) -> Callable[[], Any]:
    """包装可调用对象，使 ThreadPoolExecutor worker 继承同一 Langfuse link。"""
    if not link_ctx or not is_langfuse_enabled():
        return fn

    def _wrapped() -> Any:
        token = _set_langfuse_worker_trace_context(link_ctx)
        try:
            return fn()
        finally:
            _reset_langfuse_worker_trace_context(token)

    return _wrapped


def _start_langfuse_span(name: str, *, trace_context: dict[str, str] | None = None) -> Any:
    """创建 Langfuse span；无 active context 时自动补 link 上下文。"""
    from contextlib import contextmanager, nullcontext

    if not is_langfuse_enabled():
        return nullcontext()

    @contextmanager
    def _ctx():
        ensure_langfuse_runtime_ready()
        from langfuse import get_client

        langfuse = get_client()
        link = trace_context or get_langfuse_link_context()
        kwargs: dict[str, Any] = {"as_type": "span", "name": name}
        if link and not langfuse.get_current_observation_id():
            kwargs["trace_context"] = link
        with langfuse.start_as_current_observation(**kwargs) as span:
            yield span

    return _ctx()


def _update_current_langfuse_span(
    *,
    input_data: dict[str, Any] | None = None,
    output_data: dict[str, Any] | None = None,
) -> None:
    """更新当前 Langfuse span 的 input/output（未启用时为空操作）。"""
    if not is_langfuse_enabled():
        return
    try:
        from langfuse import get_client

        kwargs: dict[str, Any] = {}
        if input_data is not None:
            kwargs["input"] = input_data
        if output_data is not None:
            kwargs["output"] = output_data
        if kwargs:
            get_client().update_current_span(**kwargs)
    except Exception:
        pass


def run_with_langfuse_link(
    fn: Callable[[], Any],
    link_ctx: dict[str, str] | None,
    *,
    span_name: str = "execute_worker",
) -> Any:
    """在线程池等无 Langfuse 上下文的线程里，临时挂载 link 上下文执行 fn。"""
    if not link_ctx or not is_langfuse_enabled():
        return fn()
    token = _set_langfuse_worker_trace_context(link_ctx)
    try:
        with _start_langfuse_span(span_name, trace_context=link_ctx):
            return fn()
    finally:
        _reset_langfuse_worker_trace_context(token)


def get_langfuse_config() -> dict[str, Any]:
    """读取 config.toml -> langfuse"""
    return load_project_config().get("langfuse", {}) or {}


def is_langfuse_enabled() -> bool:
    """Langfuse 是否启用且凭证完整；pytest 进程默认关闭（见 tests/conftest.py）"""
    if os.getenv("OPS_DISABLE_LANGFUSE", "").lower() in ("1", "true", "yes"):
        return False
    cfg = get_langfuse_config()
    if not cfg.get("enabled", False):
        return False
    secret = str(cfg.get("secret_key", "")).strip()
    public = str(cfg.get("public_key", "")).strip()
    return bool(secret and public)


def apply_langfuse_runtime_env() -> None:
    """将 config.toml [langfuse] 同步到进程 env（仅内存，不落盘 .env）"""
    cfg = get_langfuse_config()
    if not cfg.get("enabled", False):
        return
    secret = str(cfg.get("secret_key", "")).strip()
    public = str(cfg.get("public_key", "")).strip()
    base = str(cfg.get("base_url", "")).strip()
    if not secret or not public:
        return
    os.environ["LANGFUSE_SECRET_KEY"] = secret
    os.environ["LANGFUSE_PUBLIC_KEY"] = public
    if base:
        os.environ["LANGFUSE_BASE_URL"] = base


def ensure_langfuse_runtime_ready() -> None:
    """幂等：在 Langfuse 客户端创建前从 config.toml 注入 env"""
    global _langfuse_runtime_ready
    if _langfuse_runtime_ready:
        return
    apply_langfuse_runtime_env()
    _langfuse_runtime_ready = True


def build_traced_openai_client(api_key: str, base_url: str, **kwargs: Any) -> Any:
    """创建 OpenAI 客户端；启用 Langfuse 时使用 drop-in 自动追踪"""
    ensure_langfuse_runtime_ready()
    if is_langfuse_enabled():
        from langfuse.openai import OpenAI as TracedOpenAI

        return TracedOpenAI(api_key=api_key, base_url=base_url, **kwargs)
    from openai import OpenAI

    return OpenAI(api_key=api_key, base_url=base_url, **kwargs)


def agent_turn_context(message: str, *, session_id: str | None = None) -> Any:
    """agent_turn 根 span 上下文；未启用 Langfuse 时为 nullcontext"""
    from contextlib import contextmanager, nullcontext

    if not is_langfuse_enabled():
        return nullcontext()

    @contextmanager
    def _ctx():
        ensure_langfuse_runtime_ready()
        from langfuse import get_client, propagate_attributes

        langfuse = get_client()
        trace_id = langfuse.create_trace_id()
        turn_token = _langfuse_turn_trace.set({"trace_id": trace_id})
        try:
            with langfuse.start_as_current_observation(
                as_type="span",
                name="agent_turn",
                trace_context={"trace_id": trace_id},
            ) as span:
                root_observation_id = langfuse.get_current_observation_id()
                if root_observation_id:
                    _langfuse_turn_trace.set(
                        {
                            "trace_id": trace_id,
                            "root_observation_id": root_observation_id,
                        }
                    )
                langfuse.update_current_span(input={"message": message})
                if session_id:
                    with propagate_attributes(session_id=session_id):
                        yield span
                else:
                    yield span
        finally:
            _langfuse_turn_trace.reset(turn_token)

    return _ctx()


def langgraph_invoke_context(question: str) -> Any:
    """LangGraph invoke 根 span（名称 LangGraph，对齐 prompt.md trace 结构）。"""
    from contextlib import contextmanager, nullcontext

    if not is_langfuse_enabled():
        return nullcontext()

    @contextmanager
    def _ctx():
        ensure_langfuse_runtime_ready()
        from langfuse import get_client

        langfuse = get_client()
        trace_context = (
            _langfuse_worker_trace_context.get()
            or get_langfuse_link_context()
        )
        start_kwargs: dict[str, Any] = {
            "as_type": "span",
            "name": "LangGraph",
        }
        if trace_context:
            start_kwargs["trace_context"] = trace_context
        with langfuse.start_as_current_observation(**start_kwargs) as span:
            langfuse.update_current_span(input={"question": question})
            yield span

    return _ctx()


def langgraph_node_context(node: str, *, input_data: dict[str, Any] | None = None) -> Any:
    """LangGraph 节点 span（如 structured_rewrite、execute）。"""
    from contextlib import contextmanager, nullcontext

    if not is_langfuse_enabled():
        return nullcontext()

    @contextmanager
    def _ctx():
        ensure_langfuse_runtime_ready()
        from langfuse import get_client

        langfuse = get_client()
        start_kwargs: dict[str, Any] = {"as_type": "span", "name": node}
        if not langfuse.get_current_observation_id():
            link = get_langfuse_link_context()
            if link:
                start_kwargs["trace_context"] = link
        with langfuse.start_as_current_observation(**start_kwargs) as span:
            if input_data:
                langfuse.update_current_span(input=input_data)
            yield span

    return _ctx()


async def run_in_traced_thread(
    fn: Callable[[], Any],
    *,
    span_name: str = "tool",
    create_span: bool = False,
    session_id: str | None = None,
) -> Any:
    """在线程池中执行 fn，传播 OTel + Langfuse trace 上下文。"""
    import asyncio

    from opentelemetry import context as otel_context

    parent_ctx = otel_context.get_current()
    langfuse_trace_ctx = capture_langfuse_trace_context()

    def _wrapped() -> Any:
        token = otel_context.attach(parent_ctx)
        lf_token = _set_langfuse_worker_trace_context(langfuse_trace_ctx)
        try:
            if not is_langfuse_enabled() or not create_span:
                return fn()
            ensure_langfuse_runtime_ready()
            from langfuse import get_client, propagate_attributes

            langfuse = get_client()
            with langfuse.start_as_current_observation(as_type="span", name=span_name):
                if session_id:
                    with propagate_attributes(session_id=session_id):
                        return fn()
                return fn()
        finally:
            _reset_langfuse_worker_trace_context(lf_token)
            otel_context.detach(token)

    return await asyncio.to_thread(_wrapped)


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


def build_system_prompt(variant: str = "full", *, workspace: Path | None = None) -> str:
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
    inj_key = "prompt_injection_rules_compact"
    if not use_compact:
        inj_key = "prompt_injection_rules"

    parts = [
        _format_block(ops.get(system_key) or ops.get("system_prompt", ""), fmt_kwargs),
        _format_block(ops.get("anti_hallucination_rules", ""), fmt_kwargs),
        _format_block(ops.get(inj_key, "") or ops.get("prompt_injection_rules_compact", ""), fmt_kwargs),
        _format_block(ops.get("date_time_rules", ""), fmt_kwargs),
        _format_block(ops.get(response_key, ""), fmt_kwargs),
    ]

    # W5：idle 归档用更短 SOUL（无 COT/日期规则，降 Dream/压缩上下文噪声）
    if variant == "idle":
        parts = [
            _format_block(ops.get("system_prompt_compact") or ops.get("system_prompt", ""), fmt_kwargs),
            _format_block(ops.get("anti_hallucination_rules", ""), fmt_kwargs),
            _format_block(ops.get("response_guidelines_compact") or ops.get("response_guidelines", ""), fmt_kwargs),
        ]
        return "\n\n".join(p for p in parts if p)

    if variant == "tool_loop":
        cot = ops.get("cot_protocol_compact") or ""
    elif use_compact:
        cot = ops.get("cot_protocol_compact") or ops.get("cot_protocol", "")
    else:
        cot = ops.get("cot_protocol", "")
    if cot:
        parts.append(_format_block(cot, fmt_kwargs))

    # 上下文压缩 ACM / 召回说明（tool_loop / full）
    if variant != "idle":
        cc_rules = ops.get("context_compress_rules", "")
        if cc_rules:
            parts.append(_format_block(cc_rules, fmt_kwargs))

    # Canary 标识（出站泄露检测）
    if workspace is not None:
        if str(AGENT_DIR) not in sys.path:
            sys.path.insert(0, str(AGENT_DIR))
        from prompt_guard import build_canary_system_block, ensure_canary_token

        token = ensure_canary_token(workspace)
        parts.append(build_canary_system_block(token))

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


# 长期记忆种子（须与 nanobot 自带 MEMORY.md 模板不同，否则不会注入 system prompt）
_DEFAULT_MEMORY_MD = """# Long-term Memory

本文件由 Dream（约每 2 小时）维护项目级长期事实；运行时注入 system prompt。
运营指标数字必须以本轮工具结果为准，禁止仅凭本文件或会话记忆编造。

## Project Context

- 产品：美团外卖运营 AI 助手（nanobot Gateway / CLI / Web）
- 默认门店：鲸条甄选超市（大居店），店铺 ID `29800447`，城市上海
- 主检索工具：`agentic_search`（报表 RAG + 订单库 SQL）；纯地图走高德 MCP；纯天气走 weather skill
- 规格路标：`spec/agent.md`、`spec/agentic_search.md`、`spec/意图识别框架.md`

## Preferences

- 回复风格：温暖事务风；有【程序化汇总表】时原样粘贴 HTML 表后再写结论
- 语言：中文

## Important Notes

- `dream_enabled=true`：Dream 负责更新本文件与 USER.md；勿把提醒只写进 MEMORY.md（提醒用 cron / HEARTBEAT.md）
- 会话上下文压缩（C0–C3）写出的 `dream_candidate` 事件可供合并；勿对直播 committed 窗口二次摘要（见 context_epoch）
- `memory/history.jsonl`：追加式事件日志，默认不整文件进上下文，需要时用 grep 检索
"""


def _is_blank_or_nanobot_memory_template(text: str) -> bool:
    """空文件或仍是 nanobot 官方空模板时视为未启用，需写入项目种子。"""
    body = (text or "").strip()
    if not body:
        return True
    # nanobot/templates/memory/MEMORY.md 特征句（与 ContextBuilder 模板比对互补）
    return (
        "This file stores important information that should persist across sessions." in body
        and "(Important facts about the user)" in body
    )


def ensure_workspace_memory_files(workspace: Path) -> None:
    """启用 nanobot 双层记忆：确保 memory/MEMORY.md 与 history.jsonl 存在（不覆盖已有内容）。"""
    memory_dir = workspace / "memory"
    memory_dir.mkdir(parents=True, exist_ok=True)
    memory_file = memory_dir / "MEMORY.md"
    history_file = memory_dir / "history.jsonl"
    existing = ""
    if memory_file.exists():
        existing = memory_file.read_text(encoding="utf-8")
    if _is_blank_or_nanobot_memory_template(existing):
        memory_file.write_text(_DEFAULT_MEMORY_MD.lstrip("\n"), encoding="utf-8")
    if not history_file.exists():
        history_file.write_text("", encoding="utf-8")


def write_workspace_files(workspace: Path) -> None:
    """写入 nanobot workspace 引导文件（SOUL 运行时 tool_loop + 全量/idle 归档）"""
    workspace.mkdir(parents=True, exist_ok=True)
    tool_loop = build_system_prompt("tool_loop", workspace=workspace)
    full = build_system_prompt("full", workspace=workspace)
    idle = build_system_prompt("idle", workspace=None)
    # nanobot 仅读取 SOUL.md；运行时使用 tool_loop，全量版保留供对照与 Harness 引用
    (workspace / "SOUL.md").write_text(tool_loop, encoding="utf-8")
    (workspace / "SOUL_full.md").write_text(full, encoding="utf-8")
    (workspace / "SOUL_compact.md").write_text(idle, encoding="utf-8")
    # 启用长期记忆：缺失时创建 MEMORY.md / history.jsonl（已有内容不覆盖，交 Dream 维护）
    ensure_workspace_memory_files(workspace)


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
                # W5：缩短会话回放与 idle 压缩，降低群聊上下文体积
                "idleCompactAfterMinutes": int(nb_cfg.get("idle_compact_after_minutes", 10)),
                "maxMessages": int(nb_cfg.get("max_session_messages", 40)),
                "maxToolResultChars": int(nb_cfg.get("max_tool_result_chars", 8000)),
                "contextWindowTokens": int(nb_cfg.get("context_window_tokens", 32000)),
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
    ensure_langfuse_runtime_ready()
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


_PIPELINE_TEXT_KEYS = frozenset(
    {
        "question",
        "query",
        "content",
        "body",
        "message",
        "reply",
        "error",
        "tools",
        "reason",
        "source",
        "preview",
        "heading",
    }
)


def _truncate_pipeline_text(text: str, max_len: int = 120) -> str:
    """日志中截断长文本，避免刷屏"""
    import re

    normalized = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(normalized) <= max_len:
        return normalized
    return normalized[: max_len - 3] + "..."


def pipeline_trace(stage: str, **fields: Any) -> None:
    """全流程节点日志（控制台 [PIPELINE] 前缀，便于排查卡点）"""
    if not is_log_qa_enabled():
        return
    try:
        from loguru import logger
    except Exception:
        return

    parts: list[str] = []
    for key, value in fields.items():
        if value is None or value == "":
            continue
        if key in _PIPELINE_TEXT_KEYS:
            parts.append(f"{key}={_truncate_pipeline_text(str(value))}")
        else:
            parts.append(f"{key}={value}")
    detail = " | ".join(parts) if parts else "-"
    logger.info("[PIPELINE] {} | {}", stage, detail)
