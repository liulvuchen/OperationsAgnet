# -*- coding: utf-8 -*-
"""意图规则加载与方案二渐进置信度漏斗：config/intent_rules.yaml + config/config.toml。"""

from __future__ import annotations

import calendar
import json
import logging
import re
import tomllib
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from project_paths import CONFIG_TOML_PATH, INTENT_RULES_PATH, PROJECT_ROOT

logger = logging.getLogger(__name__)

# bge-m3 懒加载缓存；模块重载时用 try/except NameError 安全读取
_BGE_MODEL: Any = None

# 安全 / 上下文 pattern 编译缓存
_security_pattern_cache: dict[str, tuple[re.Pattern[str], ...]] = {}

# 挖掘 bucket → yaml 字段映射（确定性合并目标）
_BUCKET_MERGE_FIELDS: dict[str, tuple[str, str]] = {
    "weather": ("layer1", "weather_hints"),
    "map": ("layer1", "map_hints"),
    "ops_hard": ("layer1", "ops_hard_hints"),
    "sql": ("layer2", "sql_keywords"),
    "rag": ("layer2", "rag_keywords"),
    "report_exclusive": ("layer2", "report_exclusive_markers"),
}

# 上下文轻量分类默认 prompt（prompt.yaml 未配置时使用）
_DEFAULT_INTENT_CONTEXT_SYSTEM = (
    "你是意图上下文分类器。根据对话状态与用户新消息，判断是延续上一轮任务还是新意图。"
    "只输出 JSON："
    '{"action":"continue|new","intent":"ops_sql|ops_rag|ops_mixed|weather|map|ops|clarify",'
    '"merged_question":"合并后的完整问句","slots":{}}'
)

# 规则挖掘 flash 分类默认 prompt
_DEFAULT_MINE_CLASSIFY_SYSTEM = (
    "你是运营意图词表挖掘助手。对候选短语分类并输出 JSON 数组，每项："
    '{"phrase":"...", "bucket":"weather|map|ops_hard|sql|rag|report_exclusive|mixed_signal|reject",'
    '"reason":"..."}。reject 表示歧义或与安全词冲突。'
)


def _as_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (list, tuple)):
        return tuple(str(x) for x in value if str(x).strip())
    return (str(value),)


@lru_cache(maxsize=1)
def _load_raw(mtime: float) -> dict[str, Any]:
    with INTENT_RULES_PATH.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data if isinstance(data, dict) else {}


def load_intent_rules() -> dict[str, Any]:
    """读取意图规则；按文件 mtime 缓存。"""
    if not INTENT_RULES_PATH.is_file():
        return {}
    return _load_raw(INTENT_RULES_PATH.stat().st_mtime)


def invalidate_intent_rules_cache() -> None:
    """测试或热更新时清空缓存。"""
    _load_raw.cache_clear()
    _security_pattern_cache.clear()
    _load_config_toml.cache_clear()


def layer1() -> dict[str, Any]:
    return load_intent_rules().get("layer1") or {}


def layer2() -> dict[str, Any]:
    return load_intent_rules().get("layer2") or {}


def policy() -> dict[str, Any]:
    return load_intent_rules().get("policy") or {}


def security() -> dict[str, Any]:
    """L0 安全 Guard 词表（与 prompt_guard 协同，yaml 为唯一迭代入口）。"""
    raw = load_intent_rules().get("security") or {}
    return raw if isinstance(raw, dict) else {}


def layer2_context() -> dict[str, Any]:
    """上下文层：省略词、意图原型句等。"""
    raw = load_intent_rules().get("layer2_context") or {}
    return raw if isinstance(raw, dict) else {}


def _compile_security_patterns(key: str) -> tuple[re.Pattern[str], ...]:
    if key in _security_pattern_cache:
        return _security_pattern_cache[key]
    raw_list = security().get(key) or []
    patterns: list[re.Pattern[str]] = []
    for item in raw_list:
        text = str(item or "").strip()
        if text:
            patterns.append(re.compile(text, re.I))
    tpl = tuple(patterns)
    _security_pattern_cache[key] = tpl
    return tpl


def security_jailbreak_patterns() -> tuple[re.Pattern[str], ...]:
    return _compile_security_patterns("jailbreak_patterns")


def security_sensitive_patterns() -> tuple[re.Pattern[str], ...]:
    return _compile_security_patterns("sensitive_patterns")


def security_whitelist_patterns() -> tuple[re.Pattern[str], ...]:
    return _compile_security_patterns("whitelist_patterns")


def security_injection_risk_patterns() -> tuple[re.Pattern[str], ...]:
    return _compile_security_patterns("injection_risk_patterns")


def security_leak_patterns() -> tuple[re.Pattern[str], ...]:
    return _compile_security_patterns("leak_patterns")


def security_medium_risk_patterns() -> tuple[re.Pattern[str], ...]:
    return _compile_security_patterns("medium_risk_patterns")


def ellipsis_hints() -> tuple[str, ...]:
    return _as_tuple(layer2_context().get("ellipsis_hints"))


def intent_prototypes() -> list[dict[str, str]]:
    raw = layer2_context().get("prototypes") or []
    out: list[dict[str, str]] = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        if not isinstance(item, dict):
            continue
        intent = str(item.get("intent") or "").strip()
        text = str(item.get("text") or "").strip()
        if intent and text:
            out.append({"intent": intent, "text": text})
    return out


def layer1_pattern(name: str) -> re.Pattern[str] | None:
    """Layer1 扩展正则（如 weather_wind_grade、map_nearby_km）。"""
    patterns = layer1().get("patterns") or {}
    raw = str(patterns.get(name) or "").strip()
    if not raw:
        return None
    return re.compile(raw, re.I)


def weather_hints() -> tuple[str, ...]:
    return _as_tuple(layer1().get("weather_hints"))


def map_hints() -> tuple[str, ...]:
    return _as_tuple(layer1().get("map_hints"))


def ops_hard_hints() -> tuple[str, ...]:
    return _as_tuple(layer1().get("ops_hard_hints"))


def ops_soft_hints() -> tuple[str, ...]:
    return _as_tuple(layer1().get("ops_soft_hints"))


def address_pattern() -> re.Pattern[str]:
    raw = str(layer1().get("address_pattern") or "").strip()
    return re.compile(raw or r"(?:\d+号|[\u4e00-\u9fff]{1,12}(?:路|街|巷|弄|公路|大道))")


def city_name_pattern() -> re.Pattern[str]:
    raw = str(layer1().get("city_name_pattern") or "").strip()
    return re.compile(
        raw
        or r"(北京|上海|天津|重庆|广州|深圳|杭州|南京|苏州|成都|武汉|西安|郑州|"
        r"长沙|青岛|厦门|福州|合肥|南昌|昆明|贵阳|南宁|海口|沈阳|大连|长春|"
        r"哈尔滨|石家庄|太原|济南|宁波|无锡|温州|佛山|东莞|珠海|"
        r"[\u4e00-\u9fff]{2,8}(?:市|县|区))"
    )


def sql_keywords() -> tuple[str, ...]:
    return _as_tuple(layer2().get("sql_keywords"))


def rag_keywords() -> tuple[str, ...]:
    return _as_tuple(layer2().get("rag_keywords"))


def report_exclusive_markers() -> tuple[str, ...]:
    return _as_tuple(layer2().get("report_exclusive_markers"))


def data_category_markers() -> dict[str, tuple[str, ...]]:
    """data_category → 触发词表（与向量库元数据类别对齐）"""
    raw = layer2().get("data_category_markers") or {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, tuple[str, ...]] = {}
    for cat, markers in raw.items():
        key = str(cat).strip()
        if not key:
            continue
        out[key] = _as_tuple(markers)
    return out


def data_category_rag_hints() -> dict[str, str]:
    """类别 → RAG 检索路径提示"""
    raw = layer2().get("data_category_rag_hints") or {}
    if not isinstance(raw, dict):
        return {}
    return {str(k).strip(): str(v).strip() for k, v in raw.items() if str(k).strip()}


def data_domain_markers() -> dict[str, tuple[str, ...]]:
    """data_domain → 触发词表（与向量库元数据领域对齐）"""
    raw = layer2().get("data_domain_markers") or {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, tuple[str, ...]] = {}
    for domain, markers in raw.items():
        key = str(domain).strip()
        if not key:
            continue
        out[key] = _as_tuple(markers)
    return out


def data_domain_rag_hints() -> dict[str, str]:
    """领域 → RAG 检索路径提示"""
    raw = layer2().get("data_domain_rag_hints") or {}
    if not isinstance(raw, dict):
        return {}
    return {str(k).strip(): str(v).strip() for k, v in raw.items() if str(k).strip()}


def category_sales_aggregate_markers() -> tuple[str, ...]:
    """类目汇总强触发词"""
    return _as_tuple(layer2().get("category_sales_aggregate_markers"))


def category_sales_aggregate_metrics() -> tuple[str, ...]:
    """类目汇总配套指标词"""
    return _as_tuple(layer2().get("category_sales_aggregate_metrics"))


