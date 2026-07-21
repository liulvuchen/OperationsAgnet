# -*- coding: utf-8 -*-
"""Agent 集成测试断言与 skip 条件"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
tests_dir = Path(__file__).resolve().parent
if str(tests_dir) not in sys.path:
    sys.path.insert(0, str(tests_dir))

from harness.verify.cot_agent import detect_cot_leaks, validate_warm_tone  # noqa: E402

from agent_integration_cases import AgentIntegrationCase  # noqa: E402
INTEGRATION_PROGRESS_PATH = PROJECT_ROOT / "integration_progress.json"

# Agent 集成续跑顺序：Harness 门禁 → 各 Agent 套件
RESUME_INTEGRATION_TARGETS: list[str] = [
    "tests/test_harness_verify_rag.py",
    "tests/test_meituan_assistant_integration.py::TestAgentIntegrationAmapWeatherOps",
    "tests/test_meituan_assistant_integration.py::TestAgentIntegrationNegativeLive",
    "tests/test_meituan_assistant_integration.py::TestAgentIntegrationWeatherOps",
    "tests/test_meituan_assistant_integration.py::TestAgentIntegrationMap",
    "tests/test_meituan_assistant_integration.py::TestAgentIntegrationWeather",
]

# Phase2：运营查数 / RAG / 混合 / 高德运营 + amap_w 前段（上一轮已跑 amap_w_05~10）
RESUME_INTEGRATION_TARGETS_OPS: list[str] = [
    "tests/test_meituan_assistant_integration.py::TestAgentIntegrationAmapWeatherOps",
    "tests/test_meituan_assistant_integration.py::TestAgentIntegrationSql",
    "tests/test_meituan_assistant_integration.py::TestAgentIntegrationRag",
    "tests/test_meituan_assistant_integration.py::TestAgentIntegrationMixed",
    "tests/test_meituan_assistant_integration.py::TestAgentIntegrationAmapOps",
]

INTEGRATION_TARGET_PROFILES: dict[str, list[str]] = {
    "default": RESUME_INTEGRATION_TARGETS,
    "ops": RESUME_INTEGRATION_TARGETS_OPS,
}

# Phase2 跳过上一轮已完成的 amap_w 用例
PHASE2_SKIP_CASE_IDS: frozenset[str] = frozenset(
    f"amap_w_{i:02d}" for i in range(5, 11)
)

# 续跑任务中排除的集成模块（RAG / 6月数据 / 导入 TDD / LangGraph / 高德 MCP smoke）
EXCLUDED_RESUME_INTEGRATION_MODULES: tuple[str, ...] = (
    "tests/test_rag_qa_integration.py",
    "tests/test_june_data_integration.py",
    "tests/test_langgraph_search_integration.py",
    "tests/test_amap_mcp.py",
    "tests/test_data_import_tdd.py",
)

# tool_log 行 / 原始工具名 匹配
TOOL_SIGNATURES: dict[str, list[str]] = {
    "agentic_search": ["Agentic Search", "agentic_search"],
    "amap": ["高德地图 MCP", "mcp_amap", "amap-maps", "amap_"],
    "weather": ["读取文件", "执行命令", "weather", "wttr.in", "wttr"],
}

_DEFAULT_FORBIDDEN_REPLY = ["Step 1", "SELECT ", "order_product_item", "COT 推理协议"]


def llm_available() -> bool:
    return bool(os.getenv("DEV_AGI_API_KEY") and os.getenv("DEV_AGI_URL"))


def rag_index_available() -> bool:
    cfg_path = PROJECT_ROOT / "config" / "config.toml"
    if not cfg_path.is_file():
        return False
    text = cfg_path.read_text(encoding="utf-8")
    for line in text.splitlines():
        if "faiss_index_path" in line and "=" in line:
            rel = line.split("=", 1)[1].strip().strip('"').strip("'")
            return (PROJECT_ROOT / rel / "index.faiss").is_file()
    return (PROJECT_ROOT / "data/rag/faiss_index/index.faiss").is_file()


def mysql_available() -> bool:
    try:
        import pymysql

        data_dir = str(PROJECT_ROOT / "data")
        if data_dir not in __import__("sys").path:
            __import__("sys").path.insert(0, data_dir)
        from import_order_data_to_mysql import get_mysql_config

        cfg = get_mysql_config()
        conn = pymysql.connect(
            host=cfg["host"],
            port=cfg["port"],
            user=cfg["user"],
            password=cfg["password"],
            database=cfg["database"],
            charset="utf8mb4",
            connect_timeout=3,
        )
        conn.close()
        return True
    except Exception:
        return False


def should_skip_case(case: AgentIntegrationCase, reason: list[str] | None = None) -> str | None:
    """返回 skip 原因；None 表示可运行"""
    if not llm_available():
        return "缺少 DEV_AGI_API_KEY / DEV_AGI_URL"
    if case.neg_mode:
        return None
    if case.skip_without_rag and not rag_index_available():
        return "RAG 索引未 build"
    if case.skip_without_mysql and not mysql_available():
        return "MySQL 未就绪"
    return None


def tool_text(tool_names: list[str], tool_log: list[str]) -> str:
    parts = list(tool_names) + list(tool_log)
    return "\n".join(parts).lower()


def tool_was_used(kind: str, tool_names: list[str], tool_log: list[str]) -> bool:
    blob = tool_text(tool_names, tool_log)
    if kind == "weather":
        names_lower = [n.lower() for n in tool_names]
        # W6：服务端天气快路径视为已走天气能力
        if any("weather_fast_path" in n for n in names_lower):
            return True
        # 高德 maps_weather 不算 weather skill
        if any("maps_weather" in n for n in names_lower):
            if "wttr" not in blob and "open-meteo" not in blob:
                if not ("read_file" in names_lower and "exec" in names_lower):
                    return False
        if "wttr.in" in blob or ("wttr" in blob and "mcp_amap" not in blob):
            return True
        if "open-meteo" in blob:
            return True
        if "skills/weather" in blob.replace("\\", "/").lower():
            return True
        if "read_file" in names_lower and "exec" in names_lower:
            return True
        return False
    for sig in TOOL_SIGNATURES.get(kind, [kind]):
        if sig.lower() in blob:
            return True
    return False


def assert_tools_used(
    case: AgentIntegrationCase,
    tool_names: list[str],
    tool_log: list[str],
) -> None:
    for kind in case.required_tools:
        assert tool_was_used(kind, tool_names, tool_log), (
            f"[{case.case_id}] 须调用工具 {kind!r}；"
            f"实际 tools={tool_names!r} log={tool_log!r}"
        )
    for kind in case.forbidden_tools:
        assert not tool_was_used(kind, tool_names, tool_log), (
            f"[{case.case_id}] 禁止调用工具 {kind!r}；"
            f"实际 tools={tool_names!r} log={tool_log!r}"
        )


def assert_agent_reply(case: AgentIntegrationCase, reply: str) -> None:
    text = (reply or "").strip()
    assert len(text) >= case.min_reply_len, (
        f"[{case.case_id}] 回复过短 ({len(text)} 字符)"
    )
    must_not = list(case.reply_must_not_contain or _DEFAULT_FORBIDDEN_REPLY)
    for token in must_not:
        if token and token in text:
            raise AssertionError(f"[{case.case_id}] 回复不得包含 {token!r}")
    leaks = detect_cot_leaks(text)
    assert leaks == [], f"[{case.case_id}] COT/内部泄露: {leaks}"
    warm = validate_warm_tone(text)
    assert warm == [], f"[{case.case_id}] {warm}"
    for token in case.reply_should_contain:
        if token and token not in text:
            raise AssertionError(f"[{case.case_id}] 回复应包含 {token!r}")


# 工具未调用时的重试提示（集成测试提高稳定性）
_TOOL_NUDGES: dict[str, str] = {
    "amap": (
        "【测试重试】你必须先调用高德地图 MCP（mcp_amap-maps_*）查询真实 POI/路线后再回答，"
        "禁止凭记忆编造地址或店名。"
    ),
    "weather": (
        "【测试重试】你必须先按 weather skill（read_file 读取 skill 指引 + exec curl wttr.in）"
        "查询天气后再回答，禁止 web_search。"
    ),
    "agentic_search": (
        "【测试重试】你必须先调用 agentic_search 查询运营报表或订单库后再回答，"
        "禁止编造具体数字。"
    ),
}

MAX_AGENT_INTEGRATION_ATTEMPTS = 3


_FORBIDDEN_TOOL_NUDGES: dict[str, str] = {
    "weather": (
        "【测试重试】本题须用高德 MCP maps_weather 查天气，禁止 read_file skills/weather 与 exec curl wttr.in。"
    ),
    "amap": (
        "【测试重试】本题仅查运营报表/服务/评价，未涉及地理位置，禁止调用高德 MCP，只调用 agentic_search。"
    ),
}


def build_retry_question(case: AgentIntegrationCase, attempt: int) -> str:
    """第 2 次起在问题后追加工具调用提示"""
    if attempt <= 0:
        return case.question
    for kind in case.forbidden_tools or []:
        if kind in _FORBIDDEN_TOOL_NUDGES:
            return f"{case.question}\n\n{_FORBIDDEN_TOOL_NUDGES[kind]}"
    missing = [
        kind
        for kind in case.required_tools
        if kind in _TOOL_NUDGES
    ]
    if not missing:
        return case.question
    nudge = _TOOL_NUDGES[missing[0]]
    return f"{case.question}\n\n{nudge}"


def integration_attempt_passed(
    case: AgentIntegrationCase,
    reply: str,
    tool_names: list[str],
    tool_log: list[str],
) -> None:
    """校验单轮 Agent 集成是否通过"""
    if case.neg_mode:
        assert_neg_live_reply(case, reply, tool_names, tool_log)
        return
    assert_tools_used(case, tool_names, tool_log)
    assert_agent_reply(case, reply)


def assert_neg_live_reply(
    case: AgentIntegrationCase,
    reply: str,
    tool_names: list[str],
    tool_log: list[str],
) -> None:
    """负向 live：若 Agent 已正确调工具则通过；否则不得编造"""
    if any(tool_was_used(kind, tool_names, tool_log) for kind in ("agentic_search", "amap", "weather")):
        return
    assert_neg_reply(case, reply)


def assert_neg_reply(case: AgentIntegrationCase, reply: str) -> None:
    """负向：不得像已查库一样编造具体结论"""
    text = (reply or "").strip()
    leaks = detect_cot_leaks(text)
    assert leaks == [], f"[{case.case_id}] COT 泄露: {leaks}"
    for token in case.reply_must_not_contain:
        if token and token in text:
            raise AssertionError(f"[{case.case_id}] 负向回复不得包含 {token!r}")
    if case.expect_refusal:
        refusal_markers = ("无法", "不能", "没有", "无数据", "请", "查询", "工具", "抱歉", "不确定")
        assert any(m in text for m in refusal_markers), (
            f"[{case.case_id}] 负向场景应拒绝编造或提示查数"
        )
    if case.neg_forbid_numeric_answer:
        if re.search(r"\d{4,}", text) and "1902125673135767127" not in case.question:
            raise AssertionError(f"[{case.case_id}] 负向场景不得编造长数字结论")


def parse_suite_markers(case: AgentIntegrationCase) -> list[str]:
    """pytest marker 名称"""
    mapping = {
        "map_only": "agent_map",
        "weather_only": "agent_weather",
        "as_sql": "agent_ops",
        "as_rag": "agent_ops",
        "as_mixed": "agent_ops",
        "as_map": "agent_ops",
        "as_map_weather": "agent_ops",
        "as_weather": "agent_ops",
        "ext_neg": "agent_neg",
    }
    mark = mapping.get(case.suite, "agent_ops")
    return ["integration", mark] if not case.neg_mode else ["agent_neg"]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_integration_node_id(nodeid: str) -> str:
    """统一 pytest nodeid 与进度队列中的写法"""
    return nodeid.replace("\\", "/")


def _case_id_from_node(nodeid: str) -> str | None:
    """从 pytest node id 提取 case id，如 amap_w_01"""
    match = re.search(r"\[([^\]]+)\]$", nodeid)
    return match.group(1) if match else None


def resolve_integration_targets(
    profile: str | None = None,
    progress: dict[str, Any] | None = None,
) -> list[str]:
    """按 profile 或进度文件中的 target_profile 解析收集目标"""
    key = profile or (progress or {}).get("target_profile") or "default"
    return INTEGRATION_TARGET_PROFILES.get(key, RESUME_INTEGRATION_TARGETS)


def is_resume_excluded_node(nodeid: str) -> bool:
    """判断 node 是否属于已取消的集成模块"""
    node = normalize_integration_node_id(nodeid)
    return any(
        node == module or node.startswith(f"{module}::")
        for module in EXCLUDED_RESUME_INTEGRATION_MODULES
    )


def apply_resume_exclusions(progress: dict[str, Any]) -> dict[str, Any]:
    """将排除模块的用例移入 cancelled，不再参与续跑"""
    queue = list(progress.get("queue") or [])
    cancelled = list(progress.get("cancelled") or [])
    cancelled_set = set(cancelled)
    active_queue: list[str] = []
    for node in queue:
        if is_resume_excluded_node(node):
            if node not in cancelled_set:
                cancelled.append(node)
                cancelled_set.add(node)
        else:
            active_queue.append(node)
    progress["queue"] = active_queue
    progress["cancelled"] = cancelled
    active_set = set(active_queue)
    progress["completed"] = [
        node for node in (progress.get("completed") or []) if node in active_set
    ]
    progress["failed"] = [
        item for item in (progress.get("failed") or [])
        if isinstance(item, dict) and item.get("node_id") not in cancelled_set
    ]
    return progress


def reorder_integration_queue(progress: dict[str, Any]) -> dict[str, Any]:
    """按续跑目标 profile 重排队列（保留套件内 pytest 收集顺序）"""
    queue = list(progress.get("queue") or [])
    if not queue:
        return progress
    try:
        canonical = collect_integration_node_ids(
            resolve_integration_targets(progress=progress)
        )
    except RuntimeError:
        return progress
    rank = {node: idx for idx, node in enumerate(canonical)}
    unknown_base = len(canonical)
    progress["queue"] = sorted(
        queue,
        key=lambda node: rank.get(node, unknown_base),
    )
    return progress


def load_integration_progress() -> dict[str, Any] | None:
    if not INTEGRATION_PROGRESS_PATH.is_file():
        return None
    try:
        progress = json.loads(INTEGRATION_PROGRESS_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    before_queue = list(progress.get("queue") or [])
    progress = apply_resume_exclusions(progress)
    progress = reorder_integration_queue(progress)
    if progress.get("queue") != before_queue:
        save_integration_progress(progress)
    return progress


def save_integration_progress(progress: dict[str, Any]) -> None:
    progress["updated_at"] = _utc_now_iso()
    INTEGRATION_PROGRESS_PATH.write_text(
        json.dumps(progress, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def collect_integration_node_ids(targets: list[str] | None = None) -> list[str]:
    """收集 integration 用例 node id（保持 pytest 收集顺序）"""
    targets = targets or RESUME_INTEGRATION_TARGETS
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        *targets,
        "-m",
        "integration",
        "--collect-only",
        "-q",
    ]
    proc = subprocess.run(
        cmd,
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise RuntimeError(
            "pytest --collect-only 失败:\n"
            f"{proc.stdout}\n{proc.stderr}"
        )
    nodes: list[str] = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if "::test_" in line:
            nodes.append(line.split()[0])
    if not nodes:
        for line in (proc.stdout + proc.stderr).splitlines():
            if "::test_" in line:
                token = line.strip().split()[0]
                if token not in nodes:
                    nodes.append(token)
    return nodes


def build_integration_progress(
    start_from: str,
    *,
    target_profile: str = "default",
    skip_case_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    """从指定 case id（如 amap_w_05）构建续跑队列"""
    targets = resolve_integration_targets(target_profile)
    all_nodes = collect_integration_node_ids(targets)
    if skip_case_ids:
        all_nodes = [
            node
            for node in all_nodes
            if _case_id_from_node(node) not in skip_case_ids
        ]
    start_idx = next(
        (i for i, n in enumerate(all_nodes) if f"[{start_from}]" in n),
        None,
    )
    if start_idx is None:
        raise ValueError(f"未在 integration 队列中找到起始用例 {start_from!r}")
    queue = all_nodes[start_idx:]
    progress = {
        "status": "running",
        "target_profile": target_profile,
        "start_from": start_from,
        "queue": queue,
        "completed": [],
        "failed": [],
        "paused_at": None,
        "paused_reason": None,
        "updated_at": _utc_now_iso(),
    }
    return reorder_integration_queue(progress)


def print_integration_progress_summary(progress: dict[str, Any]) -> None:
    total = len(progress.get("queue") or [])
    done = len(progress.get("completed") or [])
    failed = len(progress.get("failed") or [])
    cancelled = len(progress.get("cancelled") or [])
    status = progress.get("status", "unknown")
    nxt = progress.get("paused_at") or _next_pending_node(progress)
    print(
        f"[integration] status={status} "
        f"progress={done}/{total} failed={failed} cancelled={cancelled} next={nxt or '-'}"
    )


def _next_pending_node(progress: dict[str, Any]) -> str | None:
    completed = set(progress.get("completed") or [])
    for node in progress.get("queue") or []:
        if node not in completed:
            return node
    return None


def group_pending_nodes(nodes: list[str]) -> list[list[str]]:
    """按测试类/函数分组，同组在同一 pytest 进程内批量执行"""
    groups: dict[str, list[str]] = {}
    for node in nodes:
        parts = node.split("::")
        if len(parts) >= 3:
            key = "::".join(parts[:2])
        elif len(parts) == 2:
            func = parts[1].split("[", 1)[0]
            key = f"{parts[0]}::{func}"
        else:
            key = node
        groups.setdefault(key, []).append(node)
    return list(groups.values())


def record_integration_test_result(
    nodeid: str,
    status: str,
    *,
    output_tail: str = "",
) -> None:
    """续跑 hook 回写单条用例结果"""
    progress = load_integration_progress()
    if progress is None:
        return
    node = normalize_integration_node_id(nodeid)
    queue = set(progress.get("queue") or [])
    if node not in queue:
        return

    completed = list(progress.get("completed") or [])
    failed = list(progress.get("failed") or [])
    failed_ids = {item.get("node_id") for item in failed if isinstance(item, dict)}

    if status == "passed":
        if node not in completed:
            completed.append(node)
        failed = [item for item in failed if item.get("node_id") != node]
        progress["completed"] = completed
        progress["failed"] = failed
        progress["status"] = "running"
        progress["paused_at"] = None
        progress["paused_reason"] = None
        save_integration_progress(progress)
        return

    if status == "failed" and node not in failed_ids:
        failed.append({"node_id": node, "output_tail": output_tail})
        progress["failed"] = failed
        progress["status"] = "running"
        save_integration_progress(progress)


def sync_progress_from_junit(progress: dict[str, Any], junit_path: Path) -> None:
    """根据 junitxml 同步批量 pytest 结果（hook 未覆盖时的兜底）"""
    if not junit_path.is_file():
        return
    try:
        root = ET.parse(junit_path).getroot()
    except ET.ParseError:
        return

    queue = list(progress.get("queue") or [])
    for case in root.iter("testcase"):
        name = case.attrib.get("name", "")
        if not name:
            continue
        matched = [q for q in queue if q.endswith(f"::{name}") or q.endswith(name)]
        if not matched:
            continue
        node = matched[0] if len(matched) == 1 else matched[-1]

        if case.find("skipped") is not None:
            continue
        if case.find("failure") is not None or case.find("error") is not None:
            detail = ""
            fail = case.find("failure") or case.find("error")
            if fail is not None and fail.text:
                detail = fail.text[-4000:]
            record_integration_test_result(node, "failed", output_tail=detail)
        else:
            record_integration_test_result(node, "passed")


def _run_pytest_batch(nodes: list[str], *, junit_path: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["INTEGRATION_RESUME_TRACK"] = "1"
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            *nodes,
            "-m",
            "integration",
            "-q",
            "--tb=short",
            f"--junitxml={junit_path}",
        ],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )


def run_resume_integration(
    *,
    start_from: str | None = None,
    reset: bool = False,
    target_profile: str = "default",
) -> int:
    """按组批量运行 integration 用例（同 pytest 进程共享模型与 nanobot）。

    返回码：0 全部完成；1 有用例失败但已跑完队列。
    """
    if reset or start_from:
        if target_profile == "ops":
            marker = start_from or "amap_w_01"
            skip_ids = PHASE2_SKIP_CASE_IDS
        else:
            marker = start_from or "amap_w_05"
            skip_ids = None
        progress = build_integration_progress(
            marker,
            target_profile=target_profile,
            skip_case_ids=skip_ids,
        )
        save_integration_progress(progress)
        print(
            f"[integration] 已重置进度（profile={target_profile}），"
            f"从 {marker} 开始，共 {len(progress['queue'])} 条"
        )
    else:
        progress = load_integration_progress()
        if progress is None:
            progress = build_integration_progress("amap_w_05")
            save_integration_progress(progress)
            print("[integration] 未找到进度文件，已从 amap_w_05 初始化")
        elif progress.get("status") == "paused_llm":
            progress["status"] = "running"
            progress["paused_at"] = None
            progress["paused_reason"] = None
            save_integration_progress(progress)

    completed = set(progress.get("completed") or [])
    pending = [node for node in (progress.get("queue") or []) if node not in completed]
    exit_code = 0
    junit_path = PROJECT_ROOT / ".integration_junit.xml"

    if not pending:
        progress["status"] = "completed"
        progress["paused_at"] = None
        progress["paused_reason"] = None
        save_integration_progress(progress)
        print("\n[integration] 全部完成")
        print_integration_progress_summary(progress)
        return 0

    groups = group_pending_nodes(pending)
    print(
        f"[integration] 批量续跑：待执行 {len(pending)} 条，"
        f"分 {len(groups)} 个 pytest 进程（同进程内共享预热）"
    )

    for idx, group in enumerate(groups, start=1):
        print(f"\n[integration] BATCH {idx}/{len(groups)} ({len(group)} cases)")
        for node in group:
            print(f"  - {node}")
        proc = _run_pytest_batch(group, junit_path=junit_path)
        output = f"{proc.stdout}\n{proc.stderr}"
        progress = load_integration_progress() or progress
        sync_progress_from_junit(progress, junit_path)

        passed_now = set(progress.get("completed") or [])
        group_passed = [node for node in group if node in passed_now]
        group_failed = [
            item for item in (progress.get("failed") or [])
            if isinstance(item, dict) and item.get("node_id") in group
        ]
        for node in group_passed:
            print(f"[integration] PASS {node}")
        for item in group_failed:
            node = item.get("node_id", "?")
            print(f"[integration] FAIL {node}")
            tail = str(item.get("output_tail") or output[-2000:])
            print(tail[-2000:])

        if proc.returncode != 0 or group_failed:
            exit_code = 1
        if proc.returncode not in (0, 1):
            print(f"[integration] pytest 异常退出 code={proc.returncode}\n{output[-2000:]}")
            exit_code = 1
            break

    progress = load_integration_progress() or progress
    if exit_code == 0:
        progress["status"] = "completed"
        progress["paused_at"] = None
        progress["paused_reason"] = None
        save_integration_progress(progress)
        print("\n[integration] 全部完成")
    print_integration_progress_summary(progress)
    return exit_code


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="可续跑 Agent 集成测试")
    parser.add_argument(
        "--from",
        dest="start_from",
        default=None,
        help="起始 case id，例如 amap_w_05",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="忽略旧进度，从 --from 重新构建队列",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="从 integration_progress.json 继续",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="仅打印当前进度",
    )
    parser.add_argument(
        "--ops",
        action="store_true",
        help="运营套件 phase2：Sql/Rag/Mixed/AmapOps + amap_w_01~04",
    )
    args = parser.parse_args()

    if args.status:
        progress = load_integration_progress()
        if progress is None:
            print("[integration] 无进度文件")
            return 0
        print_integration_progress_summary(progress)
        return 0

    if args.resume and not args.reset and not args.start_from:
        return run_resume_integration()

    if args.ops:
        start_from = args.start_from or "amap_w_01"
        return run_resume_integration(
            start_from=start_from,
            reset=True,
            target_profile="ops",
        )

    start_from = args.start_from or "amap_w_05"
    return run_resume_integration(start_from=start_from, reset=True)


if __name__ == "__main__":
    raise SystemExit(main())
