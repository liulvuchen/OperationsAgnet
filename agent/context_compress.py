# -*- coding: utf-8 -*-
"""四层上下文压缩 C0–C3：状态机、ACM 门禁、Emergency、facts_pin、两段召回。

与意图漏斗 L0–L3 无关。规格见 spec/context_compress.md。
compress Worker 在独立线程执行，不阻塞主 Agent tool batch。
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from project_paths import CONFIG_TOML_PATH, PROMPT_YAML_PATH, PROJECT_ROOT

# 数字 / 订单号 / 门店 ID 等结构化抽取
_FACTS_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("order_id", re.compile(r"\b\d{15,22}\b")),
    ("store_id", re.compile(r"(?:门店|store)[^\d]{0,6}(\d{5,12})", re.I)),
    ("money", re.compile(r"(\d+(?:\.\d+)?)\s*元")),
    ("percent", re.compile(r"(\d+(?:\.\d+)?)\s*%")),
    ("date", re.compile(r"20\d{2}[-/年]\d{1,2}([-/月]\d{1,2})?")),
]

_LOW_INFO_MARKERS = ("你好", "在吗", "谢谢", "收到", "好的", "嗯", "ok", "OK")

_BACKREF_HINTS = (
    "之前",
    "刚才",
    "上面",
    "前面",
    "上次",
    "那次",
    "继续",
    "刚才说",
    "上文",
    "历史",
)


@dataclass
class MessageTurn:
    """单轮消息（简化）"""

    role: str
    content: str
    turn_id: int = 0


@dataclass
class ContextSnapshot:
    """可提交的上下文快照"""

    messages: list[MessageTurn] = field(default_factory=list)
    facts_pin: dict[str, list[str]] = field(default_factory=dict)
    summary: str = ""
    tier: str = "C0"
    epoch: int = 0
    unloaded_refs: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class SessionCompressState:
    """单会话压缩状态"""

    session_key: str
    committed: ContextSnapshot = field(default_factory=ContextSnapshot)
    pending: ContextSnapshot | None = None
    context_epoch: int = 0
    current_tier: str = "C0"
    fill_ratio: float = 0.0
    pending_intent: bool = False
    pending_since: float | None = None
    pending_target_tier: str = "C1"
    last_acm_at: float = 0.0
    last_c_tier_at: float = 0.0
    last_unload_at: float = 0.0
    last_topic_sig: str = ""
    last_intent_type: str = ""
    boundary_calls: int = 0
    compress_jobs: int = 0
    lock: threading.RLock = field(default_factory=threading.RLock)
    history_events: list[dict[str, Any]] = field(default_factory=list)
    vector_chunks: list[dict[str, Any]] = field(default_factory=list)


_states: dict[str, SessionCompressState] = {}
_states_lock = threading.Lock()


def _load_toml() -> dict[str, Any]:
    import tomllib

    with CONFIG_TOML_PATH.open("rb") as f:
        return tomllib.load(f) or {}


def load_context_compress_config() -> dict[str, Any]:
    """读取 [context_compress]，附带默认值。"""
    raw = _load_toml().get("context_compress") or {}
    nb = _load_toml().get("nanobot_agent") or {}
    window = int(raw.get("context_window_tokens") or nb.get("context_window_tokens") or 32000)
    return {
        "enabled": bool(raw.get("enabled", True)),
        "context_window_tokens": window,
        "threshold_l1": float(raw.get("threshold_l1", 0.40)),
        "threshold_l2": float(raw.get("threshold_l2", 0.60)),
        "threshold_l3": float(raw.get("threshold_l3", 0.80)),
        "hysteresis_ratio": float(raw.get("hysteresis_ratio", 0.08)),
        "floor_ratio_l1": float(raw.get("floor_ratio_l1", 0.45)),
        "floor_ratio_l2": float(raw.get("floor_ratio_l2", 0.85)),
        "floor_ratio_l3": float(raw.get("floor_ratio_l3", 0.95)),
        "deviation_max": float(raw.get("deviation_max", 0.15)),
        "acm_cooldown_sec": float(raw.get("acm_cooldown_sec", 120)),
        "acm_same_tier_require_topic_change": bool(
            raw.get("acm_same_tier_require_topic_change", True)
        ),
        "min_fill_for_acm": float(raw.get("min_fill_for_acm", 0.28)),
        "acm_low_fill_policy": str(raw.get("acm_low_fill_policy", "reject")),
        "hang_max_sec": float(raw.get("hang_max_sec", 90)),
        "emergency_truncate_on_hang": bool(raw.get("emergency_truncate_on_hang", True)),
        "commit_only_on_breakpoint": bool(raw.get("commit_only_on_breakpoint", True)),
        "dream_respects_context_epoch": bool(raw.get("dream_respects_context_epoch", True)),
        "boundary_model": str(raw.get("boundary_model", "qwen-turbo")),
        "summarize_model": str(raw.get("summarize_model", "qwen3.5-35b-a3b")),
        "recall_topk": int(raw.get("recall_topk", 3)),
        "recall_max_tokens": int(raw.get("recall_max_tokens", 800)),
        "recall_min_score": float(raw.get("recall_min_score", 0.35)),
        "recall_block_after_unload_sec": float(raw.get("recall_block_after_unload_sec", 60)),
        "session_memory_dir": str(
            raw.get("session_memory_dir", "agent/nanobot_workspace/memory/session_memory")
        ),
        "hot_recent_turns": int(raw.get("hot_recent_turns", 2)),
        "idle_compact_after_minutes": int(nb.get("idle_compact_after_minutes", 10)),
    }


def _load_prompts() -> dict[str, Any]:
    with PROMPT_YAML_PATH.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data.get("context_compress") or {}


def get_session_state(session_key: str) -> SessionCompressState:
    """获取或创建会话压缩状态。"""
    key = (session_key or "default").strip() or "default"
    with _states_lock:
        if key not in _states:
            _states[key] = SessionCompressState(session_key=key)
        return _states[key]


def clear_session_state(session_key: str | None = None) -> None:
    """测试用：清空状态。"""
    with _states_lock:
        if session_key is None:
            _states.clear()
        else:
            _states.pop(session_key, None)


def estimate_tokens(text: str) -> int:
    """粗估 token：中文约 1.5 字/token。"""
    if not text:
        return 0
    cn = len(re.findall(r"[\u4e00-\u9fff]", text))
    other = max(0, len(text) - cn)
    return max(1, int(cn / 1.5 + other / 4))


def estimate_messages_tokens(messages: list[MessageTurn] | list[dict[str, Any]]) -> int:
    """估算消息列表 token。"""
    total = 0
    for m in messages:
        if isinstance(m, MessageTurn):
            total += estimate_tokens(m.content) + 4
        else:
            total += estimate_tokens(str(m.get("content", ""))) + 4
    return total


def compute_fill_ratio(
    messages: list[MessageTurn] | list[dict[str, Any]],
    *,
    window_tokens: int | None = None,
) -> float:
    """计算窗口填充率。"""
    cfg = load_context_compress_config()
    window = int(window_tokens or cfg["context_window_tokens"])
    if window <= 0:
        return 0.0
    return min(1.0, estimate_messages_tokens(messages) / float(window))


def _tier_from_fill(fill: float, cfg: dict[str, Any]) -> str:
    if fill >= cfg["threshold_l3"]:
        return "C3"
    if fill >= cfg["threshold_l2"]:
        return "C2"
    if fill >= cfg["threshold_l1"]:
        return "C1"
    return "C0"


def _floor_for_tier(tier: str, cfg: dict[str, Any]) -> float:
    return {
        "C1": cfg["floor_ratio_l1"],
        "C2": cfg["floor_ratio_l2"],
        "C3": cfg["floor_ratio_l3"],
    }.get(tier, cfg["floor_ratio_l1"])


def clamp_compression_ratio(agent_rate: float | None, tier: str, cfg: dict[str, Any]) -> float:
    """自判比率与兜底偏差过大则钳制到兜底。"""
    floor = _floor_for_tier(tier, cfg)
    if agent_rate is None:
        return floor
    rate = float(agent_rate)
    if abs(rate - floor) > float(cfg["deviation_max"]):
        return floor
    return max(0.05, min(0.99, rate))


def extract_facts_pin(text: str) -> dict[str, list[str]]:
    """规则抽取结构化事实钉扎。"""
    pins: dict[str, list[str]] = {}
    for name, pat in _FACTS_PATTERNS:
        found: list[str] = []
        for m in pat.finditer(text or ""):
            val = m.group(1) if m.lastindex else m.group(0)
            if val and val not in found:
                found.append(val)
        if found:
            pins[name] = found[:20]
    return pins


def merge_facts_pin(base: dict[str, list[str]], extra: dict[str, list[str]]) -> dict[str, list[str]]:
    """合并 facts_pin。"""
    out: dict[str, list[str]] = {k: list(v) for k, v in (base or {}).items()}
    for k, vals in (extra or {}).items():
        cur = out.setdefault(k, [])
        for v in vals:
            if v not in cur:
                cur.append(v)
    return out


def detect_topic_changed(
    *,
    prev_topic_sig: str,
    new_topic_sig: str,
    prev_intent_type: str,
    new_intent_type: str,
) -> bool:
    """确定性话题切换信号；默认未切换。"""
    if new_topic_sig and prev_topic_sig and new_topic_sig != prev_topic_sig:
        return True
    if (
        new_intent_type
        and prev_intent_type
        and new_intent_type != prev_intent_type
        and new_intent_type not in ("", "none")
    ):
        return True
    return False


def build_topic_signature(task: str = "", slots: dict[str, Any] | None = None) -> str:
    """由任务与槽位主键生成话题签名。"""
    slot_keys = ",".join(sorted((slots or {}).keys()))
    return f"{(task or '').strip()}|{slot_keys}"


def _tier_rank(tier: str) -> int:
    return {"C0": 0, "C1": 1, "C2": 2, "C3": 3}.get(tier, 0)


def _normalize_messages(
    messages: list[MessageTurn] | list[dict[str, Any]],
) -> list[MessageTurn]:
    out: list[MessageTurn] = []
    for i, m in enumerate(messages):
        if isinstance(m, MessageTurn):
            out.append(MessageTurn(role=m.role, content=m.content, turn_id=m.turn_id or i))
        else:
            out.append(
                MessageTurn(
                    role=str(m.get("role", "user")),
                    content=str(m.get("content", "")),
                    turn_id=int(m.get("turn_id", i)),
                )
            )
    return out


def update_fill_from_messages(
    session_key: str,
    messages: list[MessageTurn] | list[dict[str, Any]],
) -> float:
    """更新 fill，并在达硬阈值时产生压缩意图。"""
    cfg = load_context_compress_config()
    if not cfg["enabled"]:
        return 0.0
    state = get_session_state(session_key)
    fill = compute_fill_ratio(messages, window_tokens=cfg["context_window_tokens"])
    with state.lock:
        state.fill_ratio = fill
        turns = _normalize_messages(messages)
        if state.pending is None:
            state.committed.messages = turns
        target = _tier_from_fill(fill, cfg)
        if target != "C0" and _tier_rank(target) > _tier_rank(state.current_tier):
            if not state.pending_intent:
                state.pending_intent = True
                state.pending_since = time.monotonic()
                state.pending_target_tier = target
    return fill


def request_acm_compress(
    session_key: str,
    *,
    suggested_ratio: float | None = None,
    topic_sig: str = "",
    intent_type: str = "",
    target_tier: str | None = None,
) -> dict[str, Any]:
    """ACM 入口：门禁通过后排队，立即返回。"""
    cfg = load_context_compress_config()
    if not cfg["enabled"]:
        return {"status": "disabled", "queued": False}
    state = get_session_state(session_key)
    now = time.monotonic()
    with state.lock:
        fill = state.fill_ratio
        if state.last_acm_at and (now - state.last_acm_at) < cfg["acm_cooldown_sec"]:
            return {"status": "rejected", "reason": "cooldown", "queued": False, "fill": fill}
        if fill < cfg["min_fill_for_acm"]:
            policy = cfg["acm_low_fill_policy"]
            if policy == "ack_only":
                return {
                    "status": "ack_only",
                    "reason": "low_fill",
                    "queued": False,
                    "fill": fill,
                }
            return {"status": "rejected", "reason": "low_fill", "queued": False, "fill": fill}
        topic_changed = detect_topic_changed(
            prev_topic_sig=state.last_topic_sig,
            new_topic_sig=topic_sig or state.last_topic_sig,
            prev_intent_type=state.last_intent_type,
            new_intent_type=intent_type or state.last_intent_type,
        )
        tier = target_tier or _tier_from_fill(max(fill, cfg["threshold_l1"]), cfg)
        if tier == "C0":
            tier = "C1"
        same_tier = _tier_rank(tier) <= _tier_rank(state.current_tier)
        if (
            cfg["acm_same_tier_require_topic_change"]
            and same_tier
            and state.current_tier != "C0"
            and not topic_changed
        ):
            return {
                "status": "rejected",
                "reason": "same_tier_no_topic_change",
                "queued": False,
                "fill": fill,
                "tier": state.current_tier,
            }
        if topic_sig:
            state.last_topic_sig = topic_sig
        if intent_type:
            state.last_intent_type = intent_type
        state.pending_intent = True
        state.pending_since = now
        state.pending_target_tier = tier
        state.last_acm_at = now
        state.compress_jobs += 1
        job_id = state.compress_jobs

    _schedule_compress_worker(session_key, suggested_ratio=suggested_ratio)
    _trace("context_compress.acm_queued", session_key=session_key, tier=tier, fill=fill, job_id=job_id)
    return {
        "status": "queued",
        "queued": True,
        "tier": tier,
        "fill": fill,
        "job_id": job_id,
        "message": "压缩已排队，不阻塞本轮业务工具",
    }


def _schedule_compress_worker(
    session_key: str,
    *,
    suggested_ratio: float | None = None,
) -> None:
    """后台 Worker：意图后边界检测 → 压缩 → 写 pending。"""

    def _run() -> None:
        try:
            run_compress_job(session_key, suggested_ratio=suggested_ratio)
        except Exception as exc:  # noqa: BLE001
            _trace("context_compress.worker_error", session_key=session_key, error=str(exc))

    t = threading.Thread(target=_run, name=f"compress-{session_key[:24]}", daemon=True)
    t.start()


def rule_boundary_safe(*, has_open_tool: bool = False, tool_batch_done: bool = True) -> bool | None:
    """规则断点：明确安全/不安全；模糊返回 None。"""
    if has_open_tool:
        return False
    if tool_batch_done:
        return True
    return None


def llm_boundary_check(recent_summary: str, tier: str) -> bool:
    """模糊时调用 boundary_model；失败则偏保守 False。"""
    prompts = _load_prompts()
    system = str(prompts.get("boundary_system", "")).strip()
    user_t = str(prompts.get("boundary_user_template", "")).strip()
    user = user_t.format(tier=tier, recent_summary=recent_summary[:1500])
    cfg = load_context_compress_config()
    raw = _call_llm_json(system, user, model=cfg["boundary_model"])
    if not isinstance(raw, dict):
        return False
    return bool(raw.get("safe"))


def run_compress_job(
    session_key: str,
    *,
    suggested_ratio: float | None = None,
    tool_batch_done: bool = True,
    has_open_tool: bool = False,
    force_emergency: bool = False,
) -> dict[str, Any]:
    """有意图后：边界检测 → L1/L2/L3 或 Emergency；结果写入 pending。"""
    cfg = load_context_compress_config()
    state = get_session_state(session_key)
    with state.lock:
        if not state.pending_intent and not force_emergency:
            return {"status": "skipped", "reason": "no_intent"}
        tier = state.pending_target_tier or "C1"
        messages = list(state.committed.messages)
        facts = dict(state.committed.facts_pin)
        pending_since = state.pending_since or time.monotonic()
        fill = state.fill_ratio

    hung = (time.monotonic() - pending_since) >= cfg["hang_max_sec"]
    next_hard = fill >= cfg["threshold_l3"] and tier != "C3"
    if force_emergency or (cfg["emergency_truncate_on_hang"] and (hung or next_hard)):
        snap = emergency_compact(messages, facts_pin=facts, tier=tier, cfg=cfg)
        return _write_pending(state, snap, emergency=True)

    with state.lock:
        state.boundary_calls += 1
    safe = rule_boundary_safe(has_open_tool=has_open_tool, tool_batch_done=tool_batch_done)
    if safe is None:
        recent = "\n".join(f"{m.role}: {m.content[:200]}" for m in messages[-6:])
        safe = llm_boundary_check(recent, tier)
    if not safe:
        _trace("context_compress.hang_wait", session_key=session_key, tier=tier)
        return {"status": "hanging", "reason": "unsafe_boundary"}

    ratio = clamp_compression_ratio(suggested_ratio, tier, cfg)
    if tier == "C1":
        snap = compress_l1(messages, facts_pin=facts, ratio=ratio, cfg=cfg)
    elif tier == "C2":
        snap = compress_l2(
            messages, facts_pin=facts, ratio=ratio, cfg=cfg, session_key=session_key
        )
    else:
        snap = compress_l3(
            messages, facts_pin=facts, ratio=ratio, cfg=cfg, session_key=session_key
        )
    return _write_pending(state, snap, emergency=False)


def _write_pending(
    state: SessionCompressState,
    snap: ContextSnapshot,
    *,
    emergency: bool,
) -> dict[str, Any]:
    with state.lock:
        snap.epoch = state.context_epoch + 1
        state.pending = snap
        state.pending_intent = False
        state.pending_since = None
    _trace(
        "context_compress.pending_ready",
        session_key=state.session_key,
        tier=snap.tier,
        emergency=emergency,
        epoch=snap.epoch,
    )
    return {
        "status": "pending_ready",
        "tier": snap.tier,
        "emergency": emergency,
        "epoch": snap.epoch,
    }


def emergency_compact(
    messages: list[MessageTurn],
    *,
    facts_pin: dict[str, list[str]],
    tier: str,
    cfg: dict[str, Any],
) -> ContextSnapshot:
    """无 LLM：规则 L1 + 截断最旧 cold。"""
    hot_n = int(cfg["hot_recent_turns"])
    hot = messages[-hot_n:] if len(messages) > hot_n else list(messages)
    cold = messages[:-hot_n] if len(messages) > hot_n else []
    cold = _rule_drop_low_info(cold)
    keep = max(1, int(len(cold) * 0.3)) if cold else 0
    cold = cold[-keep:] if keep else []
    return ContextSnapshot(
        messages=cold + hot,
        facts_pin=dict(facts_pin),
        summary="[emergency_compact]",
        tier=tier if _tier_rank(tier) >= 1 else "C1",
    )


def _rule_drop_low_info(messages: list[MessageTurn]) -> list[MessageTurn]:
    kept: list[MessageTurn] = []
    for m in messages:
        text = (m.content or "").strip()
        if not text:
            continue
        if len(text) < 8 and any(x in text for x in _LOW_INFO_MARKERS):
            continue
        if m.role == "tool" and len(text) > 2000:
            text = text[:800] + "\n...\n" + text[-400:]
            kept.append(MessageTurn(role=m.role, content=text, turn_id=m.turn_id))
            continue
        kept.append(m)
    return kept


def compress_l1(
    messages: list[MessageTurn],
    *,
    facts_pin: dict[str, list[str]],
    ratio: float,
    cfg: dict[str, Any],
) -> ContextSnapshot:
    """L1 规则抽取压缩。"""
    hot_n = int(cfg["hot_recent_turns"])
    hot = messages[-hot_n:] if len(messages) > hot_n else list(messages)
    cold = messages[:-hot_n] if len(messages) > hot_n else []
    cold = _rule_drop_low_info(cold)
    keep_ratio = max(0.05, 1.0 - ratio)
    keep_n = max(0, int(len(cold) * keep_ratio))
    cold = cold[-keep_n:] if keep_n else []
    return ContextSnapshot(
        messages=cold + hot,
        facts_pin=dict(facts_pin),
        summary="",
        tier="C1",
    )


def compress_l2(
    messages: list[MessageTurn],
    *,
    facts_pin: dict[str, list[str]],
    ratio: float,
    cfg: dict[str, Any],
    session_key: str,
) -> ContextSnapshot:
    """L2：先 facts_pin，再摘要叙事 cold。"""
    hot_n = int(cfg["hot_recent_turns"])
    hot = messages[-hot_n:] if len(messages) > hot_n else list(messages)
    cold = messages[:-hot_n] if len(messages) > hot_n else []
    cold_text = "\n".join(f"{m.role}: {m.content}" for m in cold)
    pins = merge_facts_pin(facts_pin, extract_facts_pin(cold_text))
    narrative = re.sub(r"\d+(?:\.\d+)?", "[NUM]", cold_text)
    summary = _summarize_cold(narrative, pins, ratio, cfg)
    state = get_session_state(session_key)
    event = {
        "type": "l2_summary",
        "dream_candidate": True,
        "summary": summary,
        "facts_pin": pins,
        "turn_range": [cold[0].turn_id if cold else 0, cold[-1].turn_id if cold else 0],
        "ts": time.time(),
    }
    with state.lock:
        state.history_events.append(event)
    _append_history_jsonl(session_key, event)
    summary_msg = MessageTurn(role="system", content=f"[会话摘要]\n{summary}", turn_id=-1)
    return ContextSnapshot(
        messages=[summary_msg] + hot,
        facts_pin=pins,
        summary=summary,
        tier="C2",
    )


def compress_l3(
    messages: list[MessageTurn],
    *,
    facts_pin: dict[str, list[str]],
    ratio: float,
    cfg: dict[str, Any],
    session_key: str,
) -> ContextSnapshot:
    """L3：先 L2 摘要，再卸载到 session_memory。"""
    snap = compress_l2(
        messages,
        facts_pin=facts_pin,
        ratio=max(ratio, cfg["floor_ratio_l2"]),
        cfg=cfg,
        session_key=session_key,
    )
    state = get_session_state(session_key)
    chunk = {
        "session_key": session_key,
        "text": snap.summary or "",
        "facts_pin": snap.facts_pin,
        "turn_range": [0, max((m.turn_id for m in messages), default=0)],
        "summary_ref": "epoch_pending",
        "context_epoch": state.context_epoch + 1,
        "ts": time.time(),
    }
    with state.lock:
        state.vector_chunks.append(chunk)
        state.last_unload_at = time.monotonic()
    _persist_session_chunk(session_key, chunk, cfg)
    ref = {
        "summary_ref": chunk["summary_ref"],
        "turn_range": chunk["turn_range"],
        "context_epoch": chunk["context_epoch"],
    }
    pointer = MessageTurn(
        role="system",
        content=f"[已卸载会话记忆 ref={ref['summary_ref']} turn_range={ref['turn_range']}]",
        turn_id=-2,
    )
    hot = [m for m in snap.messages if m.role != "system" or not m.content.startswith("[会话摘要]")]
    return ContextSnapshot(
        messages=[pointer] + hot[-int(cfg["hot_recent_turns"]) :],
        facts_pin=snap.facts_pin,
        summary=snap.summary,
        tier="C3",
        unloaded_refs=[ref],
    )


def _summarize_cold(
    narrative: str,
    pins: dict[str, list[str]],
    ratio: float,
    cfg: dict[str, Any],
) -> str:
    """调用摘要模型；不可用时做规则截断。"""
    if not narrative.strip():
        return ""
    prompts = _load_prompts()
    system = str(prompts.get("summarize_system", "")).strip()
    user_t = str(prompts.get("summarize_user_template", "")).strip()
    user = user_t.format(
        target_ratio=ratio,
        facts_pin=json.dumps(pins, ensure_ascii=False),
        cold_text=narrative[:6000],
    )
    text = _call_llm_text(system, user, model=cfg["summarize_model"])
    if text:
        return text.strip()
    keep = max(200, int(len(narrative) * (1.0 - ratio)))
    return narrative[:keep]


def commit_pending_if_ready(session_key: str, *, at_breakpoint: bool = True) -> bool:
    """断点/回合间隙：将 pending 晋升为 committed。"""
    cfg = load_context_compress_config()
    state = get_session_state(session_key)
    with state.lock:
        if state.pending is None:
            return False
        if cfg["commit_only_on_breakpoint"] and not at_breakpoint:
            return False
        snap = state.pending
        state.committed = snap
        state.pending = None
        state.context_epoch = snap.epoch
        state.current_tier = snap.tier
        state.last_c_tier_at = time.monotonic()
    _trace(
        "context_compress.committed",
        session_key=session_key,
        epoch=snap.epoch,
        tier=snap.tier,
    )
    _write_session_meta(session_key, state)
    return True


def get_committed_messages(session_key: str) -> list[dict[str, str]]:
    """主路径唯读 committed。"""
    state = get_session_state(session_key)
    with state.lock:
        msgs = list(state.committed.messages)
        pins = dict(state.committed.facts_pin)
    out = [{"role": m.role, "content": m.content} for m in msgs]
    if pins:
        out.insert(
            0,
            {
                "role": "system",
                "content": f"[facts_pin]{json.dumps(pins, ensure_ascii=False)}",
            },
        )
    return out


def check_hang_and_emergency(session_key: str) -> dict[str, Any] | None:
    """回合间隙检查挂起超时，触发 Emergency。"""
    cfg = load_context_compress_config()
    state = get_session_state(session_key)
    with state.lock:
        if not state.pending_intent or state.pending_since is None:
            return None
        elapsed = time.monotonic() - state.pending_since
        fill = state.fill_ratio
        need = elapsed >= cfg["hang_max_sec"] or fill >= cfg["threshold_l3"]
    if not need:
        return None
    return run_compress_job(session_key, force_emergency=True)


def should_skip_dream_idle(session_key: str) -> bool:
    """Dream/idle：若近期已做 C 档压缩则跳过直播窗二次摘要。"""
    cfg = load_context_compress_config()
    if not cfg["dream_respects_context_epoch"]:
        return False
    state = get_session_state(session_key)
    with state.lock:
        if state.last_c_tier_at <= 0:
            return False
        idle_sec = cfg["idle_compact_after_minutes"] * 60
        return (time.monotonic() - state.last_c_tier_at) < idle_sec


def get_dream_candidates(session_key: str) -> list[dict[str, Any]]:
    """供 Dream 合并 MEMORY 的候选事件。"""
    state = get_session_state(session_key)
    with state.lock:
        return [e for e in state.history_events if e.get("dream_candidate")]


def recall_unloaded_memory(session_key: str, query: str) -> dict[str, Any]:
    """两段召回协议。"""
    cfg = load_context_compress_config()
    state = get_session_state(session_key)
    now = time.monotonic()
    with state.lock:
        if state.last_unload_at and (now - state.last_unload_at) < cfg[
            "recall_block_after_unload_sec"
        ]:
            return {
                "status": "blocked",
                "reason": "recall_block_after_unload",
                "chunks": [],
            }
        chunks = list(state.vector_chunks)

    scored: list[tuple[float, dict[str, Any]]] = []
    q = (query or "").strip()
    for ch in chunks:
        text = str(ch.get("text", ""))
        score = _overlap_score(q, text)
        if score >= cfg["recall_min_score"]:
            scored.append((score, ch))
    scored.sort(key=lambda x: x[0], reverse=True)
    top = [c for _, c in scored[: cfg["recall_topk"]]]
    packed = _pack_chunks(top, cfg["recall_max_tokens"])
    if packed:
        _trace("context_compress.recall_stage1", session_key=session_key, n=len(packed))
        return {"status": "ok", "stage": 1, "chunks": packed}

    if not _has_backref_hint(q):
        return {"status": "empty", "stage": 1, "chunks": []}
    events = _read_history_by_hints(session_key, q, cfg["recall_max_tokens"])
    _trace("context_compress.recall_stage2", session_key=session_key, n=len(events))
    return {"status": "ok" if events else "empty", "stage": 2, "chunks": events}


def _overlap_score(query: str, text: str) -> float:
    if not query or not text:
        return 0.0
    q_tokens = set(re.findall(r"[\u4e00-\u9fff]{2,}|\w+", query.lower()))
    t_tokens = set(re.findall(r"[\u4e00-\u9fff]{2,}|\w+", text.lower()))
    if not q_tokens:
        return 0.0
    return len(q_tokens & t_tokens) / max(1, len(q_tokens))


def _has_backref_hint(query: str) -> bool:
    return any(h in (query or "") for h in _BACKREF_HINTS)


def _pack_chunks(chunks: list[dict[str, Any]], max_tokens: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    used = 0
    for ch in chunks:
        text = str(ch.get("text", ""))
        t = estimate_tokens(text)
        if used + t > max_tokens:
            remain = max_tokens - used
            if remain <= 20:
                break
            text = text[: remain * 2]
            ch = dict(ch)
            ch["text"] = text
            out.append(ch)
            break
        out.append(ch)
        used += t
    return out


def _persist_session_chunk(session_key: str, chunk: dict[str, Any], cfg: dict[str, Any]) -> None:
    root = Path(cfg["session_memory_dir"])
    if not root.is_absolute():
        root = PROJECT_ROOT / root
    root.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^\w\-.:@]+", "_", session_key)[:120]
    path = root / f"{safe}.jsonl"
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(chunk, ensure_ascii=False) + "\n")


def _history_path(_session_key: str) -> Path:
    mem = PROJECT_ROOT / "agent" / "nanobot_workspace" / "memory"
    mem.mkdir(parents=True, exist_ok=True)
    return mem / "history.jsonl"


def _append_history_jsonl(session_key: str, event: dict[str, Any]) -> None:
    path = _history_path(session_key)
    row = dict(event)
    row["session_key"] = session_key
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _read_history_by_hints(session_key: str, query: str, max_tokens: int) -> list[dict[str, Any]]:
    path = _history_path(session_key)
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if obj.get("session_key") and obj.get("session_key") != session_key:
                continue
            text = str(obj.get("summary") or obj.get("text") or "")
            if _overlap_score(query, text) > 0 or obj.get("dream_candidate"):
                rows.append(obj)
    rows = rows[-5:]
    packed: list[dict[str, Any]] = []
    used = 0
    for r in reversed(rows):
        text = str(r.get("summary") or r.get("text") or "")
        t = estimate_tokens(text)
        if used + t > max_tokens:
            break
        packed.append({"text": text, "turn_range": r.get("turn_range"), "source": "history"})
        used += t
    return list(reversed(packed))


def _write_session_meta(session_key: str, state: SessionCompressState) -> None:
    mem = PROJECT_ROOT / "agent" / "nanobot_workspace" / "memory"
    mem.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^\w\-.:@]+", "_", session_key)[:120]
    path = mem / f"context_meta_{safe}.json"
    data = {
        "session_key": session_key,
        "context_epoch": state.context_epoch,
        "current_tier": state.current_tier,
        "last_c_tier_at": state.last_c_tier_at,
        "dream_respects_context_epoch": True,
    }
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _call_llm_text(system: str, user: str, *, model: str) -> str:
    """同步调用 AGICTO；失败或超时返回空串。"""
    try:
        import os
        import socket

        from nanobot_config import build_traced_openai_client, load_project_config

        rag = load_project_config().get("rag_qa") or {}
        api_key = os.getenv("DEV_AGI_API_KEY") or rag.get("dev_agi_api_key")
        base_url = os.getenv("DEV_AGI_URL") or rag.get("dev_agi_url")
        if not api_key or not base_url:
            return ""
        # 压缩路径不得长时间阻塞 Worker
        old_timeout = socket.getdefaulttimeout()
        socket.setdefaulttimeout(8.0)
        try:
            client = build_traced_openai_client(api_key=str(api_key), base_url=str(base_url))
            resp = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                temperature=0.1,
                max_tokens=1024,
                timeout=8.0,
            )
            return str(resp.choices[0].message.content or "")
        finally:
            socket.setdefaulttimeout(old_timeout)
    except Exception:
        return ""


def _call_llm_json(system: str, user: str, *, model: str) -> dict[str, Any] | None:
    text = _call_llm_text(system, user, model=model)
    if not text:
        return None
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            return None
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            return None


def _trace(event: str, **kwargs: Any) -> None:
    try:
        from nanobot_config import pipeline_trace

        pipeline_trace(event, **kwargs)
    except Exception:
        pass
    try:
        from nanobot_config import _start_langfuse_span, is_langfuse_enabled

        if is_langfuse_enabled():
            with _start_langfuse_span(event):
                pass
    except Exception:
        pass


def on_turn_breakpoint(session_key: str, messages: list[dict[str, Any]] | None = None) -> None:
    """主路径回合间隙：更新 fill、检查 hang、尝试 commit。"""
    if messages is not None:
        update_fill_from_messages(session_key, messages)
    check_hang_and_emergency(session_key)
    state = get_session_state(session_key)
    with state.lock:
        has_pending = state.pending is not None
        has_intent = state.pending_intent
    if has_pending:
        commit_pending_if_ready(session_key, at_breakpoint=True)
    elif has_intent:
        _schedule_compress_worker(session_key)