def is_sku_or_barcode_primary(question: str) -> bool:
    """SKU/条码主诉求（类目汇总不应覆盖）"""
    q = str(question or "").strip()
    if not q:
        return False
    if sku_code_re().search(q) or barcode_re().search(q):
        return True
    # 明确单品热销且无类目词
    if any(m in q for m in ("商品热销", "商品列表")) and "类目" not in q:
        return True
    return False


def is_category_sales_aggregate(question: str) -> bool:
    """
    是否为商品类目汇总意图（一级/二级/任意类目销售汇总等）。
    命中后应强制 data_domain=商品分类销售，并关闭 BM25。
    """
    q = str(question or "").strip()
    if not q or is_sku_or_barcode_primary(q):
        return False
    for marker in category_sales_aggregate_markers():
        if marker and marker in q:
            return True
    # 「类目」+ 汇总类指标
    if "类目" in q and any(m in q for m in category_sales_aggregate_metrics()):
        return True
    # 已能推断为商品分类销售领域
    if infer_data_domain(q) == "商品分类销售":
        return True
    return False


def resolve_rag_data_domain(question: str) -> str | None:
    """
    解析 RAG 用 data_domain；类目汇总意图强制商品分类销售，
    避免落入商品销售 CSV 池。
    """
    q = str(question or "").strip()
    if not q:
        return None
    if is_category_sales_aggregate(q):
        return "商品分类销售"
    return infer_data_domain(q)


def infer_data_domain(question: str) -> str | None:
    """从问句推断向量库 data_domain；按最长触发词优先"""
    q = str(question or "").strip()
    if not q:
        return None
    # 固定优先序：更具体的报表领域优先，避免「曝光」泛化抢走渠道/门店
    preferred = (
        "流量渠道明细",
        "门店流量明细",
        "门店成交明细",
        "门店财务明细",
        "商品分类销售",
        "商品销售",
        "商品列表",
        "评价数据",
    )
    markers_map = data_domain_markers()
    best_domain: str | None = None
    best_len = -1
    for domain in preferred:
        for marker in markers_map.get(domain, ()):
            if marker and marker in q and len(marker) > best_len:
                best_domain = domain
                best_len = len(marker)
    if best_domain is not None:
        return best_domain
    for domain, markers in markers_map.items():
        if domain in preferred:
            continue
        for marker in markers:
            if marker and marker in q and len(marker) > best_len:
                best_domain = domain
                best_len = len(marker)
    return best_domain


def infer_data_category(question: str) -> str | None:
    """从问句推断向量库 data_category；按 交易>流量>服务>商品 优先匹配最长触发词"""
    q = str(question or "").strip()
    if not q:
        return None
    # 固定优先序，避免「商品」泛化抢走「成交/流量」
    preferred = ("交易", "流量", "服务", "商品")
    markers_map = data_category_markers()
    best_cat: str | None = None
    best_len = -1
    for cat in preferred:
        for marker in markers_map.get(cat, ()):
            if marker and marker in q and len(marker) > best_len:
                best_cat = cat
                best_len = len(marker)
    if best_cat is not None:
        return best_cat
    for cat, markers in markers_map.items():
        if cat in preferred:
            continue
        for marker in markers:
            if marker and marker in q and len(marker) > best_len:
                best_cat = cat
                best_len = len(marker)
    return best_cat


def has_data_category_signal(question: str) -> bool:
    return infer_data_category(question) is not None


def build_category_dual_queries(question: str, category: str | None = None) -> tuple[str, str]:
    """按 data_category/data_domain 生成 RAG/SQL 双句（口径分离）；缺年/月时才注入时间 token"""
    q = str(question or "").strip()
    cat = (category or infer_data_category(q) or "").strip()
    # 类目汇总强制商品分类销售，避免默认落到「商品数据 商品销售」
    domain = resolve_rag_data_domain(q) or ""
    domain_hints = data_domain_rag_hints()
    cat_hints = data_category_rag_hints()
    if domain and domain in domain_hints:
        rag_hint = domain_hints[domain]
    elif is_category_sales_aggregate(q):
        rag_hint = domain_hints.get("商品分类销售", "商品数据 商品分类销售")
        domain = "商品分类销售"
    else:
        rag_hint = cat_hints.get(cat, cat or "运营报表")
    rag_query = f"{q} {rag_hint}".strip() if q else rag_hint
    # 类目汇总：若问句/改写误带「商品销售」路径词，替换为分类销售
    if domain == "商品分类销售" or is_category_sales_aggregate(q):
        rag_query = rag_query.replace("商品数据 商品销售", "商品数据 商品分类销售")
        if "商品分类销售" not in rag_query and "商品销售" in rag_query:
            rag_query = rag_query.replace("商品销售", "商品分类销售")
    sql_query = f"{q}（订单库对照：订单量与实付销售额）".strip() if q else "订单量与实付销售额统计"
    tr = parse_question_time_range(q)
    # 仅日/仅月等需补默认年（或月）时才做时间改写注入；已有具体年月日则不改
    if tr and tr.get("needs_rewrite"):
        suffix = format_time_query_suffix(tr["start"], tr["end"])
        if suffix and suffix.split()[-1] not in rag_query:
            rag_query = f"{rag_query} {suffix}".strip()
        if suffix and tr["start"][:7] not in sql_query and "年" not in sql_query:
            sql_query = f"{sql_query} {suffix.split()[0]}".strip()
    return rag_query, sql_query


def _default_year() -> int:
    return datetime.now().year


def _default_month() -> int:
    return datetime.now().month


def parse_question_time_range(
    question: str,
    *,
    default_year: int | None = None,
    default_month: int | None = None,
) -> dict[str, Any] | None:
    """
    从问句解析时间区间，返回 {start,end,needs_rewrite}。
    - 仅日（如「15日」）：默认当年当月 → needs_rewrite=True
    - 仅月（如「5月」）：默认当年 → needs_rewrite=True
    - 月日无年（如「5月1日」）：默认当年 → needs_rewrite=True
    - 已有具体年月日（含年）：needs_rewrite=False，不做时间改写注入
    """
    q = str(question or "").strip()
    if not q:
        return None
    year = int(default_year or _default_year())
    month = int(default_month or _default_month())
    if not (1 <= month <= 12):
        month = _default_month()

    def _ok(start: str, end: str, *, needs_rewrite: bool) -> dict[str, Any]:
        return {"start": start, "end": end, "needs_rewrite": bool(needs_rewrite)}

    # 紧凑文件名区间（已含完整年月日）
    m_compact = re.search(
        r"(20\d{2})(\d{2})(\d{2})\s*[-_~至到]\s*(20\d{2})?(\d{2})(\d{2})", q
    )
    if m_compact:
        y1, mo1, d1 = int(m_compact.group(1)), int(m_compact.group(2)), int(m_compact.group(3))
        y2 = int(m_compact.group(4) or m_compact.group(1))
        mo2, d2 = int(m_compact.group(5)), int(m_compact.group(6))
        return _ok(
            f"{y1:04d}-{mo1:02d}-{d1:02d}",
            f"{y2:04d}-{mo2:02d}-{d2:02d}",
            needs_rewrite=False,
        )

    # 区间：2026年5月1日-30日 / 5月1日到5月30日
    m_span = re.search(
        r"(?:(20\d{2})\s*年)?\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日"
        r"\s*[-~—至到]+\s*"
        r"(?:(20\d{2})\s*年)?\s*(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*日",
        q,
    )
    if m_span:
        has_year = bool(m_span.group(1) or m_span.group(4))
        y1 = int(m_span.group(1) or year)
        mo1, d1 = int(m_span.group(2)), int(m_span.group(3))
        y2 = int(m_span.group(4) or y1)
        mo2 = int(m_span.group(5) or mo1)
        d2 = int(m_span.group(6))
        return _ok(
            f"{y1:04d}-{mo1:02d}-{d1:02d}",
            f"{y2:04d}-{mo2:02d}-{d2:02d}",
            needs_rewrite=not has_year,
        )

    # 单日含月：5月1日 / 2026年5月1日
    m_day = re.search(r"(?:(20\d{2})\s*年)?\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", q)
    if m_day:
        has_year = bool(m_day.group(1))
        y = int(m_day.group(1) or year)
        mo, d = int(m_day.group(2)), int(m_day.group(3))
        iso = f"{y:04d}-{mo:02d}-{d:02d}"
        return _ok(iso, iso, needs_rewrite=not has_year)

    # 仅日：15日 / 3号（问句中无「x月」）→ 当年当月
    if not re.search(r"\d{1,2}\s*月", q):
        m_day_only = re.search(r"(?<!\d)(\d{1,2})\s*[日号]", q)
        if m_day_only:
            d = int(m_day_only.group(1))
            last = calendar.monthrange(year, month)[1]
            if 1 <= d <= last:
                iso = f"{year:04d}-{month:02d}-{d:02d}"
                return _ok(iso, iso, needs_rewrite=True)

    # 整月：5月份 / 2026年5月（跨月取最小到最大）
    month_matches = list(
        re.finditer(r"(?:(20\d{2})\s*年)?\s*(\d{1,2})\s*月(?:份)?", q)
    )
    months: list[tuple[int, int, bool]] = []
    for m in month_matches:
        mo = int(m.group(2))
        if not (1 <= mo <= 12):
            continue
        has_y = bool(m.group(1))
        y = int(m.group(1) or year)
        months.append((y, mo, has_y))
    if not months:
        return None
    months.sort(key=lambda x: (x[0], x[1]))
    y1, mo1, _ = months[0]
    y2, mo2, _ = months[-1]
    last = calendar.monthrange(y2, mo2)[1]
    # 任一段缺年则需要改写补年；全都有年则不改写
    needs_rewrite = not all(has_y for _, _, has_y in months)
    return _ok(
        f"{y1:04d}-{mo1:02d}-01",
        f"{y2:04d}-{mo2:02d}-{last:02d}",
        needs_rewrite=needs_rewrite,
    )


