# -*- coding: utf-8 -*-
"""美团运营知识库 RAG 问答：扫描、切片、混合检索、Rerank、CLI 问答"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import logging
import os
import pickle
import re
import sys
import threading
import time
import tomllib
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import faiss
import jieba
import lancedb
import numpy as np
import pandas as pd
import yaml
from openai import OpenAI
from rank_bm25 import BM25Okapi
from sentence_transformers import CrossEncoder, SentenceTransformer

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = Path(__file__).resolve().parent.parent
CONFIG_TOML_PATH = PROJECT_ROOT / "config" / "config.toml"
PROMPT_YAML_PATH = PROJECT_ROOT / "config" / "prompt.yaml"

if str(DATA_DIR) not in sys.path:
    sys.path.insert(0, str(DATA_DIR))
from data_sync import (  # noqa: E402
    backfill_chunk_registry_from_index,
    filter_chunks_noadd,
    load_chunk_registry,
    register_chunks_after_persist,
    save_chunk_registry,
)

SCAN_EXTENSIONS = {".csv", ".xlsx", ".md"}
# 商品分类销售仅索引 MD（CSV 由 read_category_sales 导出 MD，见 spec/data_cleaning.md §3.6）
CATEGORY_SALES_MD_ONLY_PREFIX = "美团/商品数据/商品分类销售/"
MAX_EMBED_CHARS = 12000
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")
DATE_RANGE_RE = re.compile(
    r"(\d{8})[-_](\d{8})"
)
BODY_DATE_RE = re.compile(r"日期[:：]\s*(\d{4}-\d{2}-\d{2})")

_config_cache: dict[str, Any] | None = None
_config_mtime: float = 0.0
_prompts_cache: dict[str, Any] | None = None
_prompts_mtime: float = 0.0
_persistence_cache: dict[str, Any] | None = None
# mixed 并行时串行化本地 ST/CE 推理，避免与 SQL Schema Linking 抢同一权重
_LOCAL_MODEL_LOCK = threading.RLock()

logger = logging.getLogger("rag_qa")


@contextmanager
def local_model_lock():
    """本地 Embedding / Rerank 推理互斥锁（可重入）"""
    with _LOCAL_MODEL_LOCK:
        yield


@dataclass
class ChunkRecord:
    """切片记录"""

    chunk_id: str
    source_file: str
    file_type: str
    row_number: int | None
    heading_path: str | None
    data_category: str
    date_range: str
    text: str
    file_mtime: float
    data_domain: str = ""
    char_offset: int | None = None
    heading_level: int | None = None
    parent_chunk_id: str | None = None
    store_name: str = ""
    store_id: str = ""
    store_city: str = ""
    truncated: bool = False
    injection_risk: str = "low"


@dataclass
class RetrievalResult:
    """检索结果"""

    score: float
    vector_score: float
    bm25_score: float
    hybrid_score: float
    is_parent_context: bool
    text: str
    source_file: str
    row_number: int | None
    heading_path: str | None
    parent_chunk_id: str | None
    store_name: str
    store_id: str
    store_city: str
    date_range: str
    chunk_id: str = ""


@dataclass
class RetrievalTrace:
    """检索过程追踪，用于控制台展示过程日志"""

    query: str
    store_id: str | None
    retrieve_k: int
    top_k: int
    use_bm25: bool
    use_rerank: bool
    alpha: float
    vec_results: list[tuple[str, float]]
    bm25_results: list[tuple[str, float]]
    merged: list[tuple[str, float, float, float]]
    reranked: list[tuple[str, float]]
    parent_ids: list[str]
    step_ms: dict[str, float]
    metadata: dict[str, dict[str, Any]]


# ---------------------------------------------------------------------------
# 10.1 配置加载域
# ---------------------------------------------------------------------------


def load_config() -> dict[str, Any]:
    """读取 config.toml，按 mtime 缓存"""
    global _config_cache, _config_mtime
    mtime = CONFIG_TOML_PATH.stat().st_mtime
    if _config_cache is None or mtime != _config_mtime:
        with CONFIG_TOML_PATH.open("rb") as f:
            _config_cache = tomllib.load(f) or {}
        _config_mtime = mtime
    return _config_cache


def load_prompts() -> dict[str, Any]:
    """读取 prompt.yaml 中 rag_qa 节点"""
    global _prompts_cache, _prompts_mtime
    mtime = PROMPT_YAML_PATH.stat().st_mtime
    if _prompts_cache is None or mtime != _prompts_mtime:
        with PROMPT_YAML_PATH.open(encoding="utf-8") as f:
            _prompts_cache = yaml.safe_load(f) or {}
        _prompts_mtime = mtime
    return _prompts_cache


def get_rag_qa_config() -> dict[str, Any]:
    """返回 config.toml -> rag_qa"""
    return load_config().get("rag_qa", {})


def get_store_config() -> dict[str, str]:
    """返回当前门店 store_name / store_id / store_city"""
    store = get_rag_qa_config().get("store", {})
    return {
        "store_name": str(store.get("store_name", "")),
        "store_id": str(store.get("store_id", "")),
        "store_city": str(store.get("store_city", "")),
    }


def get_agicto_credentials() -> tuple[str | None, str | None]:
    """从环境变量或 config.toml -> rag_qa 获取 LLM API 凭证（与 DEV_AGI进行LLM请求.py 一致）"""
    cfg = get_rag_qa_config()
    api_key = os.getenv("DEV_AGI_API_KEY") or cfg.get("dev_agi_api_key") or None
    base_url = os.getenv("DEV_AGI_URL") or cfg.get("dev_agi_url") or None
    return api_key, base_url


def _format_prompt_datetime(template: str) -> str:
    """将 prompt 模板中的占位符替换为运行日与门店信息"""
    if not template or "{" not in template:
        return template
    today = datetime.now().date()
    store = get_store_config()
    return template.format(
        current_date=today.isoformat(),
        current_year=today.year,
        store_name=store.get("store_name", ""),
        store_id=store.get("store_id", ""),
        store_city=store.get("store_city", ""),
        store_context=(
            f"门店：{store.get('store_name', '')}（店铺ID：{store.get('store_id', '')}，"
            f"城市：{store.get('store_city', '')}）"
        ),
    )


def build_rag_system_prompt(*, compact: bool = False) -> str:
    """组装 system prompt（角色 + 反幻觉约束 + 日期时间规则 + 输出格式）"""
    prompts = load_prompts().get("rag_qa", {})
    if compact:
        parts = [
            _format_prompt_datetime(prompts.get("system_prompt_compact", "").strip()),
            prompts.get("anti_hallucination_rules_compact", "").strip()
            or prompts.get("anti_hallucination_rules", "").strip(),
            prompts.get("prompt_injection_rules_compact", "").strip(),
            _format_prompt_datetime(
                prompts.get("date_time_rules_compact", "").strip()
                or prompts.get("date_time_rules", "").strip()
            ),
        ]
    else:
        parts = [
            _format_prompt_datetime(prompts.get("system_prompt", "").strip()),
            prompts.get("anti_hallucination_rules", "").strip(),
            _format_prompt_datetime(prompts.get("date_time_rules", "").strip()),
            prompts.get("response_guidelines", "").strip(),
        ]
    return "\n\n".join(p for p in parts if p)


def _parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).lower() in ("1", "true", "yes")


def _resolve_path(path_value: str) -> Path:
    p = Path(path_value)
    return p if p.is_absolute() else PROJECT_ROOT / p


def _normalize_rel_path(path: Path | str) -> str:
    """统一为 POSIX 相对路径"""
    p = Path(path)
    try:
        rel = p.resolve().relative_to(PROJECT_ROOT.resolve())
    except ValueError:
        rel = p
    return rel.as_posix()


def _setup_logging() -> None:
    if logger.handlers:
        return
    logger.setLevel(logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    logger.addHandler(handler)
    log_path = PROJECT_ROOT / "data" / "rag" / "build.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    logger.addHandler(file_handler)


def _make_chunk_id(source_file: str, key: str) -> str:
    raw = f"{source_file}|{key}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _store_prefix(store: dict[str, str]) -> str:
    return (
        f"[门店] {store['store_name']} | 店铺ID: {store['store_id']} | "
        f"城市: {store['store_city']}"
    )


def _truncate_text(text: str) -> tuple[str, bool]:
    if len(text) <= MAX_EMBED_CHARS:
        return text, False
    lines = text.split("\n")
    kept: list[str] = []
    total = 0
    for line in lines:
        if total + len(line) + 1 > MAX_EMBED_CHARS - 20:
            break
        kept.append(line)
        total += len(line) + 1
    truncated = "\n".join(kept) + "\n...(已截断)"
    return truncated, True


# ---------------------------------------------------------------------------
# 10.2 文件扫描与切片域
# ---------------------------------------------------------------------------


def scan_files(
    root: str | None = None,
    exclude: list[str] | None = None,
    extensions: set[str] | None = None,
) -> list[Path]:
    """递归扫描，返回文件路径列表"""
    cfg = get_rag_qa_config()
    root_path = _resolve_path(root or cfg.get("scan_root", "美团"))
    exclude_list = exclude if exclude is not None else cfg.get("scan_exclude", ["美团/订单数据"])
    exclude_norm = [_normalize_rel_path(e) for e in exclude_list]
    ext_set = extensions or SCAN_EXTENSIONS

    if not root_path.exists():
        logger.warning("扫描根目录不存在: %s", root_path)
        return []

    files: list[Path] = []
    for fp in root_path.rglob("*"):
        if not fp.is_file():
            continue
        if fp.suffix.lower() not in ext_set:
            continue
        rel = _normalize_rel_path(fp)
        if any(rel.startswith(ex) or rel == ex for ex in exclude_norm):
            continue
        if rel.startswith(CATEGORY_SALES_MD_ONLY_PREFIX) and fp.suffix.lower() == ".csv":
            continue
        files.append(fp)
    return sorted(files)


def parse_date_range(filename: str) -> str:
    """从文件名解析日期区间"""
    m = DATE_RANGE_RE.search(filename)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    return ""


def infer_data_category(filepath: str) -> str:
    """从相对路径推断数据类别"""
    rel = _normalize_rel_path(filepath)
    if rel.startswith("美团/商品数据/") or rel == "美团/商品列表.xlsx":
        return "商品"
    if rel.startswith("美团/服务数据/"):
        return "服务"
    if rel.startswith("美团/交易数据/"):
        return "交易"
    if rel.startswith("美团/流量数据/"):
        return "流量"
    return "未知"


# 路径领域 → 规范域名（与意图层 data_domain 对齐）
_DATA_DOMAIN_PATH_RULES: tuple[tuple[str, str], ...] = (
    ("美团/商品数据/商品分类销售/", "商品分类销售"),
    ("美团/商品数据/商品销售/", "商品销售"),
    ("美团/交易数据/门店成交明细/", "门店成交明细"),
    ("美团/交易数据/门店财务明细/", "门店财务明细"),
    ("美团/服务数据/评价数据/", "评价数据"),
    ("美团/流量数据/门店流量明细/", "门店流量明细"),
    ("美团/流量数据/流量渠道明细/", "流量渠道明细"),
)


def infer_data_domain(filepath: str) -> str:
    """从相对路径推断数据领域（细于 data_category）"""
    rel = _normalize_rel_path(filepath)
    if rel == "美团/商品列表.xlsx" or rel.endswith("/商品列表.xlsx"):
        return "商品列表"
    for prefix, domain in _DATA_DOMAIN_PATH_RULES:
        if rel.startswith(prefix):
            return domain
    return "未知"


def resolve_chunk_data_domain(meta: dict[str, Any]) -> str:
    """读取 chunk 领域：优先 metadata.data_domain，缺失则从 source_file 推断"""
    domain = str(meta.get("data_domain") or "").strip()
    if domain:
        return domain
    return infer_data_domain(str(meta.get("source_file") or ""))


def _scan_chunk_injection_risk(text: str) -> str:
    """扫描 chunk 注入风险（索引期与检索期共用）"""
    import sys

    agent_dir = PROJECT_ROOT / "agent"
    if str(agent_dir) not in sys.path:
        sys.path.insert(0, str(agent_dir))
    from prompt_guard import scan_injection_risk

    return scan_injection_risk(text)


def inject_store_metadata(chunk: ChunkRecord, store: dict[str, str]) -> ChunkRecord:
    """为 chunk 写入 store 字段与文本前缀；索引期扫描注入风险"""
    chunk.store_name = store["store_name"]
    chunk.store_id = store["store_id"]
    chunk.store_city = store["store_city"]
    prefix = _store_prefix(store)
    if not chunk.text.startswith("[门店]"):
        chunk.text = f"{prefix}\n{chunk.text}"
    chunk.injection_risk = _scan_chunk_injection_risk(chunk.text)
    return chunk


def _read_csv_with_encoding(filepath: Path) -> pd.DataFrame:
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return pd.read_csv(filepath, encoding=enc, dtype=str, keep_default_na=False)
        except UnicodeDecodeError:
            continue
    raise UnicodeDecodeError("csv", b"", 0, 1, "无法识别 CSV 编码")


def _row_to_text(
    source_file: str,
    row_number: int,
    headers: list[str],
    values: list[str],
    store: dict[str, str],
) -> str:
    parts = []
    for h, v in zip(headers, values):
        val = str(v).replace("\n", " ").replace("\r", " ").strip()
        parts.append(f"{h}: {val}")
    body = " | ".join(parts)
    return (
        f"{_store_prefix(store)}\n"
        f"[来源] {source_file} | 行号: {row_number}\n"
        f"{body}"
    )


def chunk_csv(filepath: Path) -> list[ChunkRecord]:
    """CSV 按行切片；导入前删除全列完全相同的重复行（保留首条）"""
    rel = _normalize_rel_path(filepath)
    store = get_store_config()
    date_range = parse_date_range(filepath.name)
    data_category = infer_data_category(rel)
    data_domain = infer_data_domain(rel)
    file_mtime = filepath.stat().st_mtime

    df = _read_csv_with_encoding(filepath)
    before_rows = len(df)
    df = df.drop_duplicates(keep="first")
    dup_removed = before_rows - len(df)
    if dup_removed:
        logger.info("CSV 去重 %s: 删除 %d 行全列重复", rel, dup_removed)

    headers = [str(c) for c in df.columns]
    chunks: list[ChunkRecord] = []

    for idx, row in df.iterrows():
        row_number = int(idx) + 2
        values = [str(row[c]) for c in df.columns]
        if all(not v.strip() for v in values):
            continue
        text = _row_to_text(rel, row_number, headers, values, store)
        text, truncated = _truncate_text(text)
        chunk_id = _make_chunk_id(rel, str(row_number))
        chunks.append(
            ChunkRecord(
                chunk_id=chunk_id,
                source_file=rel,
                file_type="csv",
                row_number=row_number,
                heading_path=None,
                data_category=data_category,
                date_range=date_range,
                text=text,
                file_mtime=file_mtime,
                data_domain=data_domain,
                store_name=store["store_name"],
                store_id=store["store_id"],
                store_city=store["store_city"],
                truncated=truncated,
            )
        )
    return chunks


def chunk_xlsx(
    filepath: Path,
    header_row: int | None = None,
    data_start_row: int | None = None,
) -> list[ChunkRecord]:
    """XLSX 按行切片"""
    cfg = get_rag_qa_config()
    header_row = header_row or int(cfg.get("xlsx_header_row", 1))
    data_start_row = data_start_row or int(cfg.get("xlsx_data_start_row", 3))

    rel = _normalize_rel_path(filepath)
    store = get_store_config()
    date_range = parse_date_range(filepath.name)
    data_category = infer_data_category(rel)
    data_domain = infer_data_domain(rel)
    file_mtime = filepath.stat().st_mtime

    df = pd.read_excel(
        filepath,
        sheet_name=0,
        header=header_row - 1,
        dtype=str,
    )
    df = df.fillna("")
    headers = [str(c) for c in df.columns]
    chunks: list[ChunkRecord] = []

    for i in range(data_start_row - header_row - 1, len(df)):
        row = df.iloc[i]
        row_number = i + header_row + 1
        values = [str(row[c]) for c in df.columns]
        if all(not v.strip() for v in values):
            continue
        text = _row_to_text(rel, row_number, headers, values, store)
        text, truncated = _truncate_text(text)
        chunk_id = _make_chunk_id(rel, str(row_number))
        chunks.append(
            ChunkRecord(
                chunk_id=chunk_id,
                source_file=rel,
                file_type="xlsx",
                row_number=row_number,
                heading_path=None,
                data_category=data_category,
                date_range=date_range,
                text=text,
                file_mtime=file_mtime,
                data_domain=data_domain,
                store_name=store["store_name"],
                store_id=store["store_id"],
                store_city=store["store_city"],
                truncated=truncated,
            )
        )
    return chunks


def _heading_path_part(title_line: str) -> str:
    m = re.match(r"^#{1,6}\s+(.+)$", title_line.strip())
    if not m:
        return title_line.strip()
    raw = m.group(1).strip()
    for sep in ("：", ":"):
        if sep in raw:
            left, right = raw.split(sep, 1)
            return f"{left.strip()}:{right.strip()}"
    return raw


def chunk_md(filepath: Path) -> list[ChunkRecord]:
    """MD 按全部标题层级切片，写入 parent_chunk_id"""
    rel = _normalize_rel_path(filepath)
    store = get_store_config()
    date_range = parse_date_range(filepath.name)
    data_category = infer_data_category(rel)
    data_domain = infer_data_domain(rel)
    file_mtime = filepath.stat().st_mtime
    content = filepath.read_text(encoding="utf-8")
    lines = content.splitlines()

    global_prefix_lines: list[str] = []
    first_heading_idx: int | None = None
    for i, line in enumerate(lines):
        if HEADING_RE.match(line):
            first_heading_idx = i
            break
        if line.startswith(">"):
            global_prefix_lines.append(line)
    global_prefix = "\n".join(global_prefix_lines)
    if global_prefix:
        global_prefix += "\n\n"

    headings: list[dict[str, Any]] = []
    for i, line in enumerate(lines):
        m = HEADING_RE.match(line)
        if m:
            headings.append(
                {
                    "level": len(m.group(1)),
                    "line_idx": i,
                    "raw_line": line,
                    "char_offset": sum(len(l) + 1 for l in lines[:i]),
                }
            )

    chunks: list[ChunkRecord] = []
    line_to_chunk_id: dict[int, str] = {}

    if not headings:
        text = f"{_store_prefix(store)}\n{content.strip()}"
        text, truncated = _truncate_text(text)
        chunk_id = _make_chunk_id(rel, "full")
        chunks.append(
            ChunkRecord(
                chunk_id=chunk_id,
                source_file=rel,
                file_type="md",
                row_number=None,
                heading_path=None,
                data_category=data_category,
                date_range=date_range,
                text=text,
                file_mtime=file_mtime,
                data_domain=data_domain,
                char_offset=0,
                heading_level=None,
                parent_chunk_id=None,
                store_name=store["store_name"],
                store_id=store["store_id"],
                store_city=store["store_city"],
                truncated=truncated,
            )
        )
        return chunks

    stack: list[tuple[int, str, str]] = []

    for idx, h in enumerate(headings):
        level = h["level"]
        while stack and stack[-1][0] >= level:
            stack.pop()

        parent_chunk_id = stack[-1][2] if stack else None
        # 优先在第一个子标题处截断，避免父块重复嵌入子块正文（spec §3.4）
        end_line = len(lines)
        for j in range(idx + 1, len(headings)):
            if headings[j]["level"] > level:
                end_line = headings[j]["line_idx"]
                break
            if headings[j]["level"] <= level:
                end_line = headings[j]["line_idx"]
                break

        section_lines = lines[h["line_idx"] : end_line]
        body = "\n".join(section_lines).strip()
        if not body:
            continue

        ancestor_lines = [item[1] for item in stack]
        path_parts = [_heading_path_part(x) for x in ancestor_lines]
        path_parts.append(_heading_path_part(h["raw_line"]))
        heading_path = " > ".join(path_parts)

        text_parts = [_store_prefix(store)]
        if global_prefix:
            text_parts.append(global_prefix.rstrip())
        text_parts.extend(ancestor_lines)
        text_parts.append(body)
        text = "\n".join(text_parts)
        text, truncated = _truncate_text(text)

        chunk_id = _make_chunk_id(rel, heading_path)
        line_to_chunk_id[h["line_idx"]] = chunk_id
        chunk = ChunkRecord(
            chunk_id=chunk_id,
            source_file=rel,
            file_type="md",
            row_number=None,
            heading_path=heading_path,
            data_category=data_category,
            date_range=date_range,
            text=text,
            file_mtime=file_mtime,
            data_domain=data_domain,
            char_offset=h["char_offset"],
            heading_level=level,
            parent_chunk_id=parent_chunk_id,
            store_name=store["store_name"],
            store_id=store["store_id"],
            store_city=store["store_city"],
            truncated=truncated,
        )
        chunks.append(chunk)
        stack.append((level, h["raw_line"], chunk_id))

    return chunks


def chunk_file(filepath: Path) -> list[ChunkRecord]:
    """按扩展名分发切片方法"""
    suffix = filepath.suffix.lower()
    if suffix == ".csv":
        return chunk_csv(filepath)
    if suffix == ".xlsx":
        return chunk_xlsx(filepath)
    if suffix == ".md":
        return chunk_md(filepath)
    return []


def build_stores_summary(chunks: list[ChunkRecord]) -> list[dict[str, Any]]:
    """汇总门店列表，生成 stores.pkl 内容"""
    counter: dict[str, dict[str, Any]] = {}
    for c in chunks:
        sid = c.store_id
        if sid not in counter:
            counter[sid] = {
                "store_id": c.store_id,
                "store_name": c.store_name,
                "store_city": c.store_city,
                "chunk_count": 0,
            }
        counter[sid]["chunk_count"] += 1
    return list(counter.values())


def resolve_parent_chunks(
    chunk_ids: list[str],
    metadata: dict[str, dict[str, Any]],
    include_ancestors: bool = True,
) -> list[str]:
    """MD 父块召回，返回需追加的父块 chunk_id 列表（父在前）"""
    parent_ids: list[str] = []
    seen: set[str] = set(chunk_ids)

    for cid in chunk_ids:
        meta = metadata.get(cid, {})
        current = meta.get("parent_chunk_id")
        chain: list[str] = []
        while current and current not in seen:
            chain.append(current)
            seen.add(current)
            if not include_ancestors:
                break
            current = metadata.get(current, {}).get("parent_chunk_id")
        parent_ids.extend(reversed(chain))

    ordered: list[str] = []
    added: set[str] = set()
    for pid in parent_ids:
        if pid not in added and pid not in chunk_ids:
            ordered.append(pid)
            added.add(pid)
    return ordered


# ---------------------------------------------------------------------------
# 10.3 Embedding 与 Rerank 域
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def get_embedding_model() -> SentenceTransformer:
    """懒加载 SentenceTransformer 单例"""
    cfg = get_rag_qa_config()
    model_path = cfg.get("embedding_model", r"D:/dev/models/BAAI/bge-m3")
    logger.info("加载 Embedding 模型: %s", model_path)
    return SentenceTransformer(model_path)


def generate_embedding(text: str) -> np.ndarray:
    """单条文本 -> float32[1024]"""
    cfg = get_rag_qa_config()
    normalize = _parse_bool(cfg.get("normalize_embeddings", True))
    model = get_embedding_model()
    with local_model_lock():
        vec = model.encode(text, normalize_embeddings=normalize)
    return np.asarray(vec, dtype=np.float32)


def generate_embeddings_batch(
    texts: list[str],
    batch_size: int | None = None,
) -> np.ndarray:
    """批量编码"""
    if not texts:
        dim = int(get_rag_qa_config().get("embedding_dim", 1024))
        return np.zeros((0, dim), dtype=np.float32)
    cfg = get_rag_qa_config()
    batch_size = batch_size or int(cfg.get("batch_size", 32))
    normalize = _parse_bool(cfg.get("normalize_embeddings", True))
    model = get_embedding_model()
    with local_model_lock():
        vectors = model.encode(
            texts,
            batch_size=batch_size,
            normalize_embeddings=normalize,
            show_progress_bar=len(texts) > 100,
        )
    return np.asarray(vectors, dtype=np.float32)


@lru_cache(maxsize=1)
def get_rerank_model() -> CrossEncoder:
    """懒加载 CrossEncoder 单例"""
    cfg = get_rag_qa_config()
    model_path = cfg.get("rerank_model", r"D:/dev/models/BAAI/bge-reranker-v2-m3")
    logger.info("加载 Rerank 模型: %s", model_path)
    return CrossEncoder(model_path)


def rerank(
    query: str,
    candidates: list[tuple[str, dict[str, Any]]],
    top_k: int,
) -> list[tuple[str, float, dict[str, Any]]]:
    """bge-reranker 对候选重排"""
    if not candidates:
        return []
    cfg = get_rag_qa_config()
    batch_size = int(cfg.get("rerank_batch_size", 16))
    model = get_rerank_model()
    pairs = [(query, meta["text"]) for _, meta in candidates]
    scores: list[float] = []
    with local_model_lock():
        for i in range(0, len(pairs), batch_size):
            batch = pairs[i : i + batch_size]
            batch_scores = model.predict(batch)
            scores.extend(float(s) for s in batch_scores)
    ranked = sorted(
        zip(candidates, scores),
        key=lambda x: x[1],
        reverse=True,
    )
    return [(cid, score, meta) for (cid, meta), score in ranked[:top_k]]


def warmup_models(
    include_rerank: bool = True,
    include_index: bool = True,
    run_dummy_infer: bool = True,
) -> None:
    """预加载 Embedding / Rerank / Faiss 索引，并可选跑一次空推理"""
    get_embedding_model()
    if include_rerank:
        get_rerank_model()
    if include_index:
        try:
            load_persistence()
            logger.info("RAG 索引已预热进内存")
        except FileNotFoundError as exc:
            logger.warning("跳过索引预热（索引不存在）: %s", exc)
    if run_dummy_infer:
        # 触发 CUDA/ORT 首次编译，避免首问再付冷启动
        generate_embedding("预热")
        if include_rerank:
            rerank("预热", [("warmup", {"text": "预热文本"})], top_k=1)


def _get_build_batch_size() -> int:
    """建库 Embedding 批大小"""
    cfg = get_rag_qa_config()
    return int(cfg.get("batch_size", 32))


def _index_size_mb(paths: dict[str, Path]) -> float:
    if paths["index"].exists():
        return paths["index"].stat().st_size / (1024 * 1024)
    return 0.0


def _ensure_agent_on_path() -> None:
    """保证可 import agent/ 下的 nanobot_config（Langfuse 埋点）"""
    agent_dir = str(PROJECT_ROOT / "agent")
    if agent_dir not in sys.path:
        sys.path.insert(0, agent_dir)


@contextmanager
def _langfuse_span(name: str, *, input_data: dict[str, Any] | None = None):
    """Langfuse observation；未启用时为空上下文"""
    _ensure_agent_on_path()
    from nanobot_config import _start_langfuse_span, is_langfuse_enabled

    with _start_langfuse_span(name) as span:
        if input_data is not None and is_langfuse_enabled():
            from langfuse import get_client

            get_client().update_current_span(input=input_data)
        yield span


def _update_rag_search_span_output(
    *,
    step_ms: dict[str, float],
    hit_ids: list[str],
    parent_ids: list[str],
    results: list[RetrievalResult],
    data_category: str | None,
    data_domain: str | None = None,
) -> None:
    """回写 rag_search span 的 output（耗时拆解 + top 命中）"""
    _ensure_agent_on_path()
    from nanobot_config import is_langfuse_enabled

    if not is_langfuse_enabled():
        return
    from langfuse import get_client

    top_hits: list[dict[str, Any]] = []
    for r in results:
        if r.is_parent_context:
            continue
        top_hits.append(
            {
                "source_file": r.source_file,
                "score": round(float(r.score), 4),
                "date_range": r.date_range or "",
                "chunk_id": (r.chunk_id or "")[:8],
            }
        )
        if len(top_hits) >= 5:
            break
    get_client().update_current_span(
        output={
            "direct_hits": len(hit_ids),
            "parent_hits": len(parent_ids),
            "data_category": data_category or "",
            "data_domain": data_domain or "",
            "step_ms": {k: round(v, 1) for k, v in step_ms.items()},
            "total_ms": round(sum(step_ms.values()), 1),
            "top_hits": top_hits,
        }
    )


@contextmanager
def _measure_step(step_ms: dict[str, float], name: str):
    """计时单个检索阶段，并挂 Langfuse 子 span（rag_{name}）"""
    t0 = time.time()
    with _langfuse_span(f"rag_{name}"):
        yield
    step_ms[name] = (time.time() - t0) * 1000


# ---------------------------------------------------------------------------
# 10.4 向量存储域
# ---------------------------------------------------------------------------


def _faiss_paths() -> dict[str, Path]:
    cfg = get_rag_qa_config()
    base = _resolve_path(cfg.get("faiss_index_path", "data/rag/faiss_index"))
    base.mkdir(parents=True, exist_ok=True)
    return {
        "base": base,
        "index": base / "index.faiss",
        "metadata": base / "metadata.pkl",
        "page_info": base / "page_info.pkl",
        "bm25": base / "bm25_index.pkl",
        "stores": base / "stores.pkl",
        "build_meta": base / "build_meta.json",
    }


def _lancedb_path() -> Path:
    cfg = get_rag_qa_config()
    path = _resolve_path(cfg.get("lancedb_path", "data/rag/lancedb_data"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def init_lancedb(path: Path | None = None) -> Any:
    """连接 LanceDB"""
    db_path = path or _lancedb_path()
    return lancedb.connect(str(db_path))


def _chunk_to_lance_row(chunk: ChunkRecord, vector: np.ndarray) -> dict[str, Any]:
    return {
        "id": chunk.chunk_id,
        "text": chunk.text,
        "vector": vector.tolist(),
        "source_file": chunk.source_file,
        "file_type": chunk.file_type,
        "data_category": chunk.data_category,
        "data_domain": chunk.data_domain,
        "date_range": chunk.date_range,
        "row_number": chunk.row_number if chunk.row_number is not None else -1,
        "heading_path": chunk.heading_path or "",
        "parent_chunk_id": chunk.parent_chunk_id or "",
        "store_name": chunk.store_name,
        "store_id": chunk.store_id,
        "store_city": chunk.store_city,
        "file_mtime": float(chunk.file_mtime),
    }


def write_chunks_to_lancedb(
    chunks: list[ChunkRecord],
    vectors: np.ndarray,
    full_replace: bool = True,
) -> None:
    """全量或 upsert 写入 knowledge 表"""
    db = init_lancedb()
    rows = [_chunk_to_lance_row(c, vectors[i]) for i, c in enumerate(chunks)]
    if not rows:
        return
    if full_replace:
        try:
            db.drop_table("knowledge")
        except Exception:
            pass
        db.create_table("knowledge", rows, mode="overwrite")
        return
    try:
        db.create_table("knowledge", rows, mode="append")
    except Exception:
        db.create_table("knowledge", rows, mode="overwrite")


def delete_chunks_by_source_file(source_file: str) -> None:
    """按源文件删除 LanceDB 记录"""
    db = init_lancedb()
    try:
        table = db.open_table("knowledge")
    except Exception:
        return
    escaped = source_file.replace("'", "''")
    table.delete(f"source_file = '{escaped}'")


def _tokenize_for_bm25(text: str) -> list[str]:
    tokens = jieba.lcut(text)
    return [t for t in tokens if t.strip() and len(t.strip()) > 1]


def build_bm25_index(chunks: list[ChunkRecord]) -> dict[str, Any]:
    """构建 BM25Okapi 语料"""
    tokenized = [_tokenize_for_bm25(c.text) for c in chunks]
    chunk_ids = [c.chunk_id for c in chunks]
    bm25 = BM25Okapi(tokenized)
    return {"bm25": bm25, "tokenized_corpus": tokenized, "chunk_ids": chunk_ids}


def build_faiss_index(vectors: np.ndarray) -> faiss.Index:
    """构建 IndexFlatIP（faiss-cpu）"""
    dim = vectors.shape[1]
    cpu_index = faiss.IndexFlatIP(dim)
    if vectors.shape[0] == 0:
        return cpu_index

    cpu_index.add(vectors)
    return cpu_index


def _chunk_to_metadata_dict(
    c: ChunkRecord,
    chunk_index: int,
    store: dict[str, str] | None = None,
) -> dict[str, Any]:
    store = store or {}
    return {
        "chunk_id": c.chunk_id,
        "source_file": c.source_file,
        "file_type": c.file_type,
        "chunk_index": chunk_index,
        "row_number": c.row_number,
        "heading_path": c.heading_path,
        "parent_chunk_id": c.parent_chunk_id,
        "store_name": c.store_name or store.get("store_name", ""),
        "store_id": c.store_id or store.get("store_id", ""),
        "store_city": c.store_city or store.get("store_city", ""),
        "data_category": c.data_category,
        "data_domain": c.data_domain or infer_data_domain(c.source_file),
        "date_range": c.date_range,
        "text": c.text,
        "file_mtime": c.file_mtime,
        "truncated": c.truncated,
    }


def _chunk_to_page_info_entry(
    c: ChunkRecord,
    faiss_id: int,
    store: dict[str, str] | None = None,
) -> dict[str, Any]:
    store = store or {}
    return {
        "faiss_id": faiss_id,
        "chunk_id": c.chunk_id,
        "source_file": c.source_file,
        "row_number": c.row_number,
        "heading_path": c.heading_path,
        "char_offset": c.char_offset,
        "store_id": c.store_id or store.get("store_id", ""),
    }


def _dedupe_chunks_by_id(chunks: list[ChunkRecord]) -> list[ChunkRecord]:
    """同一 chunk_id 仅保留首条，避免 Faiss 向量数与 metadata 不一致"""
    seen: set[str] = set()
    deduped: list[ChunkRecord] = []
    for c in chunks:
        if c.chunk_id in seen:
            continue
        seen.add(c.chunk_id)
        deduped.append(c)
    removed = len(chunks) - len(deduped)
    if removed:
        logger.info("chunk_id 去重: 删除 %d 条重复 chunk", removed)
    return deduped


def _build_metadata_and_page_info(
    chunks: list[ChunkRecord],
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    metadata: dict[str, dict[str, Any]] = {}
    page_info: list[dict[str, Any]] = []
    for i, c in enumerate(chunks):
        meta = _chunk_to_metadata_dict(c, i)
        metadata[c.chunk_id] = meta
        page_info.append(_chunk_to_page_info_entry(c, i))
    return metadata, page_info


def _read_persistence_files(paths: dict[str, Path]) -> dict[str, Any]:
    """从磁盘读取索引与元数据（不含进程缓存、不含 GPU）"""
    index = faiss.read_index(str(paths["index"]))
    with paths["metadata"].open("rb") as f:
        metadata = pickle.load(f)
    with paths["page_info"].open("rb") as f:
        page_info = pickle.load(f)
    with paths["bm25"].open("rb") as f:
        bm25_data = pickle.load(f)
    stores: list[dict[str, Any]] = []
    if paths["stores"].exists():
        with paths["stores"].open("rb") as f:
            stores = pickle.load(f)
    return {
        "index": index,
        "metadata": metadata,
        "page_info": page_info,
        "bm25_data": bm25_data,
        "stores": stores,
    }


def save_persistence(
    faiss_index: faiss.Index,
    metadata: dict[str, dict[str, Any]],
    page_info: list[dict[str, Any]],
    bm25_data: dict[str, Any],
    stores: list[dict[str, Any]],
    paths: dict[str, Path] | None = None,
) -> None:
    """保存全套索引文件"""
    paths = paths or _faiss_paths()
    faiss.write_index(faiss_index, str(paths["index"]))
    with paths["metadata"].open("wb") as f:
        pickle.dump(metadata, f)
    with paths["page_info"].open("wb") as f:
        pickle.dump(page_info, f)
    with paths["bm25"].open("wb") as f:
        pickle.dump(bm25_data, f)
    with paths["stores"].open("wb") as f:
        pickle.dump(stores, f)
    build_meta = _sync_build_meta_from_index(paths)
    _save_build_meta(build_meta, paths)
    global _persistence_cache
    _persistence_cache = None


def load_persistence(paths: dict[str, Path] | None = None) -> dict[str, Any]:
    """加载索引到内存（进程内缓存）"""
    global _persistence_cache
    if _persistence_cache is not None:
        return _persistence_cache

    paths = paths or _faiss_paths()
    if not paths["index"].exists():
        raise FileNotFoundError(f"索引不存在，请先执行 build: {paths['index']}")

    data = _read_persistence_files(paths)
    data["paths"] = paths
    _persistence_cache = data
    return _persistence_cache


def filter_by_store_id(
    chunk_ids: list[str],
    metadata: dict[str, dict[str, Any]],
    store_id: str | None,
) -> list[str]:
    """按 store_id 过滤检索候选"""
    if not store_id:
        return chunk_ids
    return [cid for cid in chunk_ids if metadata.get(cid, {}).get("store_id") == store_id]


def filter_by_data_category(
    chunk_ids: list[str],
    metadata: dict[str, dict[str, Any]],
    data_category: str | None,
) -> list[str]:
    """按 metadata.data_category 过滤检索候选"""
    cat = str(data_category or "").strip()
    if not cat:
        return chunk_ids
    return [
        cid
        for cid in chunk_ids
        if str(metadata.get(cid, {}).get("data_category") or "").strip() == cat
    ]


def filter_by_data_domain(
    chunk_ids: list[str],
    metadata: dict[str, dict[str, Any]],
    data_domain: str | None,
) -> list[str]:
    """按 metadata.data_domain（缺省则从 source_file 推断）过滤检索候选"""
    domain = str(data_domain or "").strip()
    if not domain:
        return chunk_ids
    return [
        cid
        for cid in chunk_ids
        if resolve_chunk_data_domain(metadata.get(cid, {})) == domain
    ]


def _parse_iso_date(value: str) -> date | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        if len(raw) == 8 and raw.isdigit():
            return date(int(raw[:4]), int(raw[4:6]), int(raw[6:8]))
        return date.fromisoformat(raw[:10])
    except Exception:
        return None


def parse_metadata_date_range(date_range: str) -> tuple[date, date] | None:
    """解析 metadata.date_range（如 20260501-20260530）为日期闭区间"""
    raw = str(date_range or "").strip()
    if not raw:
        return None
    m = DATE_RANGE_RE.search(raw.replace("_", "-"))
    if not m:
        return None
    start = _parse_iso_date(m.group(1))
    end = _parse_iso_date(m.group(2))
    if start is None or end is None:
        return None
    if end < start:
        start, end = end, start
    return start, end


def time_overlap_score(
    query_start: str | None,
    query_end: str | None,
    meta_date_range: str,
    text: str = "",
) -> float:
    """
    问句时间与切片时间重合分 [0,1]。
    优先：正文「日期: YYYY-MM-DD」落在问句区间 → 1.0；
    否则用文件级 date_range 与问句区间的交集 / 问句跨度。
    """
    q_start = _parse_iso_date(str(query_start or ""))
    q_end = _parse_iso_date(str(query_end or ""))
    if q_start is None and q_end is None:
        return 0.0
    if q_start is None:
        q_start = q_end
    if q_end is None:
        q_end = q_start
    assert q_start is not None and q_end is not None
    if q_end < q_start:
        q_start, q_end = q_end, q_start

    body_m = BODY_DATE_RE.search(str(text or ""))
    if body_m:
        body_d = _parse_iso_date(body_m.group(1))
        if body_d is not None:
            return 1.0 if q_start <= body_d <= q_end else 0.0

    span = parse_metadata_date_range(meta_date_range)
    if span is None:
        return 0.0
    c_start, c_end = span
    inter_start = max(q_start, c_start)
    inter_end = min(q_end, c_end)
    if inter_end < inter_start:
        return 0.0
    q_days = (q_end - q_start).days + 1
    inter_days = (inter_end - inter_start).days + 1
    return float(inter_days) / float(max(q_days, 1))


def filter_by_time_range(
    chunk_ids: list[str],
    metadata: dict[str, dict[str, Any]],
    time_start: str | None,
    time_end: str | None,
) -> list[str]:
    """保留与问句时间有重合的候选（文件级 date_range 或正文日期）"""
    if not time_start and not time_end:
        return chunk_ids
    out: list[str] = []
    for cid in chunk_ids:
        meta = metadata.get(cid, {})
        score = time_overlap_score(
            time_start,
            time_end,
            str(meta.get("date_range") or ""),
            str(meta.get("text") or ""),
        )
        if score > 0:
            out.append(cid)
    return out


def build_allowed_chunk_ids(
    metadata: dict[str, dict[str, Any]],
    *,
    store_id: str | None = None,
    data_category: str | None = None,
    data_domain: str | None = None,
    time_start: str | None = None,
    time_end: str | None = None,
) -> list[str]:
    """先按门店 / 分类 / 领域 / 时间收窄检索宇宙（元数据先筛）"""
    ids = list(metadata.keys())
    if store_id:
        ids = filter_by_store_id(ids, metadata, store_id)
    if data_category:
        ids = filter_by_data_category(ids, metadata, data_category)
    if data_domain:
        ids = filter_by_data_domain(ids, metadata, data_domain)
    if time_start or time_end:
        ids = filter_by_time_range(ids, metadata, time_start, time_end)
    return ids


def _filter_search_results(
    results: list[tuple[str, float]],
    metadata: dict[str, dict[str, Any]],
    store_id: str | None,
    data_category: str | None = None,
    data_domain: str | None = None,
    time_start: str | None = None,
    time_end: str | None = None,
    *,
    apply_time_filter: bool = False,
) -> list[tuple[str, float]]:
    """过滤检索得分列表中的门店 / data_category / data_domain / 时间候选"""
    filtered = results
    if store_id:
        allowed = set(filter_by_store_id([cid for cid, _ in filtered], metadata, store_id))
        filtered = [(cid, score) for cid, score in filtered if cid in allowed]
    if data_category:
        allowed_cat = set(
            filter_by_data_category([cid for cid, _ in filtered], metadata, data_category)
        )
        filtered = [(cid, score) for cid, score in filtered if cid in allowed_cat]
    if data_domain:
        allowed_dom = set(
            filter_by_data_domain([cid for cid, _ in filtered], metadata, data_domain)
        )
        filtered = [(cid, score) for cid, score in filtered if cid in allowed_dom]
    if apply_time_filter and (time_start or time_end):
        allowed_t = set(
            filter_by_time_range(
                [cid for cid, _ in filtered],
                metadata,
                time_start,
                time_end,
            )
        )
        filtered = [(cid, score) for cid, score in filtered if cid in allowed_t]
    return filtered


def apply_time_overlap_boost(
    merged: list[tuple[str, float, float, float]],
    metadata: dict[str, dict[str, Any]],
    time_start: str | None,
    time_end: str | None,
    *,
    lambda_time: float,
) -> list[tuple[str, float, float, float]]:
    """分类命中后加大时间权重：final = (1-λ)*hybrid + λ*time_overlap（hybrid 已为[0,1]）"""
    lam = float(lambda_time)
    if lam <= 0 or (not time_start and not time_end) or not merged:
        return merged

    boosted: list[tuple[str, float, float, float]] = []
    for cid, hybrid, v, b in merged:
        meta = metadata.get(cid, {})
        t_score = time_overlap_score(
            time_start,
            time_end,
            str(meta.get("date_range") or ""),
            str(meta.get("text") or ""),
        )
        final = (1.0 - lam) * float(hybrid) + lam * t_score
        boosted.append((cid, final, v, b))
    boosted.sort(key=lambda x: x[1], reverse=True)
    return boosted


def search_faiss(
    query_vector: np.ndarray,
    retrieve_k: int,
    persistence: dict[str, Any] | None = None,
) -> list[tuple[str, float]]:
    """Faiss 向量检索"""
    data = persistence or load_persistence()
    index = data["index"]
    page_info = data["page_info"]
    if index.ntotal == 0:
        return []

    q = query_vector.reshape(1, -1).astype(np.float32)
    k = min(retrieve_k, index.ntotal)
    scores, indices = index.search(q, k)
    results: list[tuple[str, float]] = []
    for score, idx in zip(scores[0], indices[0]):
        if idx < 0:
            continue
        info = page_info[idx]
        cid = info["chunk_id"]
        results.append((cid, float(score)))
    return results


def search_faiss_in_allowed(
    query_vector: np.ndarray,
    allowed_ids: set[str] | list[str],
    retrieve_k: int,
    persistence: dict[str, Any] | None = None,
) -> list[tuple[str, float]]:
    """仅在允许的 chunk 子集内做向量内积排序（分类∩时间先筛后再检索）"""
    allowed = {str(x) for x in allowed_ids if str(x)}
    if not allowed or retrieve_k <= 0:
        return []
    data = persistence or load_persistence()
    index = data["index"]
    page_info = data["page_info"]
    if index.ntotal == 0 or not page_info:
        return []

    q = query_vector.reshape(-1).astype(np.float32)
    # chunk_id -> faiss 行号（同一 id 多行时取最高分）
    best: dict[str, float] = {}
    for idx, info in enumerate(page_info):
        cid = str(info.get("chunk_id") or "")
        if cid not in allowed:
            continue
        vec = np.asarray(index.reconstruct(int(idx)), dtype=np.float32).reshape(-1)
        score = float(np.dot(q, vec))
        prev = best.get(cid)
        if prev is None or score > prev:
            best[cid] = score
    ranked = sorted(best.items(), key=lambda x: x[1], reverse=True)
    return ranked[:retrieve_k]


def search_bm25(
    query: str,
    retrieve_k: int,
    persistence: dict[str, Any] | None = None,
) -> list[tuple[str, float]]:
    """BM25 关键词检索"""
    data = persistence or load_persistence()
    bm25_data = data["bm25_data"]
    bm25: BM25Okapi = bm25_data["bm25"]
    chunk_ids: list[str] = bm25_data["chunk_ids"]
    if not chunk_ids:
        return []

    tokens = _tokenize_for_bm25(query)
    if not tokens:
        return []
    scores = bm25.get_scores(tokens)
    ranked = sorted(enumerate(scores), key=lambda x: x[1], reverse=True)
    results: list[tuple[str, float]] = []
    for idx, score in ranked[:retrieve_k]:
        if score <= 0:
            continue
        results.append((chunk_ids[idx], float(score)))
    return results


def search_bm25_in_allowed(
    query: str,
    allowed_ids: set[str] | list[str],
    retrieve_k: int,
    persistence: dict[str, Any] | None = None,
) -> list[tuple[str, float]]:
    """仅在允许的 chunk 子集内做 BM25 排序"""
    allowed = {str(x) for x in allowed_ids if str(x)}
    if not allowed or retrieve_k <= 0:
        return []
    data = persistence or load_persistence()
    bm25_data = data["bm25_data"]
    bm25: BM25Okapi = bm25_data["bm25"]
    chunk_ids: list[str] = bm25_data["chunk_ids"]
    if not chunk_ids:
        return []

    tokens = _tokenize_for_bm25(query)
    if not tokens:
        return []
    scores = bm25.get_scores(tokens)
    ranked: list[tuple[str, float]] = []
    for idx, score in enumerate(scores):
        if score <= 0:
            continue
        cid = chunk_ids[idx]
        if cid not in allowed:
            continue
        ranked.append((cid, float(score)))
    ranked.sort(key=lambda x: x[1], reverse=True)
    return ranked[:retrieve_k]


def hybrid_merge(
    vec_results: list[tuple[str, float]],
    bm25_results: list[tuple[str, float]],
    alpha: float,
) -> list[tuple[str, float, float, float]]:
    """融合两路候选并去重，返回 (chunk_id, hybrid, vec, bm25)"""
    vec_map = {cid: s for cid, s in vec_results}
    bm25_map = {cid: s for cid, s in bm25_results}
    all_ids = list(dict.fromkeys(list(vec_map.keys()) + list(bm25_map.keys())))

    def _norm(scores: list[float]) -> dict[float, float]:
        if not scores:
            return {}
        mn, mx = min(scores), max(scores)
        if mx == mn:
            return {s: 1.0 for s in scores}
        return {s: (s - mn) / (mx - mn) for s in scores}

    vec_vals = list(vec_map.values())
    bm25_vals = list(bm25_map.values())
    vec_norm_map = _norm(vec_vals)
    bm25_norm_map = _norm(bm25_vals)

    merged: list[tuple[str, float, float, float]] = []
    for cid in all_ids:
        v = vec_map.get(cid, 0.0)
        b = bm25_map.get(cid, 0.0)
        v_n = vec_norm_map.get(v, 0.0) if cid in vec_map else 0.0
        b_n = bm25_norm_map.get(b, 0.0) if cid in bm25_map else 0.0
        hybrid = alpha * v_n + (1 - alpha) * b_n
        merged.append((cid, hybrid, v, b))
    merged.sort(key=lambda x: x[1], reverse=True)
    return merged


# ---------------------------------------------------------------------------
# 10.5 问答域
# ---------------------------------------------------------------------------


def _collect_all_chunks(incremental: bool) -> list[ChunkRecord]:
    """扫描并切片，支持增量合并"""
    store = get_store_config()
    files = scan_files()
    all_chunks: list[ChunkRecord] = []
    existing_meta: dict[str, dict[str, Any]] = {}
    paths = _faiss_paths()

    if incremental and paths["metadata"].exists():
        with paths["metadata"].open("rb") as f:
            existing_meta = pickle.load(f)

    file_to_old_ids: dict[str, list[str]] = {}
    for cid, meta in existing_meta.items():
        sf = meta.get("source_file", "")
        file_to_old_ids.setdefault(sf, []).append(cid)

    kept_chunks: list[ChunkRecord] = []
    if incremental and existing_meta:
        scanned_files = {_normalize_rel_path(f) for f in files}
        for sf, ids in file_to_old_ids.items():
            if sf not in scanned_files:
                continue
        for cid, meta in existing_meta.items():
            sf = meta["source_file"]
            fp = PROJECT_ROOT / sf.replace("/", "\\") if "\\" not in sf else PROJECT_ROOT / sf
            if not fp.exists():
                continue
            current_mtime = fp.stat().st_mtime
            if abs(current_mtime - meta.get("file_mtime", 0)) < 0.01:
                kept_chunks.append(_chunk_record_from_metadata(meta))

    for fp in files:
        rel = _normalize_rel_path(fp)
        need_process = True
        if incremental and kept_chunks:
            old_mtime = None
            for c in kept_chunks:
                if c.source_file == rel:
                    old_mtime = c.file_mtime
                    break
            if old_mtime is not None and abs(fp.stat().st_mtime - old_mtime) < 0.01:
                need_process = False
        if not need_process:
            continue
        try:
            chunks = chunk_file(fp)
            for c in chunks:
                inject_store_metadata(c, store)
            all_chunks.extend(chunks)
            logger.info("切片 %s -> %d chunks", rel, len(chunks))
        except Exception as exc:
            logger.error("文件切片失败 %s: %s", rel, exc)

    if incremental:
        changed_files = {c.source_file for c in all_chunks}
        merged = [c for c in kept_chunks if c.source_file not in changed_files]
        merged.extend(all_chunks)
        return merged

    for c in all_chunks:
        inject_store_metadata(c, store)
    return all_chunks


def _count_chunks_by_stage(
    page_info: list[dict[str, Any]],
    metadata: dict[str, dict[str, Any]],
) -> dict[str, int]:
    """按 build_stages 最长前缀匹配统计各阶段 chunk 数"""
    stages = sorted(get_build_stages(), key=len, reverse=True)
    counts: dict[str, int] = {s: 0 for s in stages}
    unassigned = 0
    for info in page_info:
        src = metadata.get(info["chunk_id"], {}).get("source_file", "")
        matched = False
        for stage in stages:
            if _source_matches_stage(src, stage):
                counts[stage] += 1
                matched = True
                break
        if not matched:
            unassigned += 1
    result = {k: v for k, v in counts.items() if v > 0}
    if unassigned:
        result["_unassigned"] = unassigned
    return result


def _sync_build_meta_from_index(
    paths: dict[str, Path] | None = None,
    build_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """从 Faiss page_info 回填 total_chunks 与 stage_chunk_counts，避免阶段计数漂移"""
    paths = paths or _faiss_paths()
    meta = dict(build_meta if build_meta is not None else _load_build_meta(paths))
    if not paths["index"].exists():
        meta["total_chunks"] = 0
        meta["stage_chunk_counts"] = {}
        return meta
    persistence = _load_persistence_for_build(paths)
    if persistence is None:
        return meta
    page_info = persistence["page_info"]
    metadata = persistence["metadata"]
    meta["total_chunks"] = len(page_info)
    meta["stage_chunk_counts"] = _count_chunks_by_stage(page_info, metadata)
    return meta


def sync_build_meta(paths: dict[str, Path] | None = None) -> dict[str, Any]:
    """同步 build_meta.json 与当前索引（CLI 可调用）"""
    paths = paths or _faiss_paths()
    meta = _sync_build_meta_from_index(paths)
    _save_build_meta(meta, paths)
    return meta


def _load_build_meta(paths: dict[str, Path] | None = None) -> dict[str, Any]:
    """读取建库阶段进度"""
    paths = paths or _faiss_paths()
    if paths["build_meta"].exists():
        data = json.loads(paths["build_meta"].read_text(encoding="utf-8"))
        data.setdefault("completed_stages", [])
        data.setdefault("stage_chunk_counts", {})
        data.setdefault("total_chunks", 0)
        data.setdefault("build_time", "")
        return data
    return {
        "build_time": "",
        "completed_stages": [],
        "total_chunks": 0,
        "stage_chunk_counts": {},
    }


def _save_build_meta(meta: dict[str, Any], paths: dict[str, Path] | None = None) -> None:
    """保存建库阶段进度"""
    paths = paths or _faiss_paths()
    meta["build_time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    paths["build_meta"].write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def _source_matches_stage(source_file: str, stage_prefix: str) -> bool:
    """判断源文件是否属于某建库阶段"""
    rel = _normalize_rel_path(source_file)
    prefix = _normalize_rel_path(stage_prefix)
    if rel == prefix:
        return True
    return rel.startswith(prefix + "/")


def get_build_stages() -> list[str]:
    """从配置读取分阶段建库顺序"""
    cfg = get_rag_qa_config()
    stages = cfg.get("build_stages")
    if stages:
        return [_normalize_rel_path(str(s)) for s in stages]
    return [
        "美团/交易数据",
        "美团/商品数据",
        "美团/服务数据",
        "美团/流量数据",
    ]


def _scan_stage_files(stage_prefix: str) -> list[Path]:
    """扫描单阶段文件"""
    stage_prefix = _normalize_rel_path(stage_prefix)
    return [
        fp
        for fp in scan_files()
        if _source_matches_stage(_normalize_rel_path(fp), stage_prefix)
    ]


def _chunk_files(
    files: list[Path],
    store: dict[str, str] | None = None,
    file_filter: str | None = None,
) -> list[ChunkRecord]:
    """批量切片并注入门店元数据"""
    store = store or get_store_config()
    chunks: list[ChunkRecord] = []
    for fp in files:
        rel = _normalize_rel_path(fp)
        if file_filter and file_filter not in rel:
            continue
        try:
            file_chunks = chunk_file(fp)
            for c in file_chunks:
                inject_store_metadata(c, store)
            chunks.extend(file_chunks)
            logger.info("切片 %s -> %d chunks", rel, len(file_chunks))
        except Exception as exc:
            logger.error("文件切片失败 %s: %s", rel, exc)
    return chunks


def _collect_stage_chunks(stage_prefix: str) -> list[ChunkRecord]:
    """扫描并切片单阶段文件"""
    return _chunk_files(_scan_stage_files(stage_prefix))


def _chunk_record_from_metadata(meta: dict[str, Any]) -> ChunkRecord:
    """从 metadata 还原 ChunkRecord"""
    return ChunkRecord(
        chunk_id=meta["chunk_id"],
        source_file=meta["source_file"],
        file_type=meta["file_type"],
        row_number=meta.get("row_number"),
        heading_path=meta.get("heading_path"),
        data_category=meta.get("data_category", ""),
        date_range=meta.get("date_range", ""),
        text=meta["text"],
        file_mtime=meta["file_mtime"],
        data_domain=resolve_chunk_data_domain(meta),
        parent_chunk_id=meta.get("parent_chunk_id"),
        store_name=meta.get("store_name", ""),
        store_id=meta.get("store_id", ""),
        store_city=meta.get("store_city", ""),
        truncated=meta.get("truncated", False),
    )


def _load_persistence_for_build(paths: dict[str, Path] | None = None) -> dict[str, Any] | None:
    """加载 CPU 版索引供建库合并（不走 GPU 缓存）"""
    paths = paths or _faiss_paths()
    if not paths["index"].exists():
        return None
    data = _read_persistence_files(paths)
    data["paths"] = paths
    return data


def _embed_valid_chunks(valid_chunks: list[ChunkRecord], batch_size: int) -> np.ndarray:
    """批量 Embedding，返回 float32 向量矩阵"""
    if not valid_chunks:
        dim = int(get_rag_qa_config().get("embedding_dim", 1024))
        return np.zeros((0, dim), dtype=np.float32)
    texts = [c.text for c in valid_chunks]
    vectors_list: list[np.ndarray] = []
    total_batches = (len(texts) + batch_size - 1) // batch_size
    for i in range(0, len(texts), batch_size):
        batch_no = i // batch_size + 1
        batch_texts = texts[i : i + batch_size]
        logger.info("Embedding 进度: %d/%d", batch_no, total_batches)
        try:
            batch_vecs = generate_embeddings_batch(batch_texts, batch_size)
        except Exception as exc:
            logger.error("Embedding 批次失败，重试一次: %s", exc)
            batch_vecs = generate_embeddings_batch(batch_texts, batch_size)
        vectors_list.append(batch_vecs)
    return np.vstack(vectors_list).astype(np.float32)


def _chunks_in_page_order(
    page_info: list[dict[str, Any]],
    metadata: dict[str, dict[str, Any]],
) -> list[ChunkRecord]:
    """按 page_info / faiss_id 顺序还原 chunk 列表"""
    chunks: list[ChunkRecord] = []
    for info in page_info:
        meta = metadata.get(info["chunk_id"])
        if meta:
            chunks.append(_chunk_record_from_metadata(meta))
    return chunks


def _remove_stage_chunks(
    persistence: dict[str, Any],
    stage_prefix: str,
) -> tuple[list[ChunkRecord], np.ndarray]:
    """从已有索引中移除指定阶段 chunk，返回保留 chunk 与向量"""
    metadata = persistence["metadata"]
    page_info = persistence["page_info"]
    index = persistence["index"]
    kept_chunks: list[ChunkRecord] = []
    kept_vectors: list[np.ndarray] = []
    for info in page_info:
        cid = info["chunk_id"]
        meta = metadata[cid]
        if _source_matches_stage(meta["source_file"], stage_prefix):
            continue
        faiss_id = int(info["faiss_id"])
        vec = index.reconstruct(faiss_id)
        kept_chunks.append(_chunk_record_from_metadata(meta))
        kept_vectors.append(vec)
    if kept_vectors:
        return kept_chunks, np.vstack(kept_vectors).astype(np.float32)
    dim = int(get_rag_qa_config().get("embedding_dim", 1024))
    return kept_chunks, np.zeros((0, dim), dtype=np.float32)


def _persist_full_index(
    valid_chunks: list[ChunkRecord],
    vectors: np.ndarray,
    paths: dict[str, Path],
    lance_full_replace: bool = True,
) -> int:
    """全量写入 Faiss / BM25 / LanceDB / pkl"""
    metadata, page_info = _build_metadata_and_page_info(valid_chunks)
    bm25_data = build_bm25_index(valid_chunks)
    stores = build_stores_summary(valid_chunks)
    faiss_index = build_faiss_index(vectors)
    write_chunks_to_lancedb(valid_chunks, vectors, full_replace=lance_full_replace)
    save_persistence(faiss_index, metadata, page_info, bm25_data, stores, paths)
    return len(valid_chunks)


def _append_to_index(
    persistence: dict[str, Any],
    new_chunks: list[ChunkRecord],
    new_vectors: np.ndarray,
    paths: dict[str, Path],
) -> int:
    """将新阶段 chunk 追加到已有索引"""
    if new_vectors.shape[0] != len(new_chunks):
        raise ValueError("向量数与 chunk 数不一致")
    index = persistence["index"]
    metadata = dict(persistence["metadata"])
    page_info = list(persistence["page_info"])
    base_faiss_id = index.ntotal
    index.add(new_vectors.astype(np.float32))
    store = get_store_config()
    for i, c in enumerate(new_chunks):
        faiss_id = base_faiss_id + i
        metadata[c.chunk_id] = _chunk_to_metadata_dict(c, faiss_id, store)
        page_info.append(_chunk_to_page_info_entry(c, faiss_id, store))
    all_chunks = _chunks_in_page_order(page_info, metadata)
    bm25_data = build_bm25_index(all_chunks)
    stores = build_stores_summary(all_chunks)
    write_chunks_to_lancedb(new_chunks, new_vectors, full_replace=False)
    save_persistence(index, metadata, page_info, bm25_data, stores, paths)
    return len(all_chunks)


def _mark_stage_completed(
    stage_prefix: str,
    chunk_count: int,
    paths: dict[str, Path],
) -> None:
    """更新阶段完成状态"""
    stage_prefix = _normalize_rel_path(stage_prefix)
    build_meta = _load_build_meta(paths)
    completed = list(build_meta.get("completed_stages", []))
    if stage_prefix not in completed:
        completed.append(stage_prefix)
    build_meta["completed_stages"] = completed
    build_meta = _sync_build_meta_from_index(paths, build_meta)
    _save_build_meta(build_meta, paths)


def build_index_stage(
    stage_prefix: str,
    stage_no: int = 1,
    total_stages: int = 1,
    force: bool = False,
    skip_if_done: bool = True,
) -> bool:
    """单阶段建库；返回是否实际执行"""
    _setup_logging()
    stage_prefix = _normalize_rel_path(stage_prefix)
    paths = _faiss_paths()
    build_meta = _load_build_meta(paths)

    if skip_if_done and not force and stage_prefix in build_meta.get("completed_stages", []):
        msg = f"[阶段 {stage_no}/{total_stages}] {stage_prefix} - 跳过（已完成）"
        logger.info(msg)
        print(msg)
        return False

    t0 = time.time()
    batch_size = _get_build_batch_size()

    if force:
        completed = [s for s in build_meta.get("completed_stages", []) if s != stage_prefix]
        build_meta["completed_stages"] = completed
        counts = dict(build_meta.get("stage_chunk_counts", {}))
        counts.pop(stage_prefix, None)
        build_meta["stage_chunk_counts"] = counts
        _save_build_meta(build_meta, paths)

    chunks = _collect_stage_chunks(stage_prefix)
    if not chunks:
        msg = f"[阶段 {stage_no}/{total_stages}] {stage_prefix} - 无 chunk，跳过"
        logger.warning(msg)
        print(msg)
        return False

    valid_chunks = [c for c in chunks if c.text.strip()]
    valid_chunks = _dedupe_chunks_by_id(valid_chunks)
    chunk_registry = load_chunk_registry()
    valid_chunks, noadd_skipped = filter_chunks_noadd(valid_chunks, chunk_registry)
    if noadd_skipped:
        logger.info("[阶段 %d/%d] %s - NoAdd 跳过 %d 条", stage_no, total_stages, stage_prefix, noadd_skipped)
        print(f"[阶段 {stage_no}/{total_stages}] {stage_prefix} - NoAdd 跳过 {noadd_skipped} 条")

    if not valid_chunks:
        msg = (
            f"[阶段 {stage_no}/{total_stages}] {stage_prefix} - "
            f"无需 Embedding（全部 NoAdd 或空），跳过 {noadd_skipped} 条"
        )
        logger.info(msg)
        print(msg)
        _mark_stage_completed(stage_prefix, 0, paths)
        return True

    total_batches = (len(valid_chunks) + batch_size - 1) // batch_size if valid_chunks else 0
    logger.info(
        "[阶段 %d/%d] %s - 开始 Embedding: chunk %d, 批次 %d, batch_size %d",
        stage_no,
        total_stages,
        stage_prefix,
        len(valid_chunks),
        total_batches,
        batch_size,
    )
    print(
        f"[阶段 {stage_no}/{total_stages}] {stage_prefix} - "
        f"开始 Embedding: chunk {len(valid_chunks)}, 批次 {total_batches}"
    )

    vectors = _embed_valid_chunks(valid_chunks, batch_size)
    logger.info("[阶段 %d/%d] %s - Embedding 完成，写入索引 ...", stage_no, total_stages, stage_prefix)

    existing = _load_persistence_for_build(paths)
    if force and existing is not None:
        kept_chunks, kept_vectors = _remove_stage_chunks(existing, stage_prefix)
        all_chunks = kept_chunks + valid_chunks
        if kept_vectors.shape[0] and vectors.shape[0]:
            all_vectors = np.vstack([kept_vectors, vectors])
        elif vectors.shape[0]:
            all_vectors = vectors
        else:
            all_vectors = kept_vectors
        total_chunks = _persist_full_index(all_chunks, all_vectors, paths, lance_full_replace=True)
    elif existing is not None and not force:
        total_chunks = _append_to_index(existing, valid_chunks, vectors, paths)
    else:
        total_chunks = _persist_full_index(valid_chunks, vectors, paths, lance_full_replace=True)

    register_chunks_after_persist(valid_chunks, chunk_registry)
    save_chunk_registry(chunk_registry)

    _mark_stage_completed(stage_prefix, len(valid_chunks), paths)

    elapsed = time.time() - t0
    index_size = _index_size_mb(paths)
    msg = (
        f"[阶段 {stage_no}/{total_stages}] {stage_prefix} - 建库完成: "
        f"本阶段 chunk {len(valid_chunks)}, NoAdd跳过 {noadd_skipped}, 累计 {total_chunks}, "
        f"耗时 {elapsed:.1f}s, index.faiss {index_size:.1f} MB"
    )
    logger.info(msg)
    print(msg)
    return True


def delete_index_stage(stage_prefix: str) -> int:
    """从索引中删除指定阶段 chunk，不重新 Embedding 保留阶段；返回删除条数"""
    _setup_logging()
    stage_prefix = _normalize_rel_path(stage_prefix)
    paths = _faiss_paths()

    existing = _load_persistence_for_build(paths)
    if existing is None:
        removed = 0
    else:
        metadata = existing["metadata"]
        removed = sum(
            1
            for m in metadata.values()
            if _source_matches_stage(m.get("source_file", ""), stage_prefix)
        )
        if removed > 0:
            kept_chunks, kept_vectors = _remove_stage_chunks(existing, stage_prefix)
            _persist_full_index(kept_chunks, kept_vectors, paths, lance_full_replace=True)
            logger.info("已删除阶段 %s 的 %d 条 chunk", stage_prefix, removed)
        else:
            logger.info("阶段 %s 无 chunk 可删", stage_prefix)

    build_meta = _load_build_meta(paths)
    completed = [s for s in build_meta.get("completed_stages", []) if s != stage_prefix]
    build_meta["completed_stages"] = completed
    build_meta = _sync_build_meta_from_index(paths, build_meta)
    _save_build_meta(build_meta, paths)

    msg = f"已清理阶段 {stage_prefix}：删除 {removed} 条 chunk，剩余 {build_meta['total_chunks']} 条"
    print(msg)
    return removed


def build_index_stages(
    stages: list[str] | None = None,
    force_stage: bool = False,
) -> None:
    """按顺序执行多阶段建库，自动跳过已完成阶段"""
    _setup_logging()
    stage_list = [_normalize_rel_path(s) for s in (stages or get_build_stages())]
    total = len(stage_list)
    force = force_stage and len(stage_list) == 1
    for i, stage in enumerate(stage_list, 1):
        build_index_stage(
            stage,
            stage_no=i,
            total_stages=total,
            force=force,
            skip_if_done=not force,
        )


def build_index(
    full: bool = True,
    incremental: bool = False,
    file_filter: str | None = None,
) -> None:
    """建库入口；file_filter 非空时仅处理路径含该子串的文件"""
    _setup_logging()
    t0 = time.time()
    batch_size = _get_build_batch_size()
    cfg = get_rag_qa_config()
    file_filter = file_filter or cfg.get("build_file_filter") or None

    if incremental and not full:
        logger.info("增量建库模式")
        chunks = _collect_all_chunks(incremental=True)
    else:
        mode = f"全量建库模式 (filter={file_filter})" if file_filter else "全量建库模式"
        logger.info(mode)
        chunks = _chunk_files(scan_files(), file_filter=file_filter)

    if not chunks:
        logger.warning("未生成任何 chunk，建库终止")
        return

    valid_chunks = [c for c in chunks if c.text.strip()]
    valid_chunks = _dedupe_chunks_by_id(valid_chunks)
    chunk_registry = load_chunk_registry()
    valid_chunks, noadd_skipped = filter_chunks_noadd(valid_chunks, chunk_registry)
    if noadd_skipped:
        logger.info("NoAdd 跳过 %d 条 chunk", noadd_skipped)

    if not valid_chunks:
        logger.warning("全部 chunk 已被 NoAdd 跳过，建库终止")
        print(f"建库终止: 全部 {noadd_skipped} 条 chunk 已被 NoAdd 跳过")
        return

    total_batches = (len(valid_chunks) + batch_size - 1) // batch_size if valid_chunks else 0
    logger.info("开始 Embedding: chunk %d, 批次 %d, batch_size %d", len(valid_chunks), total_batches, batch_size)

    vectors = _embed_valid_chunks(valid_chunks, batch_size)

    logger.info("Embedding 完成，构建 BM25 / Faiss / LanceDB ...")

    paths = _faiss_paths()
    _persist_full_index(valid_chunks, vectors, paths, lance_full_replace=True)
    register_chunks_after_persist(valid_chunks, chunk_registry)
    save_chunk_registry(chunk_registry)

    elapsed = time.time() - t0
    index_size = _index_size_mb(paths)
    source_files = len({c.source_file for c in valid_chunks})
    logger.info(
        "建库完成: 源文件 %d, chunk %d, 耗时 %.1fs, index.faiss %.1f MB",
        source_files,
        len(valid_chunks),
        elapsed,
        index_size,
    )
    print(
        f"建库完成: 源文件 {source_files}, chunk {len(valid_chunks)}, "
        f"耗时 {elapsed:.1f}s, index.faiss {index_size:.1f} MB"
    )


def _chunk_loc_label(meta: dict[str, Any]) -> str:
    """从 metadata 提取行号或标题路径"""
    row_number = meta.get("row_number")
    if row_number is not None and row_number != -1:
        return f"行号: {row_number}"
    heading = meta.get("heading_path")
    if heading:
        return str(heading)
    return ""


def _preview_slice_text(text: str, max_chars: int = 72) -> str:
    """表格单元格用：压缩空白并截断切片正文"""
    compact = re.sub(r"\s+", " ", str(text or "").strip())
    if len(compact) <= max_chars:
        return compact
    return compact[: max_chars - 3] + "..."


def _format_vector_recall_table(
    query: str,
    vec_results: list[tuple[str, float]],
    metadata: dict[str, dict[str, Any]],
) -> str:
    """生成向量召回表格文本（query + 切片 + 相似度）"""
    lines: list[str] = [
        "【向量库召回】",
        f"Query: {query}",
        f"召回条数: {len(vec_results)} | similarity=向量内积（等价余弦）",
    ]
    headers = ["#", "相似度", "来源文件", "位置", "日期范围", "知识切片预览"]
    rows: list[list[str]] = []
    for i, (cid, score) in enumerate(vec_results, 1):
        meta = metadata.get(cid, {})
        source = str(meta.get("source_file", "") or "-")
        # 来源过长时保留末尾文件名，便于控制台对齐
        if len(source) > 48:
            source = "..." + source[-45:]
        rows.append(
            [
                str(i),
                f"{float(score):.4f}",
                source,
                _chunk_loc_label(meta) or "-",
                str(meta.get("date_range", "") or "-"),
                _preview_slice_text(str(meta.get("text", "") or "")),
            ]
        )

    if not rows:
        lines.append("(无召回切片)")
        return "\n".join(lines)

    widths = [len(h) for h in headers]
    for row in rows:
        for j, cell in enumerate(row):
            # 按显示宽度粗估：中文按 2 列宽，避免表格错位严重
            display_w = sum(2 if ord(ch) > 127 else 1 for ch in cell)
            widths[j] = max(widths[j], display_w)

    def _pad(cell: str, width: int) -> str:
        display_w = sum(2 if ord(ch) > 127 else 1 for ch in cell)
        return cell + (" " * max(0, width - display_w))

    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    header_line = "| " + " | ".join(_pad(h, widths[i]) for i, h in enumerate(headers)) + " |"
    lines.append(sep)
    lines.append(header_line)
    lines.append(sep)
    for row in rows:
        lines.append(
            "| " + " | ".join(_pad(cell, widths[i]) for i, cell in enumerate(row)) + " |"
        )
    lines.append(sep)
    return "\n".join(lines)


def _log_vector_recall_slices(
    query: str,
    vec_results: list[tuple[str, float]],
    metadata: dict[str, dict[str, Any]],
) -> None:
    """向量库召回后，以表格形式打印 query、切片与相似度"""
    table = _format_vector_recall_table(query, vec_results, metadata)
    logger.info("\n%s", table)
    print(table, flush=True)


def _retrieval_result_from_meta(
    meta: dict[str, Any],
    *,
    chunk_id: str,
    score: float = 0.0,
    vector_score: float = 0.0,
    bm25_score: float = 0.0,
    hybrid_score: float = 0.0,
    is_parent_context: bool = False,
) -> RetrievalResult:
    """由 metadata 构造 RetrievalResult"""
    return RetrievalResult(
        score=score,
        vector_score=vector_score,
        bm25_score=bm25_score,
        hybrid_score=hybrid_score,
        is_parent_context=is_parent_context,
        text=meta["text"],
        source_file=meta["source_file"],
        row_number=meta.get("row_number"),
        heading_path=meta.get("heading_path"),
        parent_chunk_id=meta.get("parent_chunk_id"),
        store_name=meta.get("store_name", ""),
        store_id=meta.get("store_id", ""),
        store_city=meta.get("store_city", ""),
        date_range=meta.get("date_range", ""),
        chunk_id=chunk_id,
    )


def search(
    question: str,
    top_k: int | None = None,
    retrieve_k: int | None = None,
    store_id: str | None = None,
    use_rerank: bool = True,
    use_bm25: bool = True,
    alpha: float | None = None,
    return_trace: bool = False,
    data_category: str | None = None,
    data_domain: str | None = None,
    time_start: str | None = None,
    time_end: str | None = None,
) -> list[RetrievalResult] | tuple[list[RetrievalResult], RetrievalTrace]:
    """混合检索 + Rerank + 父块召回入口（启用 Langfuse 时挂 rag_search 及阶段子 span）"""
    cfg = get_rag_qa_config()
    top_k = top_k or int(cfg.get("top_k", 5))
    retrieve_k = retrieve_k or int(cfg.get("retrieve_k", 20))
    alpha = alpha if alpha is not None else float(cfg.get("hybrid_alpha", 0.5))
    store_id = store_id or cfg.get("default_store_id")
    # 与 [agentic_search].rerank_threshold 对齐：低于门槛的切片不入证据（宁缺毋滥，不凑满 top_k）
    score_threshold = float(cfg.get("score_threshold", 0.35))
    parent_enabled = _parse_bool(cfg.get("parent_recall_enabled", True))
    category = str(data_category or "").strip() or None
    domain = str(data_domain or "").strip() or None
    t_start = str(time_start or "").strip() or None
    t_end = str(time_end or "").strip() or None
    hard_time = _parse_bool(cfg.get("time_hard_filter_with_category", True))
    # 分类或领域命中后，时间走硬子集检索
    scope_for_time = bool(category or domain)
    apply_time = bool(scope_for_time and (t_start or t_end) and hard_time)
    # 分类+时间子集为空时，默认不回退仅类别（避免错月顶替）
    time_fallback_relax = _parse_bool(cfg.get("time_fallback_relax_category", False))
    if scope_for_time and (t_start or t_end):
        lambda_time = float(cfg.get("time_overlap_lambda_with_category", 0.45))
    else:
        lambda_time = float(cfg.get("time_overlap_lambda_default", 0.0))

    span_input = {
        "question": question,
        "top_k": top_k,
        "retrieve_k": retrieve_k,
        "store_id": store_id or "",
        "use_bm25": use_bm25,
        "use_rerank": use_rerank,
        "alpha": alpha,
        "data_category": category or "",
        "data_domain": domain or "",
        "time_start": t_start or "",
        "time_end": t_end or "",
        "time_lambda": lambda_time,
        "subset_search": apply_time,
    }

    with _langfuse_span("rag_search", input_data=span_input):
        step_ms: dict[str, float] = {}

        with _measure_step(step_ms, "load_index"):
            persistence = load_persistence()
        metadata = persistence["metadata"]

        with _measure_step(step_ms, "embedding"):
            query_vec = generate_embedding(question)
        logger.info("Query Embedding 完成, 耗时 %.1fms", step_ms["embedding"])

        allowed_ids: list[str] | None = None
        if apply_time:
            # 先 category∩domain∩time 收窄宇宙，再在子集内向量/BM25 排序
            allowed_ids = build_allowed_chunk_ids(
                metadata,
                store_id=store_id,
                data_category=category,
                data_domain=domain,
                time_start=t_start,
                time_end=t_end,
            )
            logger.info(
                "分类∩领域∩时间子集: %d 条 (data_category=%s, data_domain=%s, time=%s~%s)",
                len(allowed_ids),
                category or "全部",
                domain or "全部",
                t_start or "-",
                t_end or "-",
            )
            if not allowed_ids and time_fallback_relax:
                # 显式开启时才回退仅类别/领域（默认关闭，禁止错月顶替）
                logger.info(
                    "分类∩领域∩时间子集为空，time_fallback_relax_category=true，回退类别/领域内召回"
                )
                apply_time = False
                allowed_ids = None
            elif not allowed_ids:
                logger.info(
                    "分类∩领域∩时间子集为空 (time=%s~%s)，如实空召回（不回退仅类别）",
                    t_start,
                    t_end,
                )

        has_scope = bool(category or domain)
        with _measure_step(step_ms, "faiss"):
            if apply_time and allowed_ids is not None:
                vec_results = search_faiss_in_allowed(
                    query_vec, allowed_ids, retrieve_k, persistence
                )
            else:
                # 有类别/领域过滤时多取候选，再截断
                faiss_k = retrieve_k * 3 if has_scope else retrieve_k
                vec_results = _filter_search_results(
                    search_faiss(query_vec, faiss_k, persistence),
                    metadata,
                    store_id,
                    data_category=category,
                    data_domain=domain,
                    apply_time_filter=False,
                )[:retrieve_k]
                if category and not domain and not vec_results:
                    # 仅类别子集过稀时回退全库；有领域时不回退，避免跨领域串扰
                    logger.info(
                        "Faiss 类别过滤无结果 (data_category=%s)，回退全库召回",
                        category,
                    )
                    vec_results = _filter_search_results(
                        search_faiss(query_vec, retrieve_k, persistence),
                        metadata,
                        store_id,
                        data_category=None,
                        data_domain=None,
                    )
                    category = None
                    lambda_time = float(cfg.get("time_overlap_lambda_default", 0.0))
        logger.info(
            "Faiss 向量检索: 候选 %d 条 (store_id=%s, data_category=%s, data_domain=%s, time=%s~%s), 耗时 %.1fms",
            len(vec_results),
            store_id or "全部",
            category or "全部",
            domain or "全部",
            t_start or "-",
            t_end or "-",
            step_ms["faiss"],
        )
        # 向量召回阶段：表格打印 query、切片预览与相似度
        _log_vector_recall_slices(question, vec_results, metadata)

        with _measure_step(step_ms, "bm25"):
            if use_bm25:
                if apply_time and allowed_ids is not None:
                    bm25_results = search_bm25_in_allowed(
                        question, allowed_ids, retrieve_k, persistence
                    )
                else:
                    faiss_k = retrieve_k * 3 if has_scope else retrieve_k
                    bm25_results = _filter_search_results(
                        search_bm25(question, faiss_k, persistence),
                        metadata,
                        store_id,
                        data_category=category,
                        data_domain=domain,
                        apply_time_filter=False,
                    )[:retrieve_k]
            else:
                bm25_results = []
        if use_bm25:
            logger.info(
                "BM25 关键词检索: 候选 %d 条, 耗时 %.1fms",
                len(bm25_results),
                step_ms["bm25"],
            )
        else:
            logger.info("BM25 检索已跳过 (--no-bm25)")

        with _measure_step(step_ms, "hybrid_merge"):
            merged = hybrid_merge(vec_results, bm25_results, alpha)
            if lambda_time > 0 and (t_start or t_end):
                merged = apply_time_overlap_boost(
                    merged,
                    metadata,
                    t_start,
                    t_end,
                    lambda_time=lambda_time,
                )
            merged = merged[:retrieve_k]
        logger.info(
            "混合融合 (alpha=%.2f, time_lambda=%.2f): 去重后 %d 条, 耗时 %.1fms",
            alpha,
            lambda_time,
            len(merged),
            step_ms["hybrid_merge"],
        )

        candidates: list[tuple[str, dict[str, Any]]] = []
        score_lookup: dict[str, tuple[float, float, float]] = {}
        for cid, hybrid, v, b in merged:
            meta = metadata.get(cid)
            if not meta:
                continue
            candidates.append((cid, meta))
            score_lookup[cid] = (hybrid, v, b)

        with _measure_step(step_ms, "rerank"):
            if use_rerank and candidates:
                reranked = rerank(question, candidates, top_k)
            else:
                reranked = [
                    (cid, hybrid, metadata[cid])
                    for cid, hybrid, _, _ in merged[:top_k]
                    if cid in metadata
                ]
        rerank_pairs = [(cid, score) for cid, score, _ in reranked]
        if use_rerank and candidates:
            logger.info(
                "Rerank 重排: 输入 %d 条 -> top_k %d 条, 耗时 %.1fms",
                len(candidates),
                len(rerank_pairs),
                step_ms["rerank"],
            )
        else:
            logger.info(
                "Rerank 已跳过 (--no-rerank), 取 hybrid top %d, 耗时 %.1fms",
                len(rerank_pairs),
                step_ms["rerank"],
            )

        results: list[RetrievalResult] = []
        hit_ids: list[str] = []
        dropped_by_threshold = 0
        for cid, rscore, meta in reranked:
            # Rerank 绝对门槛：分数不足则丢弃，不为凑满 top_k 保留低相关切片
            if score_threshold > 0 and rscore < score_threshold:
                dropped_by_threshold += 1
                continue
            hybrid, v, b = score_lookup.get(cid, (0.0, 0.0, 0.0))
            hit_ids.append(cid)
            results.append(
                _retrieval_result_from_meta(
                    meta,
                    chunk_id=cid,
                    score=rscore,
                    vector_score=v,
                    bm25_score=b,
                    hybrid_score=hybrid,
                )
            )
        if dropped_by_threshold:
            logger.info(
                "Rerank 绝对门槛过滤: threshold=%.3f, 丢弃 %d 条, 保留 %d 条（top_k 上限=%d）",
                score_threshold,
                dropped_by_threshold,
                len(hit_ids),
                top_k,
            )

        parent_ids: list[str] = []
        with _measure_step(step_ms, "parent_recall"):
            # 父块仅基于门槛过滤后的 hit_ids，避免低分噪声拖入错误父块
            if parent_enabled:
                parent_ids = resolve_parent_chunks(hit_ids, metadata)
                for pid in parent_ids:
                    pmeta = metadata.get(pid)
                    if not pmeta:
                        continue
                    results.insert(
                        0,
                        _retrieval_result_from_meta(
                            pmeta,
                            chunk_id=pid,
                            is_parent_context=True,
                        ),
                    )
        if parent_enabled:
            logger.info(
                "MD 父块召回: 追加 %d 个父块, 耗时 %.1fms",
                len(parent_ids),
                step_ms["parent_recall"],
            )

        total_ms = sum(step_ms.values())
        logger.info(
            "检索完成: 直接命中 %d 条, 父块 %d 条, 总耗时 %.1fms",
            len(hit_ids),
            len(parent_ids),
            total_ms,
        )

        trace = RetrievalTrace(
            query=question,
            store_id=store_id,
            retrieve_k=retrieve_k,
            top_k=top_k,
            use_bm25=use_bm25,
            use_rerank=use_rerank,
            alpha=alpha,
            vec_results=vec_results,
            bm25_results=bm25_results,
            merged=merged,
            reranked=rerank_pairs,
            parent_ids=parent_ids,
            step_ms=step_ms,
            metadata=metadata,
        )
        _update_rag_search_span_output(
            step_ms=step_ms,
            hit_ids=hit_ids,
            parent_ids=parent_ids,
            results=results,
            data_category=category,
            data_domain=domain,
        )

        if return_trace:
            return results, trace
        return results


def build_context(retrieval_results: list[RetrievalResult]) -> str:
    """组装 LLM 上下文"""
    cfg = get_rag_qa_config()
    max_tokens = int(cfg.get("max_context_tokens", 6000))
    max_chars = max_tokens * 2

    direct = [r for r in retrieval_results if not r.is_parent_context]
    parents = [r for r in retrieval_results if r.is_parent_context]
    direct.sort(key=lambda x: x.score, reverse=True)

    parts: list[str] = []
    used_parent_paths: set[str] = set()

    for r in parents:
        if r.heading_path in used_parent_paths:
            continue
        if _scan_chunk_injection_risk(r.text) == "high":
            continue
        used_parent_paths.add(r.heading_path or r.chunk_id)
        loc = r.heading_path or ""
        parts.append(
            f"===父块上下文（来源: {r.source_file}, 标题: {loc}）===\n{r.text}\n"
        )

    direct_parts: list[str] = []
    for idx, r in enumerate(direct, 1):
        if _scan_chunk_injection_risk(r.text) == "high":
            continue
        loc = (
            f"行号: {r.row_number}"
            if r.row_number is not None
            else (r.heading_path or "")
        )
        direct_parts.append(
            f"===参考片段 {idx}（门店: {r.store_name}, 来源: {r.source_file}, "
            f"行号/标题: {loc}, Rerank: {r.score:.3f}）===\n{r.text}\n"
        )

    while direct_parts and len("\n".join(parts + direct_parts)) > max_chars:
        direct_parts.pop()

    parts.extend(direct_parts)
    return "\n".join(parts)


def ask_llm(question: str, context: str) -> str:
    """调用 AGICTO LLM（经 prompt_runtime 压缩网关）"""
    import sys

    sys.path.insert(0, str(PROJECT_ROOT / "agent"))
    from nanobot_config import build_traced_openai_client
    from prompt_runtime import PROFILE_RAG, compress_messages

    api_key, base_url = get_agicto_credentials()
    if not api_key or not base_url:
        raise ValueError("缺少 DEV_AGI_API_KEY 或 DEV_AGI_URL 环境变量（参考 at/DEV_AGI进行LLM请求.py）")

    cfg = get_rag_qa_config()
    model = cfg.get("llm_model", "qwen3.7-plus")
    prompts = load_prompts().get("rag_qa", {})
    import sys

    agent_dir = PROJECT_ROOT / "agent"
    if str(agent_dir) not in sys.path:
        sys.path.insert(0, str(agent_dir))
    from trust_boundary import wrap_sub_llm_user_content

    user_content = wrap_sub_llm_user_content(context, question)

    client = build_traced_openai_client(api_key=api_key, base_url=base_url)
    messages = compress_messages(
        [
            {"role": "system", "content": build_rag_system_prompt(compact=True)},
            {"role": "user", "content": user_content},
        ],
        PROFILE_RAG,
    )
    response = client.chat.completions.create(
        model=model,
        messages=messages,
        name="rag_answer",
    )
    return response.choices[0].message.content or ""


def format_citations(results: list[RetrievalResult]) -> str:
    """格式化引用来源"""
    lines: list[str] = []
    n = 1
    for r in results:
        if r.is_parent_context:
            loc = r.heading_path or ""
            lines.append(
                f"{n}. [父块][{r.store_name}] {r.source_file} | {loc}"
            )
        else:
            loc = (
                f"行号: {r.row_number}"
                if r.row_number is not None
                else (r.heading_path or "")
            )
            lines.append(
                f"{n}. [{r.store_name}] {r.source_file} | {loc} (Rerank: {r.score:.3f})"
            )
        n += 1
    return "\n".join(lines)


def _format_trace_candidate(
    rank: int,
    cid: str,
    score: float,
    metadata: dict[str, dict[str, Any]],
    score_label: str = "score",
) -> str:
    """格式化单条候选摘要行"""
    meta = metadata.get(cid, {})
    loc = _chunk_loc_label(meta)
    source = meta.get("source_file", "")
    return f"  {rank}. {score_label}={score:.4f} | {source} | {loc} | id={cid[:8]}"


def print_retrieval_trace(trace: RetrievalTrace) -> None:
    """控制台打印检索过程日志"""
    total_ms = sum(trace.step_ms.values())
    print("\n【检索过程】")
    print(f"Query: {trace.query}")
    print(
        f"参数: retrieve_k={trace.retrieve_k}, top_k={trace.top_k}, "
        f"alpha={trace.alpha:.2f}, store_id={trace.store_id or '全部'}, "
        f"bm25={'开' if trace.use_bm25 else '关'}, rerank={'开' if trace.use_rerank else '关'}"
    )
    print(f"  1. 加载索引        {trace.step_ms.get('load_index', 0):.1f} ms")
    print(f"  2. Query Embedding {trace.step_ms.get('embedding', 0):.1f} ms")
    print(
        f"  3. Faiss 向量检索  {trace.step_ms.get('faiss', 0):.1f} ms "
        f"-> {len(trace.vec_results)} 条候选"
    )
    if trace.vec_results:
        for i, (cid, score) in enumerate(trace.vec_results[:5], 1):
            print(_format_trace_candidate(i, cid, score, trace.metadata, "vec"))
        if len(trace.vec_results) > 5:
            print(f"  ... 另有 {len(trace.vec_results) - 5} 条未展示")

    if trace.use_bm25:
        print(
            f"  4. BM25 关键词检索 {trace.step_ms.get('bm25', 0):.1f} ms "
            f"-> {len(trace.bm25_results)} 条候选"
        )
        if trace.bm25_results:
            for i, (cid, score) in enumerate(trace.bm25_results[:5], 1):
                print(_format_trace_candidate(i, cid, score, trace.metadata, "bm25"))
            if len(trace.bm25_results) > 5:
                print(f"  ... 另有 {len(trace.bm25_results) - 5} 条未展示")
    else:
        print("  4. BM25 关键词检索 已跳过")

    print(
        f"  5. 混合融合        {trace.step_ms.get('hybrid_merge', 0):.1f} ms "
        f"-> {len(trace.merged)} 条去重候选"
    )
    if trace.merged:
        for i, (cid, hybrid, v, b) in enumerate(trace.merged[:5], 1):
            meta = trace.metadata.get(cid, {})
            loc = _chunk_loc_label(meta)
            source = meta.get("source_file", "")
            print(
                f"  {i}. hybrid={hybrid:.4f} (vec={v:.4f}, bm25={b:.4f}) | "
                f"{source} | {loc}"
            )
        if len(trace.merged) > 5:
            print(f"  ... 另有 {len(trace.merged) - 5} 条未展示")

    if trace.use_rerank:
        print(
            f"  6. Rerank 重排     {trace.step_ms.get('rerank', 0):.1f} ms "
            f"-> {len(trace.reranked)} 条"
        )
        if trace.reranked:
            for i, (cid, score) in enumerate(trace.reranked, 1):
                print(_format_trace_candidate(i, cid, score, trace.metadata, "rerank"))
    else:
        print(
            f"  6. Rerank 重排     已跳过, hybrid top {len(trace.reranked)} 条"
        )

    print(
        f"  7. MD 父块召回     {trace.step_ms.get('parent_recall', 0):.1f} ms "
        f"-> 追加 {len(trace.parent_ids)} 个父块"
    )
    if trace.parent_ids:
        for i, pid in enumerate(trace.parent_ids, 1):
            meta = trace.metadata.get(pid, {})
            loc = _chunk_loc_label(meta)
            print(f"  {i}. [父块] {meta.get('source_file', '')} | {loc} | id={pid[:8]}")
    print(f"  总耗时: {total_ms:.1f} ms")


def print_retrieval_chunks(results: list[RetrievalResult]) -> None:
    """控制台打印检索到的切片全文"""
    print("\n【检索切片】")
    if not results:
        print("  (无命中切片)")
        return

    direct = [r for r in results if not r.is_parent_context]
    parents = [r for r in results if r.is_parent_context]
    print(f"共 {len(results)} 条 (直接命中 {len(direct)}, 父块上下文 {len(parents)})")

    idx = 1
    for r in results:
        tag = "[父块]" if r.is_parent_context else "[命中]"
        loc = (
            f"行号: {r.row_number}"
            if r.row_number is not None
            else (r.heading_path or "")
        )
        print(f"\n--- 切片 {idx} {tag} ---")
        print(f"来源:     {r.source_file}")
        print(f"定位:     {loc}")
        print(f"门店:     {r.store_name} ({r.store_id}, {r.store_city})")
        if r.date_range:
            print(f"日期区间: {r.date_range}")
        print(f"chunk_id: {r.chunk_id}")
        if not r.is_parent_context:
            print(
                f"分数:     Rerank={r.score:.4f}, hybrid={r.hybrid_score:.4f}, "
                f"vec={r.vector_score:.4f}, bm25={r.bm25_score:.4f}"
            )
        print("内容:")
        print(r.text)
        idx += 1


def print_retrieval_output(
    query: str,
    results: list[RetrievalResult],
    trace: RetrievalTrace | None = None,
) -> None:
    """打印完整检索调试输出：过程日志 + 切片内容"""
    if trace is None:
        print(f"\n【检索 Query】\n{query}")
        print_retrieval_chunks(results)
        return
    print_retrieval_trace(trace)
    print_retrieval_chunks(results)


def ask(
    question: str,
    top_k: int | None = None,
    retrieve_k: int | None = None,
    store_id: str | None = None,
    use_rerank: bool = True,
    use_bm25: bool = True,
    print_retrieval: bool = False,
) -> tuple[str, list[RetrievalResult], RetrievalTrace | None]:
    """纯 RAG 链路：检索 + LLM 问答"""
    results, trace = search(
        question,
        top_k=top_k,
        retrieve_k=retrieve_k,
        store_id=store_id,
        use_rerank=use_rerank,
        use_bm25=use_bm25,
        return_trace=True,
    )
    if print_retrieval:
        print_retrieval_output(question, results, trace)
    if not results:
        return "现有资料中未找到相关信息。", [], trace
    context = build_context(results)
    answer = ask_llm(question, context)
    return answer, results, trace


def print_stats() -> None:
    """打印索引统计"""
    paths = _faiss_paths()
    if not paths["metadata"].exists():
        print("索引尚未构建，请先执行: python data/rag/rag_qa.py build")
        return

    with paths["metadata"].open("rb") as f:
        metadata = pickle.load(f)
    stores: list[dict[str, Any]] = []
    if paths["stores"].exists():
        with paths["stores"].open("rb") as f:
            stores = pickle.load(f)

    store = get_store_config()
    if stores:
        s = stores[0]
        store_line = f"{s['store_name']} (ID: {s['store_id']}, {s['store_city']})"
    else:
        store_line = f"{store['store_name']} (ID: {store['store_id']}, {store['store_city']})"

    type_counts = {"csv": 0, "md": 0, "xlsx": 0}
    source_files: set[str] = set()
    category_counts: dict[str, int] = {}
    domain_counts: dict[str, int] = {}
    for meta in metadata.values():
        ft = meta.get("file_type", "")
        if ft in type_counts:
            type_counts[ft] += 1
        source_files.add(meta.get("source_file", ""))
        cat = str(meta.get("data_category") or "未知").strip() or "未知"
        category_counts[cat] = category_counts.get(cat, 0) + 1
        dom = resolve_chunk_data_domain(meta)
        domain_counts[dom] = domain_counts.get(dom, 0) + 1

    index_mb = _index_size_mb(paths)
    build_time = _load_build_meta(paths).get("build_time", "")

    cfg = get_rag_qa_config()
    lance_path = _resolve_path(cfg.get("lancedb_path", "data/rag/lancedb_data"))
    rerank_model = cfg.get("rerank_model", "")

    print("=== RAG 索引统计 ===")
    print(f"门店:         {store_line}")
    print(f"源文件数:     {len(source_files)}")
    print(f"Chunk 总数:   {len(metadata):,}")
    print(f"  - csv:      {type_counts['csv']:,}")
    print(f"  - md:       {type_counts['md']:,}")
    print(f"  - xlsx:     {type_counts['xlsx']:,}")
    print("分类 data_category:")
    for cat, cnt in sorted(category_counts.items(), key=lambda x: (-x[1], x[0])):
        print(f"  - {cat}: {cnt:,}")
    print("领域 data_domain:")
    for dom, cnt in sorted(domain_counts.items(), key=lambda x: (-x[1], x[0])):
        print(f"  - {dom}: {cnt:,}")
    print(f"Faiss 索引:   {paths['index']} ({index_mb:.1f} MB, CPU)")
    print(f"BM25 索引:    {paths['bm25']}")
    print(f"Rerank 模型:  {rerank_model}")
    print(f"LanceDB:      {lance_path / 'knowledge.lance'}")
    if build_time:
        print(f"最后构建时间: {build_time}")


def backfill_data_domain(*, dry_run: bool = False) -> tuple[int, int]:
    """从 source_file 回填 metadata.data_domain（不重算向量）"""
    paths = _faiss_paths()
    if not paths["metadata"].exists():
        raise FileNotFoundError(f"索引不存在: {paths['metadata']}")
    with paths["metadata"].open("rb") as f:
        metadata: dict[str, dict[str, Any]] = pickle.load(f)
    updated = 0
    for meta in metadata.values():
        domain = infer_data_domain(str(meta.get("source_file") or ""))
        old = str(meta.get("data_domain") or "").strip()
        if old != domain:
            meta["data_domain"] = domain
            updated += 1
        elif not old:
            meta["data_domain"] = domain
            updated += 1
    if not dry_run and updated:
        with paths["metadata"].open("wb") as f:
            pickle.dump(metadata, f)
        global _persistence_cache
        _persistence_cache = None
    return len(metadata), updated


def run_cli(argv: list[str] | None = None) -> None:
    """argparse 入口"""
    _setup_logging()
    parser = argparse.ArgumentParser(description="美团运营知识库 RAG 问答")
    parser.add_argument("--config", default=str(CONFIG_TOML_PATH), help="配置文件路径")
    sub = parser.add_subparsers(dest="command")

    build_parser = sub.add_parser("build", help="扫描建库")
    build_parser.add_argument("--incremental", action="store_true", help="增量更新")
    build_parser.add_argument("--root", default=None)
    build_parser.add_argument("--exclude", action="append", default=None)
    build_parser.add_argument("--filter", default=None, help="仅处理路径包含该子串的文件，如 202604")
    build_parser.add_argument("--stages", action="store_true", help="分阶段建库，按 config build_stages 顺序执行")
    build_parser.add_argument("--stage", default=None, help="仅执行指定阶段路径前缀，如 美团/交易数据")
    build_parser.add_argument("--force-stage", action="store_true", help="强制重做 --stage 指定阶段")

    ask_parser = sub.add_parser("ask", help="单次问答")
    ask_parser.add_argument("question", type=str)
    ask_parser.add_argument("--top-k", type=int, default=None)
    ask_parser.add_argument("--retrieve-k", type=int, default=None)
    ask_parser.add_argument("--store-id", default=None)
    ask_parser.add_argument("--no-rerank", action="store_true")
    ask_parser.add_argument("--no-bm25", action="store_true")

    sub.add_parser("chat", help="交互式多轮")

    sub.add_parser("stats", help="索引统计")

    sub.add_parser("sync-meta", help="从当前索引同步 build_meta.json")

    backfill_parser = sub.add_parser("backfill-registry", help="从现有 metadata 回填 chunk_registry")
    backfill_parser.add_argument("--dry-run", action="store_true", help="仅统计，不写入")

    domain_parser = sub.add_parser("backfill-domain", help="从 source_file 回填 metadata.data_domain")
    domain_parser.add_argument("--dry-run", action="store_true", help="仅统计，不写入")

    search_parser = sub.add_parser("search", help="仅检索调试")
    search_parser.add_argument("question", type=str)
    search_parser.add_argument("--top-k", type=int, default=None)
    search_parser.add_argument("--retrieve-k", type=int, default=None)
    search_parser.add_argument("--store-id", default=None)
    search_parser.add_argument("--no-rerank", action="store_true")
    search_parser.add_argument("--no-bm25", action="store_true")

    delete_parser = sub.add_parser("delete-stage", help="删除指定阶段索引数据（不重建）")
    delete_parser.add_argument(
        "--stage",
        required=True,
        help="阶段路径前缀，如 美团/商品数据/商品分类销售",
    )

    eval_parser = sub.add_parser("eval", help="检索 Hit Rate / MRR 评测（§16.7）")
    eval_parser.add_argument(
        "--top-k",
        type=int,
        default=None,
        help="统一 top_k（默认按用例各自 top_k）",
    )
    eval_parser.add_argument("--store-id", default=None)
    eval_parser.add_argument("--no-rerank", action="store_true")
    eval_parser.add_argument("--no-bm25", action="store_true")
    eval_parser.add_argument("--verbose", "-v", action="store_true")
    eval_parser.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)

    if args.command is None:
        print("未指定子命令，进入交互问答（chat）。可用: build / ask / chat / stats / search / eval / delete-stage")
        args.command = "chat"

    if args.command == "build":
        if args.stages or args.stage:
            stages = [args.stage] if args.stage else None
            build_index_stages(stages=stages, force_stage=args.force_stage)
        else:
            build_index(
                full=not args.incremental,
                incremental=args.incremental,
                file_filter=args.filter,
            )
    elif args.command == "ask":
        warmup_models(include_rerank=not args.no_rerank)
        answer, results, trace = ask(
            args.question,
            top_k=args.top_k,
            retrieve_k=args.retrieve_k,
            store_id=args.store_id,
            use_rerank=not args.no_rerank,
            use_bm25=not args.no_bm25,
            print_retrieval=True,
        )
        print("\n【回答】")
        print(answer)
        if results:
            print("\n【引用来源】")
            print(format_citations(results))
    elif args.command == "chat":
        warmup_models(include_rerank=True)
        welcome = load_prompts().get("rag_qa", {}).get("chat_welcome", "输入 exit 退出")
        print(welcome.strip())
        while True:
            try:
                q = input("> ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n再见。")
                break
            if q.lower() in ("exit", "quit", "q"):
                print("再见。")
                break
            if not q:
                continue
            try:
                answer, results, _trace = ask(q, print_retrieval=True)
                print("\n【回答】")
                print(answer)
                if results:
                    print("\n【引用来源】")
                    print(format_citations(results))
                print()
            except Exception as exc:
                print(f"错误: {exc}")
    elif args.command == "stats":
        print_stats()
    elif args.command == "sync-meta":
        meta = sync_build_meta()
        print(
            f"build_meta 已同步: total_chunks={meta['total_chunks']}, "
            f"stages={len(meta.get('stage_chunk_counts', {}))}"
        )
    elif args.command == "backfill-registry":
        if args.dry_run:
            paths = _faiss_paths()
            with paths["metadata"].open("rb") as f:
                metadata = pickle.load(f)
            registry = load_chunk_registry()
            before = len(registry.entries)
            added = registry.backfill_from_metadata(metadata)
            print(f"dry-run: 现有 {before} 条, 将新增 {added} 条")
        else:
            before, added = backfill_chunk_registry_from_index()
            print(f"chunk_registry 回填完成: 原有 {before} 条, 新增 {added} 条")
    elif args.command == "backfill-domain":
        total, updated = backfill_data_domain(dry_run=args.dry_run)
        mode = "dry-run" if args.dry_run else "写入"
        print(f"data_domain 回填({mode}): 共 {total} 条, 更新 {updated} 条")
    elif args.command == "delete-stage":
        delete_index_stage(args.stage)
    elif args.command == "eval":
        eval_path = Path(__file__).resolve().parent / "rag_eval.py"
        spec = importlib.util.spec_from_file_location("rag_eval", eval_path)
        if spec is None or spec.loader is None:
            raise ImportError(f"无法加载评测模块: {eval_path}")
        rag_eval = importlib.util.module_from_spec(spec)
        sys.modules["rag_eval"] = rag_eval
        spec.loader.exec_module(rag_eval)
        raise SystemExit(rag_eval.run_from_args(args))
    elif args.command == "search":
        warmup_models(include_rerank=not args.no_rerank)
        results, trace = search(
            args.question,
            top_k=args.top_k,
            retrieve_k=args.retrieve_k,
            store_id=args.store_id,
            use_rerank=not args.no_rerank,
            use_bm25=not args.no_bm25,
            return_trace=True,
        )
        print_retrieval_output(args.question, results, trace)


if __name__ == "__main__":
    run_cli()