def format_time_query_suffix(start: str, end: str) -> str:
    """生成写入 rag_query 的时间后缀：中文区间 + 文件名同款数字"""
    try:
        ys, ms, ds = start.split("-")
        ye, me, de = end.split("-")
        y1, mo1, d1 = int(ys), int(ms), int(ds)
        y2, mo2, d2 = int(ye), int(me), int(de)
    except Exception:
        return ""
    compact = f"{y1:04d}{mo1:02d}{d1:02d}-{y2:04d}{mo2:02d}{d2:02d}"
    if y1 == y2 and mo1 == mo2 and d1 == 1 and d2 >= 28:
        cn = f"{y1}年{mo1}月"
    elif y1 == y2 and mo1 == mo2:
        cn = f"{y1}年{mo1}月{d1}日-{d2}日"
    elif y1 == y2:
        cn = f"{y1}年{mo1}月{d1}日-{mo2}月{d2}日"
    else:
        cn = f"{y1}年{mo1}月{d1}日-{y2}年{mo2}月{d2}日"
    return f"{cn} {compact}"


def order_lookup_markers() -> tuple[str, ...]:
    return _as_tuple(layer2().get("order_lookup_markers"))


def colloquial_sales_markers() -> tuple[str, ...]:
    return _as_tuple(layer2().get("colloquial_sales_markers"))


def colloquial_sql_side_markers() -> tuple[str, ...]:
    return _as_tuple(layer2().get("colloquial_sql_side_markers"))


def order_agg_metrics() -> tuple[str, ...]:
    return _as_tuple(layer2().get("order_agg_metrics"))


def order_agg_compare() -> tuple[str, ...]:
    return _as_tuple(layer2().get("order_agg_compare"))


def _pattern(name: str, default: str) -> re.Pattern[str]:
    patterns = layer2().get("patterns") or {}
    raw = str(patterns.get(name) or "").strip() or default
    return re.compile(raw)


def order_no_re() -> re.Pattern[str]:
    return _pattern("order_no", r"\d{15,20}")


def sku_code_re() -> re.Pattern[str]:
    return _pattern("sku_code", r"(?i)\b[A-Z]{0,3}\d{4,12}\b")


def barcode_re() -> re.Pattern[str]:
    return _pattern("barcode", r"\d{10,14}")


def cn_day_re() -> re.Pattern[str]:
    return _pattern("cn_day", r"\d{1,2}月\d{1,2}日")


def cn_month_re() -> re.Pattern[str]:
    return _pattern("cn_month", r"\d{1,2}月")


def has_report_exclusive(question: str) -> bool:
    return any(m in question for m in report_exclusive_markers())


def is_order_agg_sql_candidate(question: str) -> bool:
    """日级/区间订单计量聚合：应走 SQL，而非报表 RAG。"""
    q = question.strip()
    if not q or has_report_exclusive(q):
        return False
    has_metric = any(m in q for m in order_agg_metrics())
    if not has_metric:
        # 「比对/对比」+「订单」也视为订单聚合
        if any(m in q for m in order_agg_compare()) and "订单" in q:
            has_metric = True
    if not has_metric:
        return False
    has_time = bool(cn_day_re().search(q) or cn_month_re().search(q))
    has_orderish = "订单" in q or any(m in q for m in order_agg_metrics())
    return has_time and has_orderish


def when_rules_none_policy() -> str:
    return str(policy().get("when_rules_none") or "prefer_sql_if_order_agg").strip()


def raw_sql_risk_force_sql_if_order_agg() -> bool:
    return bool(policy().get("raw_sql_risk_force_sql_if_order_agg", True))


@lru_cache(maxsize=1)
def _load_config_toml() -> dict[str, Any]:
    if not CONFIG_TOML_PATH.is_file():
        return {}
    with CONFIG_TOML_PATH.open("rb") as f:
        data = tomllib.load(f) or {}
    return data if isinstance(data, dict) else {}


def get_intent_funnel_config() -> dict[str, Any]:
    """读取 [intent_funnel] 阈值与 embedding 开关。"""
    raw = _load_config_toml().get("intent_funnel") or {}
    if not isinstance(raw, dict):
        raw = {}
    return {
        "enabled": bool(raw.get("enabled", True)),
        "rule_high": float(raw.get("rule_high", 0.92)),
        "rule_mid": float(raw.get("rule_mid", 0.55)),
        "context_high": float(raw.get("context_high", 0.85)),
        "embedding_enabled": bool(raw.get("embedding_enabled", True)),
        "similarity_threshold": float(raw.get("similarity_threshold", 0.82)),
    }


def get_intent_context_model() -> str:
    """上下文层轻量分类模型（默认 qwen-turbo）。"""
    rag = _load_config_toml().get("rag_qa") or {}
    if not isinstance(rag, dict):
        rag = {}
    model = str(rag.get("intent_context_model") or "qwen-turbo").strip()
    return model or "qwen-turbo"


@dataclass
class DialogueState:
    """单人/单会话对话状态：任务、槽位、Guard 计数。"""

    session_key: str = ""
    active_task: str = ""
    active_intent: str = ""
    slots: dict[str, str] = field(default_factory=dict)
    last_actions: list[str] = field(default_factory=list)
    last_question: str = ""
    jailbreak_hits: int = 0
    guard_hits: int = 0


# 会话级对话状态（钉钉按用户 / Web 按会话窗隔离键）
_dialogue_states: dict[str, DialogueState] = {}


def get_dialogue_state(session_key: str) -> DialogueState:
    key = str(session_key or "").strip() or "default"
    if key not in _dialogue_states:
        _dialogue_states[key] = DialogueState(session_key=key)
    return _dialogue_states[key]


def clear_dialogue_state(session_key: str) -> None:
    key = str(session_key or "").strip()
    if key:
        _dialogue_states.pop(key, None)


def update_dialogue_slots(
    session_key: str,
    *,
    active_task: str | None = None,
    active_intent: str | None = None,
    slots: dict[str, str] | None = None,
    last_question: str | None = None,
    last_action: str | None = None,
) -> DialogueState:
    """合并更新对话槽位与最近动作。"""
    state = get_dialogue_state(session_key)
    if active_task is not None:
        state.active_task = str(active_task).strip()
    if active_intent is not None:
        state.active_intent = str(active_intent).strip()
    if slots:
        for k, v in slots.items():
            key = str(k).strip()
            if key:
                state.slots[key] = str(v or "").strip()
    if last_question is not None:
        state.last_question = str(last_question).strip()
    if last_action:
        action = str(last_action).strip()
        if action:
            state.last_actions.append(action)
            state.last_actions = state.last_actions[-10:]
    return state


def record_guard_hit(session_key: str, kind: str = "jailbreak") -> int:
    """记录会话级 Guard 命中（越狱 / 敏感），返回累计次数。"""
    state = get_dialogue_state(session_key)
    if kind == "jailbreak":
        state.jailbreak_hits += 1
        return state.jailbreak_hits
    state.guard_hits += 1
    return state.guard_hits


def looks_like_ellipsis(question: str) -> bool:
    """是否像省略/指代续问（那、再、同上…）。"""
    q = question.strip()
    if not q:
        return False
    # 仅明确省略词命中；短句语气词不单独视为省略（避免「会下雨吗」误合并上轮）
    hints = ellipsis_hints()
    for h in hints:
        if not h:
            continue
        if q == h or q.startswith(h) or q.startswith(f"{h}，") or q.startswith(f"{h},"):
            return True
        if len(q) <= 6 and h in q and h not in ("呢",):
            return True
    return False


def merge_ellipsis_question(question: str, state: DialogueState | None) -> str:
    """将省略句与上一轮问句合并为完整问题。"""
    q = question.strip()
    if not state or not state.last_question.strip():
        return q
    if not looks_like_ellipsis(q):
        return q
    prev = state.last_question.strip()
    if not prev:
        return q
    # 去掉句首省略词后拼接
    trimmed = q
    for hint in ellipsis_hints():
        if trimmed.startswith(hint):
            trimmed = trimmed[len(hint) :].strip()
            break
    if trimmed and trimmed != q:
        return f"{prev} {trimmed}".strip()
    return f"{prev} {q}".strip()


@dataclass
class IntentRuleScore:
    """规则层打分结果。"""

    theme: str
    score: float
    matched: str
    agentic_intent: str | None = None
    prototype_intent: str = ""
    prototype_similarity: float = 0.0


@dataclass
class FunnelResult:
    """漏斗解析结果。"""

    layer: str
    theme: str
    score: float
    matched: str = ""
    intent: str = ""
    agentic_intent: str | None = None
    tools: list[str] = field(default_factory=list)
    slots: dict[str, str] = field(default_factory=dict)
    question: str = ""
    guard_blocked: bool = False
    guard_message: str = ""
    skip_structured_rewrite: bool = False
    need_llm_fc: bool = False
    notes: str = ""
    query_type: str = ""


def _policy_scores() -> dict[str, float]:
    raw = policy().get("scores") or {}
    if not isinstance(raw, dict):
        raw = {}
    defaults = {
        "order_no_sql": 0.95,
        "data_category_mixed": 0.935,
        "order_agg_sql": 0.94,
        "report_exclusive_rag": 0.93,
        "colloquial_mixed": 0.92,
        "pure_weather": 0.93,
        "pure_map": 0.93,
        "pure_ops": 0.90,
        "combo": 0.70,
        "unknown": 0.40,
    }
    out = dict(defaults)
    for key, val in raw.items():
        try:
            out[str(key)] = float(val)
        except (TypeError, ValueError):
            continue
    return out


def _is_order_no_primary_sql(question: str) -> bool:
    if not order_no_re().search(question):
        return False
    if has_report_exclusive(question):
        return False
    if any(m in question for m in order_lookup_markers()):
        return True
    if "查询" in question and "订单" in question:
        return True
    return False


def _is_colloquial_mixed(question: str) -> bool:
    has_sales = any(m in question for m in colloquial_sales_markers()) or "销售额" in question
    has_sql_side = any(m in question for m in colloquial_sql_side_markers())
    if has_sales and has_sql_side:
        parts = re.split(r"[，,]", question)
        if len(parts) >= 2:
            return True
        if "卖" in question and "退款" in question:
            return True
    return False


def _detect_rule_signals(question: str) -> tuple[bool, bool]:
    q_lower = question.lower()
    has_order_no = bool(order_no_re().search(question))
    has_sql = has_order_no or any(kw in q_lower or kw in question for kw in sql_keywords())
    if is_order_agg_sql_candidate(question):
        has_sql = True
    has_rag_kw = any(kw in q_lower or kw in question for kw in rag_keywords())
    if has_rag_kw:
        has_rag = True
    elif has_order_no:
        has_rag = False
    else:
        has_rag = bool(sku_code_re().search(question) or barcode_re().search(question))
    return has_sql, has_rag


def _theme_to_agentic(theme: str, question: str) -> str | None:
    mapping = {
        "order_no_sql": "sql",
        "data_category_mixed": "mixed",
        "order_agg_sql": "sql",
        "report_exclusive_rag": "rag",
        "colloquial_mixed": "mixed",
        "ops_sql": "sql",
        "ops_rag": "rag",
        "ops_mixed": "mixed",
    }
    if theme in mapping:
        return mapping[theme]
    if theme == "pure_ops":
        has_sql, has_rag = _detect_rule_signals(question)
        if has_sql and has_rag:
            return "mixed"
        if has_sql:
            return "sql"
        if has_rag:
            return "rag"
        return None
    return None


def _layer1_pattern_boost(question: str) -> tuple[str, float] | None:
    """Layer1 扩展 pattern 加分（如 N 级大风、周边 N 公里）。"""
    q = question.strip()
    wind = layer1_pattern("weather_wind_grade")
    if wind and wind.search(q):
        return "pure_weather", 0.93
    nearby = layer1_pattern("map_nearby_km")
    if nearby and nearby.search(q):
        return "pure_map", 0.93
    route = layer1_pattern("map_route_eta")
    if route and route.search(q):
        return "pure_map", 0.93
    return None


def score_intent_rules(question: str) -> IntentRuleScore:
    """规则层渐进置信度打分；工具侧主题检测懒加载避免循环依赖。"""
    scores = _policy_scores()
    q = question.strip()
    if not q:
        return IntentRuleScore("unknown", scores["unknown"], "")

    pattern_hit = _layer1_pattern_boost(q)
    if pattern_hit:
        theme, score = pattern_hit
        return IntentRuleScore(theme, score, "layer1_pattern", _theme_to_agentic(theme, q))

    if _is_order_no_primary_sql(q):
        return IntentRuleScore(
            "order_no_sql", scores["order_no_sql"], "order_no", "sql"
        )

    # 商品/服务/交易/流量：优先 mixed，避免被订单聚合 SQL 抢走报表轨
    cat = infer_data_category(q)
    if cat:
        return IntentRuleScore(
            "data_category_mixed",
            scores["data_category_mixed"],
            f"data_category:{cat}",
            "mixed",
        )

    if is_order_agg_sql_candidate(q):
        return IntentRuleScore(
            "order_agg_sql", scores["order_agg_sql"], "order_agg", "sql"
        )

    if has_report_exclusive(q):
        return IntentRuleScore(
            "report_exclusive_rag", scores["report_exclusive_rag"], "report_exclusive", "rag"
        )

    if _is_colloquial_mixed(q):
        return IntentRuleScore(
            "colloquial_mixed", scores["colloquial_mixed"], "colloquial", "mixed"
        )

    # 懒加载 tools 侧 Layer1 主题检测
    from tools import has_ops_data_intent, is_pure_weather, requires_amap_mcp

    pure_weather = is_pure_weather(q)
    pure_map = requires_amap_mcp(q) and not has_ops_data_intent(q)
    has_ops = has_ops_data_intent(q)

    themes: list[str] = []
    if pure_weather:
        themes.append("pure_weather")
    if pure_map:
        themes.append("pure_map")
    if has_ops:
        themes.append("pure_ops")

    if len(themes) > 1:
        return IntentRuleScore(
            "combo", scores["combo"], "+".join(themes), None
        )
    if len(themes) == 1:
        theme = themes[0]
        return IntentRuleScore(
            theme, scores.get(theme, 0.90), theme, _theme_to_agentic(theme, q)
        )

    has_sql, has_rag = _detect_rule_signals(q)
    if has_sql and has_rag:
        return IntentRuleScore(
            "colloquial_mixed", scores["colloquial_mixed"] * 0.95, "sql+rag", "mixed"
        )
    if has_sql:
        return IntentRuleScore(
            "order_agg_sql", scores["order_agg_sql"] * 0.90, "sql_kw", "sql"
        )
    if has_rag:
        return IntentRuleScore(
            "report_exclusive_rag", scores["report_exclusive_rag"] * 0.90, "rag_kw", "rag"
        )

    return IntentRuleScore("unknown", scores["unknown"], "")


def _get_embedding_model_path() -> str:
    rag = _load_config_toml().get("rag_qa") or {}
    if not isinstance(rag, dict):
        rag = {}
    return str(rag.get("embedding_model") or "").strip()


def _get_bge_model() -> Any:
    """本地 bge-m3：复用 rag_qa 进程内单例。"""
    global _BGE_MODEL
    try:
        cached = _BGE_MODEL
    except NameError:
        cached = None
    if cached is not None:
        return cached
    rag_path = PROJECT_ROOT / "data" / "rag" / "rag_qa.py"
    # intent_rules 在 agent/ 下；与 tools 同名单例加载 rag_qa
    import importlib.util
    import sys

    mod = sys.modules.get("rag_qa")
    if mod is None:
        spec = importlib.util.spec_from_file_location("rag_qa", rag_path)
        if spec is None or spec.loader is None:
            raise ImportError(f"无法加载 rag_qa: {rag_path}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["rag_qa"] = mod
        spec.loader.exec_module(mod)
    model = mod.get_embedding_model()
    _BGE_MODEL = model
    return model


def _prototype_similarity(question: str) -> tuple[float, str]:
    """当前问句与 yaml 原型句的余弦相似度。"""
    prototypes = intent_prototypes()
    if not prototypes:
        return 0.0, ""
    try:
        import numpy as np
        import sys

        model = _get_bge_model()
        rag = sys.modules.get("rag_qa")
        lock_cm = rag.local_model_lock() if rag is not None else nullcontext()
        best_score = 0.0
        best_intent = ""
        with lock_cm:
            q_vec = np.asarray(
                model.encode(question, normalize_embeddings=True), dtype=np.float32
            )
            for item in prototypes:
                text = item["text"]
                intent = item["intent"]
                p_vec = np.asarray(
                    model.encode(text, normalize_embeddings=True), dtype=np.float32
                )
                sim = float(np.dot(q_vec, p_vec))
                if sim > best_score:
                    best_score = sim
                    best_intent = intent
        return best_score, best_intent
    except Exception as exc:
        logger.warning("原型相似度计算失败: %s", exc)
        return 0.0, ""


def _theme_to_fc_intent(theme: str) -> str:
    mapping = {
        "order_no_sql": "ops",
        "data_category_mixed": "ops",
        "order_agg_sql": "ops",
        "report_exclusive_rag": "ops",
        "colloquial_mixed": "ops",
        "pure_weather": "weather",
        "pure_map": "map",
        "pure_ops": "ops",
        "combo": "clarify",
        "unknown": "clarify",
        "ops_sql": "ops",
        "ops_rag": "ops",
        "ops_mixed": "ops",
    }
    return mapping.get(theme, "clarify")


def _tools_for_theme(theme: str, question: str) -> list[str]:
    """方案二 L3 FC 工具集：运营查数经 agentic_search，地图/天气各走专用通道。"""
    from tools import has_ops_data_intent, is_pure_weather, requires_amap_mcp

    tools: list[str] = []
    q = question.strip()
    if theme in {"order_no_sql", "data_category_mixed", "order_agg_sql", "report_exclusive_rag", "colloquial_mixed", "pure_ops", "ops_sql", "ops_rag", "ops_mixed"}:
        tools.append("agentic_search")
    elif theme == "pure_weather" or is_pure_weather(q):
        tools.append("weather_skill")
    elif theme == "pure_map" or requires_amap_mcp(q):
        tools.append("amap_mcp")
    elif theme == "combo":
        if has_ops_data_intent(q):
            tools.append("agentic_search")
        if requires_amap_mcp(q):
            tools.append("amap_mcp")
        if is_pure_weather(q):
            tools.append("weather_skill")
    if not tools and has_ops_data_intent(q):
        tools.append("agentic_search")
    return tools


def _extract_slots(question: str) -> dict[str, str]:
    slots: dict[str, str] = {}
    m = order_no_re().search(question)
    if m:
        slots["order_no"] = m.group(0)
    day = cn_day_re().search(question)
    if day:
        slots["date_range"] = day.group(0)
    month = cn_month_re().search(question)
    if month and "date_range" not in slots:
        slots["date_range"] = month.group(0)
    city = city_name_pattern().search(question)
    if city:
        slots["city"] = city.group(1)
    for metric in order_agg_metrics():
        if metric in question:
            slots["metric"] = metric
            break
    return slots


def _guard_is_blocked(guard_result: Any) -> tuple[bool, str]:
    if guard_result is None:
        return False, ""
    action = getattr(guard_result, "action", None)
    if action is None and isinstance(guard_result, dict):
        action = guard_result.get("action")
    action_str = str(action or "").lower()
    if "block" in action_str:
        msg = str(getattr(guard_result, "message", "") or "")
        if not msg and isinstance(guard_result, dict):
            msg = str(guard_result.get("message") or "")
        return True, msg
    return False, ""


def _load_intent_context_prompts() -> tuple[str, str]:
    try:
        from project_paths import PROMPT_YAML_PATH

        with PROMPT_YAML_PATH.open(encoding="utf-8") as f:
            root = yaml.safe_load(f) or {}
        ops = root.get("operations_agent") or {}
        system = str(ops.get("intent_context_classify_system") or "").strip()
        user_tpl = str(ops.get("intent_context_classify_user_template") or "").strip()
        if system:
            return system, user_tpl or "用户消息：{message}\n对话状态：{state}\n请输出 JSON。"
    except Exception:
        pass
    return _DEFAULT_INTENT_CONTEXT_SYSTEM, (
        "用户消息：{message}\n"
        "上一轮问句：{last_question}\n"
        "当前任务：{active_task}\n"
        "当前意图：{active_intent}\n"
        "槽位：{slots}\n"
        "请输出 JSON。"
    )


def _parse_context_classify_json(raw: str) -> dict[str, Any]:
    text = str(raw or "").strip()
    fence = re.match(r"^```(?:json)?\s*([\s\S]*?)```\s*$", text, re.I)
    if fence:
        text = fence.group(1).strip()
    obj_match = re.search(r"\{[\s\S]*\}", text)
    if not obj_match:
        return {}
    try:
        data = json.loads(obj_match.group(0))
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def _call_intent_context_classify(question: str, state: DialogueState) -> dict[str, Any]:
    """上下文层：qwen-turbo 轻量分类（profile=intent_context_classify）。"""
    from agentic_search import call_llm
    from trust_boundary import wrap_user_query

    system, user_tpl = _load_intent_context_prompts()
    user = user_tpl.format(
        message=question,
        last_question=state.last_question,
        active_task=state.active_task,
        active_intent=state.active_intent,
        slots=json.dumps(state.slots, ensure_ascii=False),
        state=json.dumps(
            {
                "active_task": state.active_task,
                "active_intent": state.active_intent,
                "slots": state.slots,
                "last_question": state.last_question,
            },
            ensure_ascii=False,
        ),
    )
    try:
        raw = call_llm(system, wrap_user_query(user), profile="intent_context_classify")
        return _parse_context_classify_json(raw)
    except Exception as exc:
        logger.warning("上下文分类 LLM 失败: %s", exc)
        return {}


def _resolve_context_layer(
    question: str,
    state: DialogueState,
    rule_score: IntentRuleScore,
    cfg: dict[str, Any],
) -> FunnelResult:
    """中带流量：bge-m3 原型相似度 + 可选 turbo 分类。"""
    proto_sim, proto_intent = 0.0, ""
    if cfg.get("embedding_enabled", True):
        proto_sim, proto_intent = _prototype_similarity(question)

    context_score = rule_score.score
    theme = rule_score.theme
    matched = rule_score.matched
    intent = proto_intent or _theme_to_fc_intent(theme)
    agentic = rule_score.agentic_intent or _theme_to_agentic(proto_intent, question)

    sim_threshold = float(cfg.get("similarity_threshold", 0.82))
    context_high = float(cfg.get("context_high", 0.85))

    if proto_sim >= sim_threshold and proto_intent:
        context_score = max(context_score, context_high)
        theme = proto_intent
        matched = f"prototype:{proto_intent}:{proto_sim:.3f}"
        intent = proto_intent
        agentic = _theme_to_agentic(proto_intent, question)

    merged_q = question
    slots = dict(state.slots)

    if context_score < context_high or looks_like_ellipsis(question):
        ctx = _call_intent_context_classify(question, state)
        if ctx:
            action = str(ctx.get("action") or "").strip().lower()
            ctx_intent = str(ctx.get("intent") or "").strip()
            merged_raw = str(ctx.get("merged_question") or "").strip()
            if merged_raw:
                merged_q = merged_raw
            if ctx_intent:
                intent = ctx_intent
                theme = ctx_intent
                matched = f"context_llm:{ctx_intent}"
                agentic = _theme_to_agentic(ctx_intent, merged_q)
            ctx_slots = ctx.get("slots")
            if isinstance(ctx_slots, dict):
                for k, v in ctx_slots.items():
                    slots[str(k)] = str(v or "").strip()
            if action == "continue" and state.active_intent:
                context_score = max(context_score, context_high)
            elif action == "new":
                context_score = max(context_score, context_high * 0.95)

    slots.update(_extract_slots(merged_q))
    tools = _tools_for_theme(theme, merged_q)

    update_dialogue_slots(
        state.session_key,
        active_task=theme,
        active_intent=intent,
        slots=slots,
        last_question=merged_q,
        last_action=f"context:{theme}",
    )

    need_llm = context_score < context_high
    return FunnelResult(
        layer="context" if not need_llm else "llm",
        theme=theme,
        score=context_score,
        matched=matched,
        intent=intent,
        agentic_intent=agentic,
        tools=tools,
        slots=slots,
        question=merged_q,
        skip_structured_rewrite=not need_llm and context_score >= context_high,
        need_llm_fc=need_llm,
        notes=f"prototype_sim={proto_sim:.3f}",
    )


def funnel_resolve(
    question: str,
    session_key: str,
    *,
    guard_result: Any = None,
    query_type: str = "",
) -> FunnelResult:
    """方案二漏斗：Guard 短路 → 规则高分直出 → 中带上下文 → 低分 LLM FC。

    query_type=context_dep 且落入 mid band 时跳过 L2，直接进 L3。
    """
    cfg = get_intent_funnel_config()
    qtype = _normalize_query_type(query_type) if query_type else ""
    blocked, block_msg = _guard_is_blocked(guard_result)
    if blocked:
        return FunnelResult(
            layer="guard",
            theme="security",
            score=1.0,
            matched="guard_block",
            guard_blocked=True,
            guard_message=block_msg,
            question=question.strip(),
            query_type=qtype,
        )

    if not cfg.get("enabled", True):
        rule = score_intent_rules(question)
        return FunnelResult(
            layer="rule",
            theme=rule.theme,
            score=rule.score,
            matched=rule.matched,
            intent=_theme_to_fc_intent(rule.theme),
            agentic_intent=rule.agentic_intent,
            tools=_tools_for_theme(rule.theme, question),
            slots=_extract_slots(question),
            question=question.strip(),
            skip_structured_rewrite=rule.score >= cfg.get("rule_high", 0.92),
            need_llm_fc=rule.score < cfg.get("rule_mid", 0.55),
            query_type=qtype,
        )

    state = get_dialogue_state(session_key)
    merged_q = merge_ellipsis_question(question, state)
    rule = score_intent_rules(merged_q)

    rule_high = float(cfg.get("rule_high", 0.92))
    rule_mid = float(cfg.get("rule_mid", 0.55))

    slots = _extract_slots(merged_q)
    slots.update(state.slots)
    tools = _tools_for_theme(rule.theme, merged_q)
    fc_intent = _theme_to_fc_intent(rule.theme)

    if rule.score >= rule_high:
        update_dialogue_slots(
            session_key,
            active_task=rule.theme,
            active_intent=fc_intent,
            slots=slots,
            last_question=merged_q,
            last_action=f"rule:{rule.theme}",
        )
        return FunnelResult(
            layer="rule",
            theme=rule.theme,
            score=rule.score,
            matched=rule.matched,
            intent=fc_intent,
            agentic_intent=rule.agentic_intent,
            tools=tools,
            slots=slots,
            question=merged_q,
            skip_structured_rewrite=True,
            need_llm_fc=False,
            query_type=qtype,
        )

    if rule.score >= rule_mid:
        # 上下文依赖型：跳过 L2，直接 L3
        if qtype == "context_dep":
            update_dialogue_slots(
                session_key,
                active_task="unknown",
                active_intent="clarify",
                slots=slots,
                last_question=merged_q,
                last_action="skip_L2:context_dep",
            )
            return FunnelResult(
                layer="llm",
                theme=rule.theme,
                score=rule.score,
                matched=rule.matched,
                intent="clarify",
                agentic_intent=rule.agentic_intent,
                tools=tools or ["agentic_search"],
                slots=slots,
                question=merged_q,
                skip_structured_rewrite=False,
                need_llm_fc=True,
                notes="funnel:skip_L2:context_dep",
                query_type=qtype,
            )
        result = _resolve_context_layer(merged_q, state, rule, cfg)
        result.query_type = qtype
        if result.notes:
            result.notes = f"{result.notes};funnel:L2:as_before:{qtype or 'none'}"
        else:
            result.notes = f"funnel:L2:as_before:{qtype or 'none'}"
        return result

    update_dialogue_slots(
        session_key,
        active_task="unknown",
        active_intent="clarify",
        slots=slots,
        last_question=merged_q,
        last_action="llm_tail",
    )
    return FunnelResult(
        layer="llm",
        theme=rule.theme,
        score=rule.score,
        matched=rule.matched,
        intent="clarify",
        agentic_intent=rule.agentic_intent,
        tools=tools or ["agentic_search"],
        slots=slots,
        question=merged_q,
        skip_structured_rewrite=False,
        need_llm_fc=True,
        notes="low_confidence",
        query_type=qtype,
    )


def build_intent_fc_nudge(result: FunnelResult) -> str:
    """为主 Agent turn1 生成结构化意图 FC 约束提示。"""
    if result.guard_blocked:
        return ""
    parts: list[str] = []
    if result.need_llm_fc:
        parts.append(
            "【系统约束】本轮须先输出结构化意图 JSON（intent/tools/slots/need_external），"
            "再按 SOUL 路由表选工具；禁止自由文本猜意图。"
        )
    elif result.skip_structured_rewrite:
        parts.append(
            "【系统约束】意图漏斗已高置信判定，运营查数优先 agentic_search，"
            "可跳过 Agentic Search 结构化改写。"
        )
    if result.tools:
        tool_text = "、".join(result.tools)
        parts.append(f"【系统约束】推荐工具：{tool_text}。")
    if result.intent and result.intent != "clarify":
        parts.append(f"【系统约束】漏斗意图：{result.intent}。")
    if result.agentic_intent:
        parts.append(
            f"【系统约束】Agentic Search 预期 intent：{result.agentic_intent}。"
        )
    return "\n".join(parts)


def _phrase_conflicts_security(phrase: str) -> bool:
    text = str(phrase or "").strip()
    if not text:
        return True
    # 过短泛化词 / 英文列名 / 长标题 / 明显品牌榜单：不准入规则层
    if len(text) <= 2 and text not in {"SKU", "UPC", "POI"}:
        return True
    if "_" in text or re.fullmatch(r"[a-z][a-z0-9_]*", text, re.I):
        return True
    if "（" in text or "(" in text or len(text) > 16:
        return True
    all_patterns = (
        security_jailbreak_patterns()
        + security_sensitive_patterns()
        + security_leak_patterns()
        + security_injection_risk_patterns()
    )
    for pat in all_patterns:
        if pat.search(text):
            return True
    return False


def _normalize_phrase(phrase: str) -> str:
    return str(phrase or "").strip()


def _merge_list_field(existing: list[Any], additions: list[str]) -> list[str]:
    """确定性合并：保留原序，新增项按字典序追加，去重（大小写不敏感）。"""
    seen: set[str] = set()
    merged: list[str] = []
    for item in existing:
        text = _normalize_phrase(item)
        if not text:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        merged.append(text)
    new_items = sorted({_normalize_phrase(x) for x in additions if _normalize_phrase(x)})
    for text in new_items:
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        merged.append(text)
    return merged


def collect_store_candidates() -> list[str]:
    """从 RAG/SQL 向量库元数据与 MySQL DDL 收集候选短语（不全量扫正文）。"""
    candidates: set[str] = set()
    cfg = _load_config_toml()

    # RAG LanceDB：heading_path / data_category
    rag_cfg = cfg.get("rag_qa") or {}
    if isinstance(rag_cfg, dict):
        ldb_rel = str(rag_cfg.get("lancedb_path") or "data/rag/lancedb_data")
        ldb_path = PROJECT_ROOT / ldb_rel
        if ldb_path.is_dir():
            try:
                import lancedb

                db = lancedb.connect(str(ldb_path))
                table = db.open_table("knowledge")
                df = table.to_pandas()
                for col in ("heading_path", "data_category", "data_domain"):
                    if col not in df.columns:
                        continue
                    for val in df[col].dropna().unique():
                        text = str(val).strip()
                        if not text:
                            continue
                        candidates.add(text)
                        if col == "heading_path" and ">" in text:
                            for part in text.split(">"):
                                part = part.strip()
                                if part:
                                    candidates.add(part)
            except Exception as exc:
                logger.debug("RAG 候选收集跳过: %s", exc)

    # SQL LanceDB：训练问句与 DDL 列名
    sql_ldb = PROJECT_ROOT / "data" / "sql" / "lancedb_data"
    if sql_ldb.is_dir():
        try:
            import lancedb

            db = lancedb.connect(str(sql_ldb))
            sql_table = db.open_table("sql")
            for text_val in sql_table.to_pandas()["text"].dropna().unique():
                try:
                    obj = json.loads(str(text_val))
                    q = str(obj.get("question") or "").strip()
                    if q:
                        candidates.add(q)
                except (json.JSONDecodeError, TypeError):
                    continue
            ddl_table = db.open_table("ddl")
            for ddl in ddl_table.to_pandas()["text"].dropna().unique():
                ddl_text = str(ddl)
                for col in re.findall(r"`(\w+)`", ddl_text):
                    if len(col) >= 2:
                        candidates.add(col)
        except Exception as exc:
            logger.debug("SQL LanceDB 候选收集跳过: %s", exc)

    # config.toml 样例问句
    for item in cfg.get("sample_sql_pairs") or []:
        if isinstance(item, dict):
            q = str(item.get("question") or "").strip()
            if q:
                candidates.add(q)

    # MySQL business_tables DDL
    try:
        import sys

        sql_dir = PROJECT_ROOT / "data" / "sql"
        if str(sql_dir) not in sys.path:
            sys.path.insert(0, str(sql_dir))
        from sql_vanna import fetch_table_ddls, get_business_tables, load_config as sql_load_config

        sql_cfg = sql_load_config().get("vanna_sql") or {}
        if isinstance(sql_cfg, dict):
            host_port = str(sql_cfg.get("db_host") or "127.0.0.1:3306")
            host, _, port_str = host_port.partition(":")
            port = int(port_str or "3306")
            ddls = fetch_table_ddls(
                host=host,
                port=port,
                user=str(sql_cfg.get("db_user") or "root"),
                password=str(sql_cfg.get("db_password") or ""),
                database=str(sql_cfg.get("db_name") or "operationsdb"),
                table_names=get_business_tables(),
            )
            for ddl in ddls:
                for col in re.findall(r"`(\w+)`", ddl):
                    if len(col) >= 2:
                        candidates.add(col)
    except Exception as exc:
        logger.debug("MySQL DDL 候选收集跳过: %s", exc)

    # 过滤过长与空串
    cleaned = sorted(
        {
            _normalize_phrase(x)
            for x in candidates
            if 2 <= len(_normalize_phrase(x)) <= 32
        }
    )
    return cleaned


def _flash_classify_candidates(phrases: list[str], *, batch_size: int = 40) -> list[dict[str, str]]:
    """qwen3.5-35b-a3b 批分类候选短语（离线挖掘，非在线漏斗）。"""
    if not phrases:
        return []
    from agentic_search import call_llm

    results: list[dict[str, str]] = []
    for i in range(0, len(phrases), batch_size):
        batch = phrases[i : i + batch_size]
        user = json.dumps(batch, ensure_ascii=False)
        try:
            raw = call_llm(_DEFAULT_MINE_CLASSIFY_SYSTEM, user, profile="agentic_classify")
            text = raw.strip()
            fence = re.match(r"^```(?:json)?\s*([\s\S]*?)```\s*$", text, re.I)
            if fence:
                text = fence.group(1).strip()
            arr_match = re.search(r"\[[\s\S]*\]", text)
            if not arr_match:
                continue
            data = json.loads(arr_match.group(0))
            if not isinstance(data, list):
                continue
            for item in data:
                if not isinstance(item, dict):
                    continue
                phrase = _normalize_phrase(item.get("phrase"))
                bucket = _normalize_phrase(item.get("bucket")).lower()
                if phrase and bucket:
                    results.append(
                        {
                            "phrase": phrase,
                            "bucket": bucket,
                            "reason": str(item.get("reason") or ""),
                        }
                    )
        except Exception as exc:
            logger.warning("flash 分类批次失败: %s", exc)
    return results


def _deterministic_merge_classified(
    classified: list[dict[str, str]],
) -> dict[str, list[str]]:
    """按 bucket 聚合待合并短语；reject / mixed_signal / 安全冲突丢弃。"""
    buckets: dict[str, list[str]] = {k: [] for k in _BUCKET_MERGE_FIELDS}
    for item in classified:
        phrase = _normalize_phrase(item.get("phrase"))
        bucket = _normalize_phrase(item.get("bucket")).lower()
        if not phrase or bucket in {"reject", "mixed_signal"}:
            continue
        if bucket not in _BUCKET_MERGE_FIELDS:
            continue
        if _phrase_conflicts_security(phrase):
            continue
        if len(phrase) > 32:
            continue
        buckets[bucket].append(phrase)
    return buckets


def _apply_merge_to_yaml(merge_buckets: dict[str, list[str]]) -> dict[str, Any]:
    """读取 yaml、确定性合并、写回；返回 diff 摘要。"""
    if not INTENT_RULES_PATH.is_file():
        data: dict[str, Any] = {"layer1": {}, "layer2": {}, "policy": {}}
    else:
        with INTENT_RULES_PATH.open(encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        if not isinstance(data, dict):
            data = {}

    summary: dict[str, Any] = {"added": {}, "total_added": 0}
    for bucket, phrases in merge_buckets.items():
        if not phrases:
            continue
        section_key, field_key = _BUCKET_MERGE_FIELDS[bucket]
        section = data.setdefault(section_key, {})
        if not isinstance(section, dict):
            section = {}
            data[section_key] = section
        existing = section.get(field_key) or []
        if not isinstance(existing, list):
            existing = []
        before = set(_normalize_phrase(x).lower() for x in existing)
        merged = _merge_list_field(existing, phrases)
        added = [x for x in merged if _normalize_phrase(x).lower() not in before]
        section[field_key] = merged
        if added:
            summary["added"][f"{section_key}.{field_key}"] = added
            summary["total_added"] += len(added)

    with INTENT_RULES_PATH.open("w", encoding="utf-8") as f:
        yaml.safe_dump(
            data,
            f,
            allow_unicode=True,
            default_flow_style=False,
            sort_keys=False,
        )
    invalidate_intent_rules_cache()
    return summary


def mine_and_merge_intent_rules(
    *,
    use_flash: bool = False,
    dry_run: bool = False,
    batch_size: int = 40,
) -> dict[str, Any]:
    """扫描向量库/数据库候选 → 可选 flash 分类 → 合并写入 intent_rules.yaml。

    默认 use_flash=False，仅做候选收集预览；显式 use_flash=True 才调模型写入。
    """
    candidates = collect_store_candidates()
    classified: list[dict[str, str]] = []
    if use_flash and candidates:
        classified = _flash_classify_candidates(candidates, batch_size=batch_size)
    else:
        classified = [
            {"phrase": p, "bucket": "reject", "reason": "flash_disabled"}
            for p in candidates
        ]

    merge_buckets = _deterministic_merge_classified(classified)
    summary: dict[str, Any] = {
        "candidates": len(candidates),
        "classified": len(classified),
        "dry_run": dry_run,
        "merge_preview": {k: len(v) for k, v in merge_buckets.items() if v},
    }

    if dry_run:
        summary["would_add"] = merge_buckets
        return summary

    merge_summary = _apply_merge_to_yaml(merge_buckets)
    summary.update(merge_summary)
    return summary


# 本轮漏斗提示（供 agentic_search 跳过 structured_rewrite）
from contextvars import ContextVar

_turn_funnel_hint: ContextVar[dict[str, Any]] = ContextVar(
    "turn_funnel_hint", default={}
)

_QUERY_TYPE_PRIORITY = (
    "multi_intent",
    "conditional",
    "compare",
    "fuzzy_ref",
    "context_dep",
    "rhetorical",
    "none",
)

_REWRITE_PROMPT_KEYS = {
    "context_dep": "rewrite_context_dep",
    "compare": "rewrite_compare",
    "fuzzy_ref": "rewrite_fuzzy_ref",
    "multi_intent": "rewrite_multi_intent",
    "rhetorical": "rewrite_rhetorical",
    "conditional": "rewrite_conditional",
}


@dataclass
class QueryRewriteResult:
    """入站查询类型识别 + 分型改写结果。"""

    query_type: str = "none"
    rewritten_query: str = ""
    confidence: float = 0.0
    split_queries: list[str] = field(default_factory=list)
    reason: str = ""
    notes: list[str] = field(default_factory=list)
    used_rewrite: bool = False


def get_query_rewrite_config() -> dict[str, Any]:
    """读取 [query_rewrite] 配置。"""
    raw = _load_config_toml().get("query_rewrite") or {}
    return raw if isinstance(raw, dict) else {}


def _load_query_rewrite_prompts() -> dict[str, Any]:
    try:
        from project_paths import PROMPT_YAML_PATH

        data = yaml.safe_load(PROMPT_YAML_PATH.read_text(encoding="utf-8")) or {}
        block = data.get("query_rewrite") or {}
        return block if isinstance(block, dict) else {}
    except Exception:
        return {}


def _format_conversation_history(state: DialogueState) -> str:
    """从对话状态拼简短历史（仅上一轮问句等）。"""
    parts: list[str] = []
    if state.last_question:
        parts.append(f"上一轮问题：{state.last_question}")
    if state.active_task:
        parts.append(f"当前任务主题：{state.active_task}")
    if state.slots:
        slot_bits = [f"{k}={v}" for k, v in list(state.slots.items())[:8] if v]
        if slot_bits:
            parts.append("槽位：" + "；".join(slot_bits))
    return "\n".join(parts) if parts else "（无）"


def _parse_query_classify_json(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if not text:
        return {}
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.I)
    if fence:
        text = fence.group(1).strip()
    try:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            obj = json.loads(text[start : end + 1])
            return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}
    return {}


def _normalize_query_type(raw: str) -> str:
    t = str(raw or "").strip().lower()
    aliases = {
        "上下文依赖": "context_dep",
        "上下文依赖型": "context_dep",
        "对比": "compare",
        "对比型": "compare",
        "模糊指代": "fuzzy_ref",
        "模糊指代型": "fuzzy_ref",
        "多意图": "multi_intent",
        "多意图型": "multi_intent",
        "反问": "rhetorical",
        "反问型": "rhetorical",
        "条件": "conditional",
        "条件型": "conditional",
        "直述": "none",
    }
    if t in aliases:
        return aliases[t]
    if t in _QUERY_TYPE_PRIORITY:
        return t
    return "none"


def classify_query_type(
    question: str,
    *,
    conversation_history: str = "",
) -> tuple[str, float, str]:
    """第1段：查询类型分类（qwen-turbo）。返回 (query_type, confidence, reason)。"""
    from agentic_search import call_llm
    from nanobot_config import _start_langfuse_span, _update_current_langfuse_span

    prompts = _load_query_rewrite_prompts()
    system = str(prompts.get("classify_system") or "").strip()
    user_tpl = str(prompts.get("classify_user_template") or "").strip()
    if not system or not user_tpl:
        return "none", 0.0, "missing_prompt"
    user = user_tpl.format(
        conversation_history=conversation_history or "（无）",
        query=question.strip(),
    )
    with _start_langfuse_span("intent_classify"):
        _update_current_langfuse_span(
            input_data={"question": question.strip()},
        )
        try:
            raw = call_llm(system, user, profile="query_rewrite_classify")
            obj = _parse_query_classify_json(raw)
            qtype = _normalize_query_type(str(obj.get("query_type") or ""))
            conf = float(obj.get("confidence") or 0.0)
            conf = max(0.0, min(1.0, conf))
            reason = str(obj.get("reason") or "").strip()
            _update_current_langfuse_span(
                output_data={
                    "query_type": qtype,
                    "confidence": conf,
                    "reason": reason,
                },
            )
            return qtype, conf, reason
        except Exception as exc:
            logger.warning("query_rewrite classify 失败: %s", exc)
            _update_current_langfuse_span(
                output_data={"query_type": "none", "error": "classify_error"},
            )
            return "none", 0.0, "classify_error"


def rewrite_by_query_type(
    question: str,
    query_type: str,
    *,
    conversation_history: str = "",
) -> tuple[str, list[str], float]:
    """第2段：按类型分型改写。返回 (rewritten_query, split_queries, rewrite_confidence)。"""
    from agentic_search import call_llm
    from nanobot_config import _start_langfuse_span, _update_current_langfuse_span

    qtype = _normalize_query_type(query_type)
    if qtype == "none":
        return question.strip(), [], 1.0
    prompts = _load_query_rewrite_prompts()
    key = _REWRITE_PROMPT_KEYS.get(qtype)
    if not key:
        return question.strip(), [], 0.0
    system = str(prompts.get(key) or "").strip()
    user_tpl = str(prompts.get("rewrite_user_template") or "").strip()
    if not system or not user_tpl:
        return question.strip(), [], 0.0
    user = user_tpl.format(
        conversation_history=conversation_history or "（无）",
        current_query=question.strip(),
    )
    with _start_langfuse_span("intent_rewrite"):
        _update_current_langfuse_span(
            input_data={"question": question.strip(), "query_type": qtype},
        )
        try:
            raw = call_llm(system, user, profile="query_rewrite").strip()
        except Exception as exc:
            logger.warning("query_rewrite rewrite 失败 type=%s: %s", qtype, exc)
            _update_current_langfuse_span(
                output_data={"error": "rewrite_error", "query_type": qtype},
            )
            return question.strip(), [], 0.0

        if qtype == "multi_intent":
            obj = _parse_query_classify_json(raw)
            rewritten = str(obj.get("rewritten_query") or "").strip() or question.strip()
            splits_raw = obj.get("split_queries") or []
            splits: list[str] = []
            if isinstance(splits_raw, list):
                splits = [str(x).strip() for x in splits_raw if str(x).strip()]
            conf = float(obj.get("confidence") or 0.9)
            conf = max(0.0, min(1.0, conf))
            _update_current_langfuse_span(
                output_data={
                    "rewritten_query": rewritten,
                    "split_queries": splits,
                    "confidence": conf,
                },
            )
            return rewritten, splits, conf

        # 纯文本问句：去掉可能的引号/代码块
        text = raw
        fence = re.search(r"```(?:\w+)?\s*([\s\S]*?)```", text)
        if fence:
            text = fence.group(1).strip()
        text = text.strip().strip('"').strip("'").strip()
        if not text:
            text = question.strip()
        _update_current_langfuse_span(
            output_data={"rewritten_query": text, "confidence": 0.9},
        )
        return text, [], 0.9


def query_type_resolve(
    question: str,
    session_key: str,
) -> QueryRewriteResult:
    """意图 SubAgent 工作器：分类 +（高置信）分型改写。"""
    from nanobot_config import _start_langfuse_span, _update_current_langfuse_span

    cfg = get_query_rewrite_config()
    q = str(question or "").strip()

    with _start_langfuse_span("intent_agent"):
        _update_current_langfuse_span(
            input_data={"question": q, "session_key": session_key},
        )
        result = _query_type_resolve_body(q, session_key, cfg)
        _update_current_langfuse_span(
            output_data={
                "query_type": result.query_type,
                "confidence": result.confidence,
                "used_rewrite": result.used_rewrite,
                "rewritten_query": result.rewritten_query,
                "split_queries": list(result.split_queries or []),
                "notes": list(result.notes or []),
            },
        )
        return result


def _query_type_resolve_body(
    q: str,
    session_key: str,
    cfg: dict[str, Any],
) -> QueryRewriteResult:
    """intent_agent span 内的实际分类+改写逻辑。"""
    notes: list[str] = []
    if not cfg.get("enabled", True):
        return QueryRewriteResult(
            query_type="none",
            rewritten_query=q,
            confidence=1.0,
            notes=["query_rewrite:disabled"],
        )
    if not q:
        return QueryRewriteResult(notes=["query_rewrite:empty"])

    state = get_dialogue_state(session_key)
    history = _format_conversation_history(state)
    qtype, conf, reason = classify_query_type(q, conversation_history=history)
    notes.append(f"query_type:{qtype}")
    notes.append(f"query_rewrite:confidence={conf:.3f}")
    threshold = float(cfg.get("confidence_threshold", 0.85))

    if conf < threshold or qtype == "none":
        notes.append("query_rewrite:use_original")
        return QueryRewriteResult(
            query_type="none" if conf < threshold else qtype,
            rewritten_query=q,
            confidence=conf,
            reason=reason,
            notes=notes,
            used_rewrite=False,
        )

    rewritten, splits, rewrite_conf = rewrite_by_query_type(
        q, qtype, conversation_history=history
    )
    final_conf = min(conf, rewrite_conf)
    if final_conf < threshold:
        notes.append("query_rewrite:rewrite_low_conf_use_original")
        return QueryRewriteResult(
            query_type="none",
            rewritten_query=q,
            confidence=final_conf,
            reason=reason,
            notes=notes,
            used_rewrite=False,
        )
    notes.append("query_rewrite:use_rewrite")
    notes.append(f"query_rewrite:rewrite_model_done:{qtype}")
    return QueryRewriteResult(
        query_type=qtype,
        rewritten_query=rewritten or q,
        confidence=final_conf,
        split_queries=splits,
        reason=reason,
        notes=notes,
        used_rewrite=True,
    )


def set_turn_funnel_hint(
    *,
    skip_as_rewrite: bool = False,
    as_intent: str = "",
    enriched_question: str = "",
    query_type: str = "",
    split_queries: list[str] | None = None,
) -> None:
    """写入本轮漏斗提示。"""
    _turn_funnel_hint.set(
        {
            "skip_as_rewrite": bool(skip_as_rewrite),
            "as_intent": str(as_intent or ""),
            "enriched_question": str(enriched_question or ""),
            "query_type": str(query_type or ""),
            "split_queries": list(split_queries or []),
        }
    )


def get_turn_funnel_hint() -> dict[str, Any]:
    """读取本轮漏斗提示。"""
    return dict(_turn_funnel_hint.get() or {})


def clear_turn_funnel_hint() -> None:
    _turn_funnel_hint.set({})


__all__ = [
    "DialogueState",
    "FunnelResult",
    "IntentRuleScore",
    "address_pattern",
    "barcode_re",
    "build_intent_fc_nudge",
    "city_name_pattern",
    "clear_dialogue_state",
    "cn_day_re",
    "cn_month_re",
    "collect_store_candidates",
    "colloquial_sales_markers",
    "colloquial_sql_side_markers",
    "ellipsis_hints",
    "funnel_resolve",
    "get_dialogue_state",
    "get_intent_context_model",
    "get_intent_funnel_config",
    "has_report_exclusive",
    "has_data_category_signal",
    "infer_data_category",
    "infer_data_domain",
    "is_category_sales_aggregate",
    "resolve_rag_data_domain",
    "build_category_dual_queries",
    "data_category_markers",
    "data_category_rag_hints",
    "data_domain_markers",
    "data_domain_rag_hints",
    "intent_prototypes",
    "invalidate_intent_rules_cache",
    "is_order_agg_sql_candidate",
    "layer1",
    "layer1_pattern",
    "layer2",
    "layer2_context",
    "load_intent_rules",
    "looks_like_ellipsis",
    "map_hints",
    "merge_ellipsis_question",
    "mine_and_merge_intent_rules",
    "ops_hard_hints",
    "ops_soft_hints",
    "order_agg_compare",
    "order_agg_metrics",
    "order_lookup_markers",
    "order_no_re",
    "policy",
    "rag_keywords",
    "raw_sql_risk_force_sql_if_order_agg",
    "record_guard_hit",
    "report_exclusive_markers",
    "query_type_resolve",
    "QueryRewriteResult",
    "classify_query_type",
    "rewrite_by_query_type",
    "get_query_rewrite_config",
    "score_intent_rules",
    "security",
    "security_injection_risk_patterns",
    "security_jailbreak_patterns",
    "security_leak_patterns",
    "security_medium_risk_patterns",
    "security_sensitive_patterns",
    "security_whitelist_patterns",
    "set_turn_funnel_hint",
    "get_turn_funnel_hint",
    "clear_turn_funnel_hint",
    "sku_code_re",
    "sql_keywords",
    "update_dialogue_slots",
    "weather_hints",
    "when_rules_none_policy",
]
