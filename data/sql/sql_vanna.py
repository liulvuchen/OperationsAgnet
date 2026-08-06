# -*- coding: utf-8 -*-
"""使用 Vanna + LanceDB + AGICTO 对 operationsdb 进行自然语言 SQL 查询"""

import atexit
import hashlib
import importlib.util
import json
import os
import re
import sys
import time
import tomllib
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

import lancedb
import numpy as np
import pandas as pd
import pymysql
import yaml
from openai import OpenAI
from vanna.legacy.base import VannaBase
from vanna.legacy.exceptions import ValidationError
from vanna.legacy.flask import VannaFlaskApp
from vanna.legacy.flask.assets import css_content, html_content, js_content
from vanna.legacy.openai import OpenAI_Chat
from vanna.legacy.utils import deterministic_uuid

# Windows 控制台默认 GBK，避免打印中文或特殊字符时报错
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from harness.verify.sql_vanna import (  # noqa: E402
    assert_readonly_sql,
    assert_sql_columns,
    validate_sql_tables,
)
LANCEDB_PATH = Path(__file__).resolve().parent / "lancedb_data"
CONFIG_TOML_PATH = PROJECT_ROOT / "config" / "config.toml"
PROMPT_YAML_PATH = PROJECT_ROOT / "config" / "prompt.yaml"
LANGUAGE_YAML_PATH = PROJECT_ROOT / "language.yaml"
SQL_EXAMPLES_YAML_PATH = PROJECT_ROOT / "config" / "sql_examples.yaml"

# Vanna 召回参数默认值（可被 [vanna_sql] n_results_sql / max_sql_few_shot 覆盖）
N_RESULTS_DDL = 2
N_RESULTS_DOCUMENTATION = 5
N_RESULTS_SQL = 2
MAX_SQL_FEW_SHOT = 2
SCHEMA_PROMPT_TOP_COLUMNS = 10

# LLM 配置（AGICTO 接口；模型以 config.toml → rag_qa.sql_llm_model 为准）
LLM_MODEL = "qwen3.5-35b-a3b"
LLM_TEMPERATURE = 0.2
EMBEDDING_MODEL_DEFAULT = r"D:\dev\models\BAAI\bge-m3"
EMBEDDING_DIM = 1024

# MySQL 连接失败时的额外重连次数（首次失败后最多再连 2 次，共 3 次尝试）
MYSQL_RECONNECT_ATTEMPTS = 2


class DatabaseUnavailableError(Exception):
    """订单库不可达，需向用户返回固定提示"""

    def __init__(self, user_message: str) -> None:
        super().__init__(user_message)
        self.user_message = user_message

# LanceDB 记录 id 仅允许字母数字与连字符，避免 delete 过滤表达式注入
_SAFE_RECORD_ID = re.compile(r"^[a-zA-Z0-9\-]+$")

_config_cache: dict[str, Any] | None = None
_config_mtime: float = 0.0
_prompts_cache: dict[str, Any] | None = None
_prompts_mtime: float = 0.0
_language_cache: dict[str, Any] | None = None
_language_mtime: float = 0.0
_localized_js_cache: str | None = None
_localized_js_key: str | None = None
_localized_html_cache: str | None = None
_localized_html_key: str | None = None


def load_config() -> dict[str, Any]:
    """从 config.toml 加载项目配置，文件变更后自动刷新"""
    global _config_cache, _config_mtime
    mtime = CONFIG_TOML_PATH.stat().st_mtime
    if _config_cache is None or mtime != _config_mtime:
        with CONFIG_TOML_PATH.open("rb") as f:
            _config_cache = tomllib.load(f) or {}
        _config_mtime = mtime
    return _config_cache


def get_vanna_sql_config() -> dict[str, Any]:
    """vanna_sql 模块配置项，对应 config.toml 中 vanna_sql 节点"""
    return load_config().get("vanna_sql", {})


def _parse_bool(value: Any) -> bool:
    """将 config.toml 中的布尔或字符串值转为 bool"""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).lower() in ("1", "true", "yes")


def get_embedding_model() -> str:
    """Embedding 模型路径，读取 config.toml 中 vanna_sql.embedding_model"""
    return get_vanna_sql_config().get("embedding_model", EMBEDDING_MODEL_DEFAULT)


def get_web_debug() -> bool:
    """Web 调试模式，读取 config.toml 中 vanna_sql.vanna_debug"""
    return _parse_bool(get_vanna_sql_config().get("vanna_debug", False))


def get_allow_llm_to_see_data() -> bool:
    """是否允许 LLM 查看查询结果，读取 config.toml 中 vanna_sql.allow_llm_see_data"""
    return _parse_bool(get_vanna_sql_config().get("allow_llm_see_data", False))


def get_sql_llm_model() -> str:
    """Text-to-SQL 模型，读取 config.toml 中 rag_qa.sql_llm_model"""
    rag_cfg = load_config().get("rag_qa", {}) or {}
    model = str(rag_cfg.get("sql_llm_model", LLM_MODEL)).strip()
    return model or LLM_MODEL


def get_sql_max_tokens() -> int:
    """SQL 生成路径 max_tokens，读取 config.toml 中 vanna_sql.sql_max_tokens"""
    raw = get_vanna_sql_config().get("sql_max_tokens", 512)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 512
    return max(64, value)


def get_sql_enable_thinking() -> bool:
    """SQL 路径是否启用 Qwen 思考链，读取 config.toml 中 vanna_sql.sql_enable_thinking"""
    return _parse_bool(get_vanna_sql_config().get("sql_enable_thinking", False))


def get_sql_column_refine_attempts() -> int:
    """列名校验失败后的 SQL 纠错次数，读取 agentic_search.sql_column_refine_attempts"""
    raw = load_config().get("agentic_search", {}).get("sql_column_refine_attempts", 1)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 1
    return max(0, min(value, 3))


def get_n_results_sql() -> int:
    """LanceDB sql 表召回条数，读取 [vanna_sql].n_results_sql"""
    raw = get_vanna_sql_config().get("n_results_sql", N_RESULTS_SQL)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = N_RESULTS_SQL
    return max(1, value)


def get_max_sql_few_shot() -> int:
    """Prompt 中 few-shot 样例上限，读取 [vanna_sql].max_sql_few_shot"""
    raw = get_vanna_sql_config().get("max_sql_few_shot", MAX_SQL_FEW_SHOT)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = MAX_SQL_FEW_SHOT
    return max(1, value)


def get_schema_prompt_top_columns() -> int:
    """在线 Schema 详述列数上限，读取 [vanna_sql].schema_prompt_top_columns"""
    raw = get_vanna_sql_config().get(
        "schema_prompt_top_columns", SCHEMA_PROMPT_TOP_COLUMNS
    )
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = SCHEMA_PROMPT_TOP_COLUMNS
    return max(1, value)


def normalize_sql_question(question: str) -> str:
    """规范化自然语言 SQL 问句，用作向量嵌入文本"""
    text = str(question or "").strip()
    text = re.sub(r"\s+", " ", text)
    return text


def _normalize_sql_text(sql: str) -> str:
    """规范化 SQL 文本用于去重 hash"""
    text = str(sql or "").strip()
    text = re.sub(r"\s+", " ", text)
    return text.lower()


def compute_sample_sql_pairs_hash(records: list[dict[str, str]] | None = None) -> str:
    """样例库内容指纹，供 is_training_stale 检测"""
    rows = records if records is not None else get_sample_sql_pair_records()
    parts: list[str] = []
    for row in rows:
        q = normalize_sql_question(row.get("question", ""))
        s = _normalize_sql_text(row.get("sql", ""))
        intent = str(row.get("intent") or "").strip()
        parts.append(f"{intent}|{q}|{s}")
    payload = "\n".join(parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


_table_columns_cache: dict[str, set[str]] | None = None


def clear_business_table_columns_cache() -> None:
    """测试/重连时清空列目录缓存"""
    global _table_columns_cache
    _table_columns_cache = None


def fetch_business_table_columns(conn: Any) -> dict[str, set[str]]:
    """从 information_schema 读取业务表列目录 {表名小写: {列名小写}}"""
    tables = get_business_tables()
    if not tables:
        return {}
    database = get_mysql_connection_params()["database"]
    placeholders = ", ".join(["%s"] * len(tables))
    sql = (
        "SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.COLUMNS "
        f"WHERE TABLE_SCHEMA = %s AND TABLE_NAME IN ({placeholders})"
    )
    result: dict[str, set[str]] = {t.lower(): set() for t in tables}
    with conn.cursor() as cursor:
        cursor.execute(sql, [database, *tables])
        rows = cursor.fetchall()
    for row in rows:
        if isinstance(row, dict):
            table = str(row.get("TABLE_NAME") or row.get("table_name") or "").lower()
            column = str(row.get("COLUMN_NAME") or row.get("column_name") or "").lower()
        else:
            table = str(row[0]).lower()
            column = str(row[1]).lower()
        if table in result and column:
            result[table].add(column)
    return result


def get_business_table_columns(conn: Any | None = None) -> dict[str, set[str]]:
    """业务表列目录（进程内缓存）"""
    global _table_columns_cache
    if _table_columns_cache is not None:
        return _table_columns_cache
    if conn is None:
        raise ValueError("获取业务表列目录需要 MySQL 连接")
    _table_columns_cache = fetch_business_table_columns(conn)
    return _table_columns_cache


def format_column_catalog_hint(
    table_columns: dict[str, set[str]],
    *,
    tables: list[str] | None = None,
) -> str:
    """拼列目录摘要，供列名纠错 Prompt 使用"""
    names = tables or sorted(table_columns.keys())
    parts: list[str] = []
    for name in names:
        cols = sorted(table_columns.get(name.lower(), set()))
        if cols:
            parts.append(f"{name}({', '.join(cols)})")
    return "; ".join(parts)


def is_sql_column_error(message: str) -> bool:
    """是否列为白名单校验或 Unknown column 类错误"""
    text = str(message or "")
    return (
        "sql_vanna.C7" in text
        or "Unknown column" in text
        or "不在表" in text and "允许列" in text
    )


def build_sql_llm_create_kwargs(*, max_tokens: int | None = None) -> dict[str, Any]:
    """组装 SQL LLM 调用参数，保证 max_tokens 与 enable_thinking 写入请求体"""
    tokens = get_sql_max_tokens() if max_tokens is None else int(max_tokens)
    tokens = max(64, tokens)
    return {
        "max_tokens": tokens,
        # AGICTO/Qwen：非标准字段经 extra_body 传递
        "extra_body": {"enable_thinking": get_sql_enable_thinking()},
    }


def _format_sql_llm_usage(usage: Any) -> str:
    """格式化 LLM usage，便于核对 max_tokens 是否真正约束输出"""
    if usage is None:
        return "usage=无"
    prompt = getattr(usage, "prompt_tokens", None)
    completion = getattr(usage, "completion_tokens", None)
    total = getattr(usage, "total_tokens", None)
    parts = [f"prompt={prompt}", f"completion={completion}", f"total={total}"]
    details = getattr(usage, "completion_tokens_details", None)
    reasoning = getattr(details, "reasoning_tokens", None) if details is not None else None
    if reasoning is not None:
        parts.append(f"reasoning={reasoning}")
    return "usage[" + ", ".join(parts) + "]"


def load_prompts() -> dict[str, Any]:
    """从 prompt.yaml 加载提示词配置，文件变更后自动刷新"""
    global _prompts_cache, _prompts_mtime
    mtime = PROMPT_YAML_PATH.stat().st_mtime
    if _prompts_cache is None or mtime != _prompts_mtime:
        with PROMPT_YAML_PATH.open(encoding="utf-8") as f:
            _prompts_cache = yaml.safe_load(f)
        _prompts_mtime = mtime
    return _prompts_cache


def load_language() -> dict[str, Any]:
    """从 language.yaml 加载界面文案，文件变更后自动刷新"""
    global _language_cache, _language_mtime
    mtime = LANGUAGE_YAML_PATH.stat().st_mtime
    if _language_cache is None or mtime != _language_mtime:
        with LANGUAGE_YAML_PATH.open(encoding="utf-8") as f:
            _language_cache = yaml.safe_load(f)
        _language_mtime = mtime
    return _language_cache


def get_business_tables() -> list[str]:
    """业务表白名单，与 config.toml 中 business_tables 保持一致"""
    return list(load_config()["business_tables"])


def get_table_documentation() -> str:
    """向量库业务文档"""
    doc = load_prompts()["table_documentation"].strip()
    store = load_config().get("rag_qa", {}).get("store", {}) or {}
    return doc.replace("{store_name}", str(store.get("store_name", "")))


def get_sql_prompt_schema() -> str:
    """SQL Prompt 紧凑表结构（Schema Linking 关闭时使用）"""
    return load_prompts().get("sql_prompt_schema", "").strip() or get_table_documentation()


# ---------------------------------------------------------------------------
# Schema Linking（方案 A）：表卡+列卡离线索引 → TopK → Rerank → Top2 表
# ---------------------------------------------------------------------------

SCHEMA_DOCS_TABLE = "schema_docs"

# 表级业务含义（写入表卡）
SCHEMA_TABLE_MEANINGS: dict[str, str] = {
    "order_product_item": (
        "订单商品明细，一单多商品行；查订单量、销量、实付销售额、城市、商品类目时用此表"
    ),
    "order_after_sales": "售后与退款明细；退款原因、退款成功金额、售后类型",
    "order_problem": "问题订单；商家服务问题描述、问题单退款、是否平台介入",
    "data_import_log": "CSV 导入日志；查导入文件路径、表名与行数",
}

# 关键列业务含义（补充 COMMENT / 示例）
SCHEMA_COLUMN_MEANINGS: dict[tuple[str, str], str] = {
    ("order_product_item", "order_no"): "订单号，关联售后/问题单的主键",
    ("order_product_item", "order_date"): "订单日期 DATE，按日/月筛选用此列",
    ("order_product_item", "product_category"): (
        "商品类目路径；一级类目过滤用 LIKE '一级类目>%'，勿编造 product_category_level1"
    ),
    ("order_product_item", "product_name"): "商品名称",
    ("order_product_item", "product_qty"): "商品销量/件数",
    ("order_product_item", "product_actual_sales"): "商品实付销售额（元）",
    ("order_product_item", "store_city"): "门店城市",
    ("order_product_item", "store_id"): "店铺ID",
    ("order_after_sales", "display_order_no"): "售后侧订单号，对应 p.order_no",
    ("order_after_sales", "refund_reason"): "退款原因",
    ("order_after_sales", "refund_success_amount"): "退款成功金额",
    ("order_problem", "merchant_service_issue"): "商家服务问题描述",
    ("order_problem", "refund_amount"): "问题单退款金额",
    ("data_import_log", "table_name"): "导入目标表名",
    ("data_import_log", "row_count"): "导入行数",
}

SCHEMA_JOIN_RULES = (
    "关联：order_product_item.order_no = order_after_sales.display_order_no；"
    "order_product_item.order_no = order_problem.order_no；推荐别名 p/a/pr"
)

_schema_reranker = None


def _get_rag_qa_module() -> Any:
    """加载 rag_qa 模块（与 tools.get_rag_qa_module 同名单例，避免重复权重）"""
    cached = sys.modules.get("rag_qa")
    if cached is not None:
        return cached
    rag_path = PROJECT_ROOT / "data" / "rag" / "rag_qa.py"
    spec = importlib.util.spec_from_file_location("rag_qa", rag_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载 rag_qa: {rag_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["rag_qa"] = mod
    spec.loader.exec_module(mod)
    return mod


def is_schema_link_enabled() -> bool:
    """是否启用 Schema Linking，读取 [vanna_sql].schema_link_enabled"""
    return _parse_bool(get_vanna_sql_config().get("schema_link_enabled", True))


def get_schema_retrieve_k() -> int:
    """Schema 粗排 TopK"""
    return int(get_vanna_sql_config().get("schema_retrieve_k", 10))


def get_schema_rerank_top_tables() -> int:
    """精排后保留表数上限（JOIN 补全后可超过）"""
    return int(get_vanna_sql_config().get("schema_rerank_top_tables", 2))


def get_schema_sample_values() -> int:
    """每列抽样示例值个数"""
    return int(get_vanna_sql_config().get("schema_sample_values", 3))


def get_schema_rerank_model() -> str:
    """Schema Rerank 模型路径，须在 [vanna_sql].schema_rerank_model 配置"""
    path = str(get_vanna_sql_config().get("schema_rerank_model") or "").strip()
    if not path:
        raise ValueError("缺少 [vanna_sql].schema_rerank_model，无法做 Schema Linking 精排")
    return path


def _safe_sql_ident(name: str) -> str:
    """校验表/列标识符，防止拼接 SQL 注入"""
    text = str(name or "").strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", text):
        raise ValueError(f"非法 SQL 标识符: {name}")
    return text


def get_schema_reranker():
    """懒加载 Schema Linking 用 CrossEncoder；路径与 RAG 相同时复用单例"""
    global _schema_reranker
    if _schema_reranker is not None:
        return _schema_reranker
    rag = _get_rag_qa_module()
    schema_path = Path(get_schema_rerank_model()).resolve()
    rag_cfg = rag.get_rag_qa_config()
    rag_path = Path(str(rag_cfg.get("rerank_model") or "")).resolve()
    if schema_path == rag_path and str(rag_cfg.get("rerank_model") or "").strip():
        _schema_reranker = rag.get_rerank_model()
    else:
        from sentence_transformers import CrossEncoder

        _schema_reranker = CrossEncoder(get_schema_rerank_model())
    return _schema_reranker


def fetch_schema_column_meta(conn: Any) -> list[dict[str, str]]:
    """从 information_schema 读取白名单表的列元数据"""
    tables = get_business_tables()
    database = get_mysql_connection_params()["database"]
    placeholders = ", ".join(["%s"] * len(tables))
    sql = (
        "SELECT TABLE_NAME, COLUMN_NAME, DATA_TYPE, COLUMN_COMMENT "
        "FROM information_schema.COLUMNS "
        f"WHERE TABLE_SCHEMA = %s AND TABLE_NAME IN ({placeholders}) "
        "ORDER BY TABLE_NAME, ORDINAL_POSITION"
    )
    rows_out: list[dict[str, str]] = []
    with conn.cursor() as cursor:
        cursor.execute(sql, [database, *tables])
        rows = cursor.fetchall()
    for row in rows:
        if isinstance(row, dict):
            table = str(row.get("TABLE_NAME") or "")
            column = str(row.get("COLUMN_NAME") or "")
            data_type = str(row.get("DATA_TYPE") or "")
            comment = str(row.get("COLUMN_COMMENT") or "")
        else:
            table, column, data_type, comment = (
                str(row[0]),
                str(row[1]),
                str(row[2]),
                str(row[3] or ""),
            )
        rows_out.append(
            {
                "table_name": table,
                "column_name": column,
                "data_type": data_type,
                "column_comment": comment,
            }
        )
    return rows_out


def fetch_column_sample_values(
    conn: Any,
    table_name: str,
    column_name: str,
    limit: int,
) -> list[str]:
    """抽样列非空示例值"""
    table = _safe_sql_ident(table_name)
    column = _safe_sql_ident(column_name)
    n = max(1, int(limit))
    sql = (
        f"SELECT DISTINCT `{column}` AS v FROM `{table}` "
        f"WHERE `{column}` IS NOT NULL AND CAST(`{column}` AS CHAR) <> '' "
        f"LIMIT {n}"
    )
    values: list[str] = []
    with conn.cursor() as cursor:
        cursor.execute(sql)
        rows = cursor.fetchall()
    for row in rows:
        if isinstance(row, dict):
            raw = row.get("v")
        else:
            raw = row[0]
        if raw is None:
            continue
        text = str(raw).strip()
        if text:
            values.append(text[:80])
    return values


def _content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def build_schema_doc_records(conn: Any) -> list[dict[str, Any]]:
    """离线生成表卡 + 列卡文档记录（尚未嵌入）"""
    sample_n = get_schema_sample_values()
    meta_rows = fetch_schema_column_meta(conn)
    by_table: dict[str, list[dict[str, str]]] = {}
    for row in meta_rows:
        by_table.setdefault(row["table_name"], []).append(row)

    records: list[dict[str, Any]] = []
    for table_name, cols in by_table.items():
        meaning = SCHEMA_TABLE_MEANINGS.get(
            table_name, f"业务表 {table_name}"
        )
        col_names = ", ".join(c["column_name"] for c in cols)
        table_text = (
            f"表 {table_name}：{meaning}。"
            f"字段列表：{col_names}。"
            f"{SCHEMA_JOIN_RULES}。"
        )
        records.append(
            {
                "id": deterministic_uuid(f"schema-table-{table_name}")[:36],
                "doc_type": "table",
                "table_name": table_name,
                "column_name": "",
                "text": table_text,
                "content_hash": _content_hash(table_text),
            }
        )
        for col in cols:
            column_name = col["column_name"]
            samples = fetch_column_sample_values(
                conn, table_name, column_name, sample_n
            )
            sample_part = "；".join(samples) if samples else "无"
            biz = SCHEMA_COLUMN_MEANINGS.get((table_name, column_name), "")
            comment = col["column_comment"] or "无"
            col_text = (
                f"列 {table_name}.{column_name}：类型 {col['data_type']}。"
                f"注释：{comment}。"
                f"示例值：{sample_part}。"
            )
            if biz:
                col_text += f"业务含义：{biz}。"
            records.append(
                {
                    "id": deterministic_uuid(
                        f"schema-col-{table_name}-{column_name}"
                    )[:36],
                    "doc_type": "column",
                    "table_name": table_name,
                    "column_name": column_name,
                    "text": col_text,
                    "content_hash": _content_hash(col_text),
                }
            )
    return records


def clear_schema_docs_table(vn: "MyVanna") -> None:
    """清空 Schema Linking 向量表"""
    if SCHEMA_DOCS_TABLE in vn._list_table_names():
        vn.db.drop_table(SCHEMA_DOCS_TABLE)


def train_schema_index(vn: "MyVanna", conn: Any | None = None) -> int:
    """离线训练 Schema Linking 索引（表卡+列卡写入 LanceDB schema_docs）"""
    own_conn = False
    if conn is None:
        mysql = get_mysql_connection_params()
        conn = pymysql.connect(
            host=mysql["host"],
            port=mysql["port"],
            user=mysql["user"],
            password=mysql["password"],
            database=mysql["database"],
            charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor,
        )
        own_conn = True
    try:
        records = build_schema_doc_records(conn)
        clear_schema_docs_table(vn)
        for rec in records:
            vector = vn.generate_embedding(rec["text"])
            payload = {
                "id": rec["id"],
                "doc_type": rec["doc_type"],
                "table_name": rec["table_name"],
                "column_name": rec["column_name"],
                "text": rec["text"],
                "content_hash": rec["content_hash"],
                "vector": vector,
            }
            vn._upsert_record(SCHEMA_DOCS_TABLE, payload)
        print(f"Schema Linking 索引完成，共 {len(records)} 条（表卡+列卡）")
        return len(records)
    finally:
        if own_conn and conn is not None:
            conn.close()


def load_all_schema_docs(vn: "MyVanna") -> list[dict[str, Any]]:
    """读取全部 schema_docs 记录"""
    if SCHEMA_DOCS_TABLE not in vn._list_table_names():
        return []
    df = vn.db.open_table(SCHEMA_DOCS_TABLE).to_pandas()
    if df.empty:
        return []
    return [row for row in df.to_dict(orient="records") if row.get("id") != "_init"]


def search_schema_docs(
    vn: "MyVanna",
    question: str,
    retrieve_k: int | None = None,
) -> list[dict[str, Any]]:
    """问句向量粗排 Schema 文档"""
    k = retrieve_k if retrieve_k is not None else get_schema_retrieve_k()
    rows = vn._search_table(SCHEMA_DOCS_TABLE, question, k)
    return rows


def rerank_schema_docs(
    question: str,
    docs: list[dict[str, Any]],
) -> list[tuple[dict[str, Any], float]]:
    """CrossEncoder 精排 Schema 文档（与 RAG 共用本地模型锁）"""
    if not docs:
        return []
    rag = _get_rag_qa_module()
    model = get_schema_reranker()
    pairs = [(question, str(d.get("text") or "")) for d in docs]
    with rag.local_model_lock():
        scores = model.predict(pairs)
    ranked = list(zip(docs, [float(s) for s in scores]))
    ranked.sort(key=lambda x: x[1], reverse=True)
    return ranked


# 同表兜底关键列（列召回漏时补进详述，避免缺 order_date 等）
SCHEMA_ESSENTIAL_COLUMNS: dict[str, tuple[str, ...]] = {
    "order_product_item": (
        "order_no",
        "order_date",
        "product_category",
        "product_qty",
        "product_actual_sales",
        "product_name",
        "store_id",
        "store_city",
    ),
    "order_after_sales": (
        "display_order_no",
        "refund_reason",
        "refund_success_amount",
        "after_sales_type",
    ),
    "order_problem": (
        "order_no",
        "merchant_service_issue",
        "refund_amount",
        "is_platform_intervene",
    ),
    "data_import_log": ("table_name", "row_count", "file_path", "status"),
}


def question_needs_join_side_tables(question: str) -> bool:
    """问句是否需要售后/问题单侧表"""
    q = question or ""
    return any(k in q for k in ("退款", "售后", "问题单", "问题订单"))


def apply_schema_join_completion(tables: list[str], question: str) -> list[str]:
    """JOIN 补全 + 无联表信号时剔除售后/问题表（避免全表灌入）"""
    selected: list[str] = []
    for name in tables:
        if name and name not in selected:
            selected.append(name)
    q = question or ""
    needs_side = question_needs_join_side_tables(q)
    needs_fact = any(
        t in ("order_after_sales", "order_problem") for t in selected
    ) or needs_side
    if needs_fact and "order_product_item" not in selected:
        selected.insert(0, "order_product_item")
    if any(k in q for k in ("退款", "售后")) and "order_after_sales" not in selected:
        selected.append("order_after_sales")
    if any(k in q for k in ("问题单", "问题订单")) and "order_problem" not in selected:
        selected.append("order_problem")
    # 无联表信号：即使向量误召回售后/问题表也剔除，只保留商品主表等
    if not needs_side and "order_product_item" in selected:
        selected = [
            t
            for t in selected
            if t not in ("order_after_sales", "order_problem")
        ]
    return selected


def aggregate_top_tables(
    ranked_docs: list[tuple[dict[str, Any], float]],
    *,
    top_n: int,
    question: str,
) -> list[str]:
    """按表聚合精排分，取 TopN 表并做 JOIN 补全/剪枝"""
    table_scores: dict[str, float] = {}
    for doc, score in ranked_docs:
        table = str(doc.get("table_name") or "").strip()
        if not table:
            continue
        prev = table_scores.get(table)
        if prev is None or score > prev:
            table_scores[table] = score
    ordered = sorted(table_scores.items(), key=lambda x: x[1], reverse=True)
    selected = [name for name, _ in ordered[: max(1, int(top_n))]]
    return apply_schema_join_completion(selected, question)


def select_top_column_hits(
    ranked_docs: list[tuple[dict[str, Any], float]],
    *,
    top_m: int,
    tables: list[str],
) -> list[tuple[str, str]]:
    """从精排列卡中取 Top-M（table, column），仅限已选表"""
    table_set = set(tables)
    picked: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for doc, _score in ranked_docs:
        if str(doc.get("doc_type") or "") != "column":
            continue
        table = str(doc.get("table_name") or "").strip()
        column = str(doc.get("column_name") or "").strip()
        if not table or not column or table not in table_set:
            continue
        key = (table, column)
        if key in seen:
            continue
        seen.add(key)
        picked.append(key)
        if len(picked) >= max(1, int(top_m)):
            break
    # 补同表关键列
    for table in tables:
        for column in SCHEMA_ESSENTIAL_COLUMNS.get(table, ()):
            key = (table, column)
            if key in seen:
                continue
            seen.add(key)
            picked.append(key)
    return picked


def catalog_columns_for_tables(
    table_columns: dict[str, set[str]],
    tables: list[str],
) -> dict[str, list[str]]:
    """按表输出排序后的允许列名列表"""
    out: dict[str, list[str]] = {}
    for table in tables:
        cols = table_columns.get(table.lower(), set()) or table_columns.get(table, set())
        out[table] = sorted(str(c) for c in cols if c)
    return out


def catalog_from_schema_docs(
    all_docs: list[dict[str, Any]],
    tables: list[str],
) -> dict[str, set[str]]:
    """无 MySQL 连接时，从 schema_docs 列卡拼列目录"""
    table_set = set(tables)
    result: dict[str, set[str]] = {t.lower(): set() for t in tables}
    for doc in all_docs:
        if str(doc.get("doc_type") or "") != "column":
            continue
        table = str(doc.get("table_name") or "").strip()
        column = str(doc.get("column_name") or "").strip()
        if table not in table_set or not column:
            continue
        result.setdefault(table.lower(), set()).add(column.lower())
    return result


def get_sql_schema_allowlist_constraint() -> str:
    """允许列强约束文案（prompt.yaml，可回退默认句）"""
    text = str(
        load_prompts().get("sql_schema_allowlist_constraint") or ""
    ).strip()
    if text:
        return text
    return (
        "===允许列强约束===\n"
        "下列为本次允许使用的全部表与列；生成 SELECT 时 "
        "FROM/JOIN/WHERE/SELECT/GROUP BY/ORDER BY 中的列名必须属于本清单。\n"
        "禁止使用清单外的任何标识符（包括根据业务用语自行推断的列名）。\n"
        "若清单无法表达用户问题，只输出一行：无法生成 SQL。"
    )


def _format_highlighted_column_line(table: str, column: str) -> str:
    """详述列：列名 + 短业务义（无长示例）"""
    meaning = SCHEMA_COLUMN_MEANINGS.get((table, column), "")
    if meaning:
        return f"- {column}: {meaning}"
    return f"- {column}"


def format_linked_schema_prompt(
    selected_tables: list[str],
    *,
    allowlist: dict[str, list[str]],
    highlighted: list[tuple[str, str]] | None = None,
) -> str:
    """
    紧凑 Schema + 真列白名单强约束。
    详述 Top 命中列；同表其余列仅列名清单（无长示例/无乱码注释）。
    """
    lines: list[str] = [get_sql_schema_allowlist_constraint(), ""]
    highlighted = highlighted or []
    highlight_by_table: dict[str, list[str]] = {}
    for table, column in highlighted:
        if table in selected_tables:
            highlight_by_table.setdefault(table, []).append(column)

    for table in selected_tables:
        meaning = SCHEMA_TABLE_MEANINGS.get(table, table)
        allowed = list(allowlist.get(table) or [])
        if not allowed:
            # 兜底：至少列出详述列
            allowed = list(highlight_by_table.get(table) or [])
        allowed_lower = {c.lower(): c for c in allowed}
        lines.append(f"【{table}】{meaning}")
        lines.append(f"允许列: {', '.join(allowed)}")
        hi_cols = highlight_by_table.get(table) or []
        shown: set[str] = set()
        for col in hi_cols:
            real = allowed_lower.get(col.lower(), col)
            if real.lower() in shown:
                continue
            if real.lower() not in allowed_lower and allowed:
                continue
            lines.append(_format_highlighted_column_line(table, real))
            shown.add(real.lower())
        rest = [c for c in allowed if c.lower() not in shown]
        if rest:
            lines.append(f"其他列: {', '.join(rest)}")
    lines.append(f"===表关联===\n{SCHEMA_JOIN_RULES}")
    return "\n".join(lines)


def build_linked_schema_for_question(vn: "MyVanna", question: str) -> str:
    """在线 Schema Linking：粗排→精排→Top 列卡 + 真列白名单（非全表 dump）"""
    if SCHEMA_DOCS_TABLE not in vn._list_table_names():
        raise RuntimeError(
            "Schema Linking 索引未建立，请先执行: "
            "python data/sql/sql_vanna.py train-schema"
        )
    retrieved = search_schema_docs(vn, question)
    if not retrieved:
        raise RuntimeError("Schema Linking 粗排无结果，请检查 schema_docs 索引")
    ranked = rerank_schema_docs(question, retrieved)
    tables = aggregate_top_tables(
        ranked,
        top_n=get_schema_rerank_top_tables(),
        question=question,
    )
    all_docs = load_all_schema_docs(vn)
    highlighted = select_top_column_hits(
        ranked,
        top_m=get_schema_prompt_top_columns(),
        tables=tables,
    )

    table_columns: dict[str, set[str]] | None = None
    try:
        conn = getattr(vn, "_mysql_conn", None)
        if conn is not None:
            table_columns = get_business_table_columns(conn)
    except Exception:
        table_columns = None
    if not table_columns:
        table_columns = catalog_from_schema_docs(all_docs, tables)

    allowlist = catalog_columns_for_tables(table_columns, tables)
    # 允许集与详述列对齐：catalog 有则用 catalog；无连接时用 docs
    linked = format_linked_schema_prompt(
        tables,
        allowlist=allowlist,
        highlighted=highlighted,
    )
    print(
        f"Schema Linking: retrieve={len(retrieved)}, "
        f"tables={tables}, top_cols={len(highlighted)}, "
        f"prompt_chars={len(linked)}"
    )
    return linked


def resolve_sample_intent(question: str) -> str:
    """从 sql_examples.yaml 反查样例 intent（按规范化问句）"""
    qn = normalize_sql_question(question)
    for row in get_sample_sql_pair_records():
        if normalize_sql_question(row.get("question", "")) == qn:
            return str(row.get("intent") or "").strip()
    return ""


def select_sql_few_shot(
    question: str,
    candidates: list[dict[str, Any]],
    *,
    max_few: int | None = None,
) -> list[dict[str, Any]]:
    """
    高相似/近似问句置顶，再按 intent 去重，截断至 max_few。
    candidates 项需含 question/sql；可选 _distance（越小越相似）、intent。
    """
    limit = get_max_sql_few_shot() if max_few is None else max(1, int(max_few))
    qn = normalize_sql_question(question)
    scored: list[tuple[float, dict[str, Any]]] = []
    for idx, item in enumerate(candidates):
        if not isinstance(item, dict):
            continue
        cq = normalize_sql_question(str(item.get("question") or ""))
        if not cq or not str(item.get("sql") or "").strip():
            continue
        pin = 0.0
        if cq == qn:
            pin = 1_000.0
        elif cq in qn or qn in cq:
            pin = 100.0
        dist_raw = item.get("_distance")
        try:
            dist = float(dist_raw) if dist_raw is not None else float(idx)
        except (TypeError, ValueError):
            dist = float(idx)
        intent = str(item.get("intent") or "").strip() or resolve_sample_intent(cq)
        enriched = dict(item)
        enriched["intent"] = intent
        scored.append((pin - dist, enriched))
    scored.sort(key=lambda x: x[0], reverse=True)

    selected: list[dict[str, Any]] = []
    seen_q: set[str] = set()
    seen_intent: set[str] = set()

    def _take(*, respect_intent: bool) -> None:
        for _score, item in scored:
            if len(selected) >= limit:
                return
            cq = normalize_sql_question(str(item.get("question") or ""))
            if cq in seen_q:
                continue
            intent = str(item.get("intent") or "").strip()
            if respect_intent and intent and intent in seen_intent:
                continue
            selected.append(item)
            seen_q.add(cq)
            if intent:
                seen_intent.add(intent)

    _take(respect_intent=True)
    if len(selected) < limit:
        _take(respect_intent=False)
    return selected


def get_sql_response_guidelines() -> str:
    """Vanna Web 路径 SQL 回复规范"""
    return load_prompts()["sql_response_guidelines"]


def build_sql_system_prompt(*, compact: bool = False) -> str:
    """角色 + 背景 + 表关系 + 反幻觉规则，供 Vanna 使用"""
    prompts = load_prompts()
    store = load_config().get("rag_qa", {}).get("store", {}) or {}
    today = date.today()
    fmt = {
        "current_date": today.isoformat(),
        "current_year": today.year,
        "store_name": str(store.get("store_name", "")),
        "store_id": str(store.get("store_id", "")),
        "store_city": str(store.get("store_city", "")),
        "store_context": (
            f"门店：{store.get('store_name', '')}（店铺ID：{store.get('store_id', '')}，"
            f"城市：{store.get('store_city', '')}）"
        ),
    }

    def _fmt(text: str) -> str:
        block = str(text or "").strip()
        for key, value in fmt.items():
            block = block.replace(f"{{{key}}}", str(value))
        return block

    key = "sql_system_prompt_compact" if compact else "sql_system_prompt"
    base = _fmt(prompts.get(key) or prompts["sql_system_prompt"])
    date_rules = prompts.get("date_time_rules", "").strip()
    if not date_rules:
        return base
    return f"{base}\n\n{_fmt(date_rules)}"


def get_sample_sql_pair_records() -> list[dict[str, str]]:
    """
    加载 NL-SQL 样例记录（含 intent）。
    优先 config/sql_examples.yaml；若无则回退 config.toml sample_sql_pairs。
    """
    records: list[dict[str, str]] = []
    if SQL_EXAMPLES_YAML_PATH.is_file():
        with SQL_EXAMPLES_YAML_PATH.open(encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        raw_pairs = data.get("pairs") or []
        for item in raw_pairs:
            if not isinstance(item, dict):
                continue
            question = str(item.get("question") or "").strip()
            sql = str(item.get("sql") or "").strip()
            if not question or not sql:
                continue
            records.append(
                {
                    "question": question,
                    "sql": sql,
                    "intent": str(item.get("intent") or "").strip(),
                }
            )
    if records:
        return _dedupe_sample_records(records)

    for item in load_config().get("sample_sql_pairs") or []:
        if not isinstance(item, dict):
            continue
        question = str(item.get("question") or "").strip()
        sql = str(item.get("sql") or "").strip()
        if not question or not sql:
            continue
        records.append(
            {
                "question": question,
                "sql": sql,
                "intent": str(item.get("intent") or "").strip(),
            }
        )
    return _dedupe_sample_records(records)


def _dedupe_sample_records(records: list[dict[str, str]]) -> list[dict[str, str]]:
    """按规范问句+规范 SQL 去重，保留首次出现顺序"""
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for row in records:
        key = (
            normalize_sql_question(row["question"])
            + "\0"
            + _normalize_sql_text(row["sql"])
        )
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        out.append(row)
    return out


def get_sample_sql_pairs() -> list[tuple[str, str]]:
    """历史 SQL 样例，用于向量库训练与 few-shot 召回"""
    return [(r["question"], r["sql"]) for r in get_sample_sql_pair_records()]


def get_web_ui_config() -> dict[str, str]:
    """Vanna Web 界面标题配置"""
    return load_language()["web_ui"]


def get_ui_label_replacements() -> list[tuple[str, str]]:
    """Web 界面英文文案 -> 中文，长字符串优先避免误替换"""
    labels = load_language()["web_ui"].get("labels", {})
    return sorted(labels.items(), key=lambda item: len(item[0]), reverse=True)


def get_api_header_replacements() -> dict[str, str]:
    """API 返回 header 字段的中英文映射"""
    return load_language()["web_ui"].get("api_headers", {})


def apply_ui_label_replacements(content: str) -> str:
    """将 Vanna 前端资源中的英文界面文案替换为中文"""
    result = content
    for src, dst in get_ui_label_replacements():
        result = result.replace(src, dst)
    return result


def _localized_assets_key() -> str:
    """根据 Vanna 前端资源与 language.yaml 内容生成版本指纹"""
    language_mtime = LANGUAGE_YAML_PATH.stat().st_mtime
    payload = f"{hashlib.sha256(js_content.encode()).hexdigest()}:{language_mtime}"
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def build_localized_vanna_js() -> str:
    """生成中文化后的 Vanna 前端 JS，language.yaml 或 Vanna 资源变更后自动重建"""
    global _localized_js_cache, _localized_js_key
    cache_key = _localized_assets_key()
    if _localized_js_cache is None or _localized_js_key != cache_key:
        _localized_js_cache = apply_ui_label_replacements(js_content)
        _localized_js_key = cache_key
    return _localized_js_cache


def build_localized_vanna_html() -> str:
    """生成中文化后的 Vanna 首页 HTML"""
    global _localized_html_cache, _localized_html_key
    cache_key = _localized_assets_key()
    if _localized_html_cache is None or _localized_html_key != cache_key:
        web_ui = get_web_ui_config()
        html = html_content.replace('lang="en"', 'lang="zh-CN"')
        html = html.replace("<title>Vanna.AI</title>", f"<title>{web_ui['title']}</title>")
        _localized_html_cache = apply_ui_label_replacements(html)
        _localized_html_key = cache_key
    return _localized_html_cache


VANNA_ASSETS_DIR = Path(__file__).resolve().parent / "vanna_assets"
VANNA_ASSETS_MANIFEST = VANNA_ASSETS_DIR / ".assets_manifest"
# 文件名须与 vanna.legacy.flask.assets.html_content 内引用一致
VANNA_JS_FILENAME = "index-35bab439.js"
VANNA_CSS_FILENAME = "index-f228f78f.css"


def ensure_chinese_vanna_assets() -> tuple[str, str]:
    """写入中文化静态资源，Vanna 版本或文案变更时自动重新生成"""
    VANNA_ASSETS_DIR.mkdir(exist_ok=True)
    assets_key = _localized_assets_key()
    js_path = VANNA_ASSETS_DIR / VANNA_JS_FILENAME
    css_path = VANNA_ASSETS_DIR / VANNA_CSS_FILENAME
    index_path = VANNA_ASSETS_DIR / "index.html"

    manifest_ok = (
        VANNA_ASSETS_MANIFEST.exists()
        and VANNA_ASSETS_MANIFEST.read_text(encoding="utf-8").strip() == assets_key
        and js_path.exists()
        and css_path.exists()
        and index_path.exists()
    )
    if not manifest_ok:
        js_path.write_text(build_localized_vanna_js(), encoding="utf-8")
        css_path.write_text(css_content, encoding="utf-8")
        index_path.write_text(build_localized_vanna_html(), encoding="utf-8")
        VANNA_ASSETS_MANIFEST.write_text(assets_key, encoding="utf-8")

    return str(VANNA_ASSETS_DIR), str(index_path)


class ChineseVannaFlaskApp(VannaFlaskApp):
    """Vanna Web 界面中文化：API header 字段"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        header_map = get_api_header_replacements()

        @self.flask_app.after_request
        def localize_api_headers(response):
            if not response.content_type or "json" not in response.content_type:
                return response
            data = response.get_json(silent=True)
            if not isinstance(data, dict):
                return response
            header = data.get("header")
            if isinstance(header, str) and header in header_map:
                data["header"] = header_map[header]
                response.data = json.dumps(data, ensure_ascii=False)
                response.headers["Content-Type"] = "application/json; charset=utf-8"
            return response


def get_demo_example_question() -> str:
    """命令行 demo 默认示例问题"""
    return load_config()["demo"]["example_question"]


class LanceDB_VectorStore(VannaBase):
    """基于 LanceDB 的 Vanna 向量存储实现"""

    def __init__(self, config=None):
        if config is None:
            config = {}

        VannaBase.__init__(self, config=config)

        self.path = str(config.get("path", LANCEDB_PATH))
        self.embedding_dim = config.get("embedding_dim", EMBEDDING_DIM)
        self.n_results_sql = config.get("n_results_sql", N_RESULTS_SQL)
        self.n_results_ddl = config.get("n_results_ddl", N_RESULTS_DDL)
        self.n_results_documentation = config.get(
            "n_results_documentation", N_RESULTS_DOCUMENTATION
        )

        # 复用 rag_qa 进程内 bge-m3 单例，避免与 RAG 重复加载
        self.embedding_model = config.get("embedding_model_instance")
        if self.embedding_model is None:
            self.embedding_model = _get_rag_qa_module().get_embedding_model()
        self.db = lancedb.connect(self.path)

    @staticmethod
    def _validate_record_id(record_id: str) -> None:
        """校验 LanceDB 记录 id 格式，避免 delete 过滤表达式被特殊字符破坏"""
        if not _SAFE_RECORD_ID.match(record_id):
            raise ValueError(f"非法 record id: {record_id}")

    def _delete_record_by_id(self, table_name: str, record_id: str) -> None:
        self._validate_record_id(record_id)
        table = self.db.open_table(table_name)
        table.delete(f"id = '{record_id}'")

    def _list_table_names(self) -> list[str]:
        """获取 LanceDB 表名列表（兼容 list_tables 返回 ListTablesResponse）"""
        tables = self.db.list_tables()
        if isinstance(tables, list):
            return tables
        if hasattr(tables, "tables"):
            return list(tables.tables)
        return list(tables)

    def generate_embedding(self, data: str, **kwargs) -> list[float]:
        # 走 rag_qa.generate_embedding：归一化 + 本地模型锁
        vec = _get_rag_qa_module().generate_embedding(str(data or ""))
        return np.asarray(vec, dtype=np.float32).tolist()

    def _search_table(self, table_name: str, question: str, limit: int) -> list[dict[str, Any]]:
        if table_name not in self._list_table_names():
            return []

        table = self.db.open_table(table_name)
        query_vector = np.array(self.generate_embedding(question), dtype=np.float32)
        result = table.search(query_vector).limit(limit).to_pandas()
        if result.empty:
            return []

        records = result.to_dict(orient="records")
        return [row for row in records if row.get("id") != "_init"]

    @staticmethod
    def _extract_text_rows(rows: list[dict[str, Any]]) -> list:
        texts = []
        for row in rows:
            text = row.get("text")
            if text:
                texts.append(text)
        return texts

    def _upsert_record(self, table_name: str, record: dict[str, Any]) -> None:
        record_id = record["id"]
        if table_name not in self._list_table_names():
            try:
                self.db.create_table(table_name, data=[record])
                return
            except ValueError as e:
                # LanceDB 同一会话内 create 后 list_tables 可能尚未刷新
                if "already exists" not in str(e):
                    raise

        table = self.db.open_table(table_name)
        existing = table.to_pandas()
        if not existing.empty and record_id in existing["id"].values:
            self._delete_record_by_id(table_name, record_id)
        table.add([record])

    def add_question_sql(self, question: str, sql: str, **kwargs) -> str:
        # 存储完整 JSON；向量仅嵌入规范化问句（方案 B / C9）
        question_sql_json = json.dumps(
            {"question": question, "sql": sql},
            ensure_ascii=False,
        )
        record_id = deterministic_uuid(question_sql_json) + "-sql"
        embed_text = normalize_sql_question(question)
        self._upsert_record(
            "sql",
            {
                "id": record_id,
                "text": question_sql_json,
                "vector": self.generate_embedding(embed_text),
            },
        )
        return record_id

    def add_ddl(self, ddl: str, **kwargs) -> str:
        record_id = deterministic_uuid(ddl) + "-ddl"
        self._upsert_record(
            "ddl",
            {
                "id": record_id,
                "text": ddl,
                "vector": self.generate_embedding(ddl),
            },
        )
        return record_id

    def add_documentation(self, documentation: str, **kwargs) -> str:
        record_id = deterministic_uuid(documentation) + "-doc"
        self._upsert_record(
            "documentation",
            {
                "id": record_id,
                "text": documentation,
                "vector": self.generate_embedding(documentation),
            },
        )
        return record_id

    def get_similar_question_sql(self, question: str, **kwargs) -> list:
        # 多取若干候选供置顶/intent 去重，最终由 select_sql_few_shot 截断
        pool = max(get_n_results_sql(), get_max_sql_few_shot() * 3, 6)
        rows = self._search_table("sql", question, pool)
        parsed: list[dict[str, Any]] = []
        for row in rows:
            text = row.get("text")
            if not text:
                continue
            try:
                obj = json.loads(text)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            item = {
                "question": str(obj.get("question") or ""),
                "sql": str(obj.get("sql") or ""),
            }
            if "_distance" in row:
                item["_distance"] = row["_distance"]
            intent = str(obj.get("intent") or "").strip()
            if intent:
                item["intent"] = intent
            parsed.append(item)
        return select_sql_few_shot(question, parsed)

    def get_related_ddl(self, question: str, **kwargs) -> list:
        return self._extract_text_rows(
            self._search_table("ddl", question, self.n_results_ddl)
        )

    def get_related_documentation(self, question: str, **kwargs) -> list:
        return self._extract_text_rows(
            self._search_table("documentation", question, self.n_results_documentation)
        )

    def get_training_data(self, **kwargs) -> pd.DataFrame:
        frames = []

        if "sql" in self._list_table_names():
            sql_df = self.db.open_table("sql").to_pandas()
            sql_df = sql_df[sql_df["id"] != "_init"]
            if not sql_df.empty:
                parsed = [json.loads(text) for text in sql_df["text"]]
                frames.append(
                    pd.DataFrame(
                        {
                            "id": sql_df["id"].tolist(),
                            "question": [item["question"] for item in parsed],
                            "content": [item["sql"] for item in parsed],
                            "training_data_type": "sql",
                        }
                    )
                )

        if "ddl" in self._list_table_names():
            ddl_df = self.db.open_table("ddl").to_pandas()
            ddl_df = ddl_df[ddl_df["id"] != "_init"]
            if not ddl_df.empty:
                frames.append(
                    pd.DataFrame(
                        {
                            "id": ddl_df["id"].tolist(),
                            "question": [None] * len(ddl_df),
                            "content": ddl_df["text"].tolist(),
                            "training_data_type": "ddl",
                        }
                    )
                )

        if "documentation" in self._list_table_names():
            doc_df = self.db.open_table("documentation").to_pandas()
            doc_df = doc_df[doc_df["id"] != "_init"]
            if not doc_df.empty:
                frames.append(
                    pd.DataFrame(
                        {
                            "id": doc_df["id"].tolist(),
                            "question": [None] * len(doc_df),
                            "content": doc_df["text"].tolist(),
                            "training_data_type": "documentation",
                        }
                    )
                )

        if not frames:
            return pd.DataFrame(columns=["id", "question", "content", "training_data_type"])
        return pd.concat(frames, ignore_index=True)

    def remove_training_data(self, id: str, **kwargs) -> bool:
        table_name = None
        if id.endswith("-sql"):
            table_name = "sql"
        elif id.endswith("-ddl"):
            table_name = "ddl"
        elif id.endswith("-doc"):
            table_name = "documentation"

        if table_name is None or table_name not in self._list_table_names():
            return False

        self._delete_record_by_id(table_name, id)
        return True


class MyVanna(LanceDB_VectorStore, OpenAI_Chat):
    """Vanna 实例：LanceDB 向量库 + AGICTO LLM"""

    def __init__(self, config=None, client=None):
        LanceDB_VectorStore.__init__(self, config=config)
        OpenAI_Chat.__init__(self, client=client, config=config)
        self._mysql_conn = None
        self._mysql_close = None

    def close(self) -> None:
        """释放 MySQL 连接等资源"""
        if self._mysql_close is not None:
            self._mysql_close()
            self._mysql_close = None
            self._mysql_conn = None

    def submit_prompt(self, prompt, **kwargs) -> str:
        """通过 AGICTO 接口调用 LLM，参考 DEV_AGI进行LLM请求.py"""
        import sys

        sys.path.insert(0, str(PROJECT_ROOT / "agent"))
        from prompt_runtime import PROFILE_SQL, PROFILE_SQL_REFINE, compress_messages

        if prompt is None or len(prompt) == 0:
            raise ValueError("Prompt 为空")

        profile = kwargs.get("prompt_profile", PROFILE_SQL)
        if profile not in (PROFILE_SQL, PROFILE_SQL_REFINE):
            profile = PROFILE_SQL

        model = kwargs.get("model") or self.config.get("model") or get_sql_llm_model()
        override_max = kwargs.get("max_tokens")
        create_kwargs = build_sql_llm_create_kwargs(
            max_tokens=None if override_max is None else int(override_max)
        )
        max_tokens = int(create_kwargs["max_tokens"])
        enable_thinking = bool(create_kwargs["extra_body"]["enable_thinking"])
        print(
            f"正在调用 LLM，模型: {model}，max_tokens={max_tokens}，"
            f"enable_thinking={enable_thinking}"
        )
        messages = compress_messages(list(prompt), profile)
        response = self.client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=self.temperature,
            name=profile,
            **create_kwargs,
        )
        print(f"SQL LLM {_format_sql_llm_usage(getattr(response, 'usage', None))}")
        content = response.choices[0].message.content
        print(f"LLM 返回:\n{content}")
        return content

    def get_sql_prompt(
        self,
        initial_prompt: str,
        question: str,
        question_sql_list: list,
        ddl_list: list,
        doc_list: list,
        **kwargs,
    ):
        """系统规则 + Schema Linking（或紧凑 schema）+ few-shot，不注入完整 DDL"""
        if initial_prompt is None:
            initial_prompt = build_sql_system_prompt(compact=True)

        if is_schema_link_enabled():
            linked = build_linked_schema_for_question(self, question)
            initial_prompt += f"\n===Schema Linking（仅下列表/列可用）\n{linked}\n"
        else:
            schema = get_sql_prompt_schema()
            if schema:
                initial_prompt += f"\n===表字段说明\n{schema}\n"

        if doc_list:
            initial_prompt = self.add_documentation_to_prompt(
                initial_prompt, doc_list, max_tokens=self.max_tokens
            )

        initial_prompt += get_sql_response_guidelines()

        message_log = [self.system_message(initial_prompt)]

        seen_questions: set[str] = set()
        max_few = get_max_sql_few_shot()
        for example in question_sql_list:
            if len(seen_questions) >= max_few:
                break
            if example is None or "question" not in example or "sql" not in example:
                continue
            q = example["question"]
            nq = normalize_sql_question(str(q))
            if nq in seen_questions:
                continue
            seen_questions.add(nq)
            message_log.append(self.user_message(q))
            message_log.append(self.assistant_message(example["sql"]))

        message_log.append(self.user_message(question))

        approx_tokens = self.str_to_approx_token_count(
            "\n".join(
                m.get("content", "") if isinstance(m, dict) else str(m)
                for m in message_log
            )
        )
        mode = "Schema Linking" if is_schema_link_enabled() else "紧凑 schema"
        print(f"SQL Prompt 约 {approx_tokens} tokens（{mode}，未含完整 DDL）")

        return message_log

    def generate_sql(self, question: str, allow_llm_to_see_data=False, **kwargs) -> str:
        """仅召回 SQL 样例 few-shot，跳过 DDL/文档向量检索"""
        initial_prompt = None
        if self.config is not None:
            initial_prompt = self.config.get("initial_prompt", None)

        question_sql_list = self.get_similar_question_sql(question, **kwargs)
        prompt = self.get_sql_prompt(
            initial_prompt=initial_prompt,
            question=question,
            question_sql_list=question_sql_list,
            ddl_list=[],
            doc_list=[],
            **kwargs,
        )
        self.log(title="SQL Prompt", message=prompt)
        llm_response = self.submit_prompt(prompt, **kwargs)
        self.log(title="LLM Response", message=llm_response)

        if "intermediate_sql" in llm_response:
            if not allow_llm_to_see_data:
                return (
                    "The LLM is not allowed to see the data in your database. "
                    "Your question requires database introspection to generate "
                    "the necessary SQL. Please set allow_llm_to_see_data=True "
                    "to enable this."
                )
            intermediate_sql = self.extract_sql(llm_response)
            try:
                self.log(title="Running Intermediate SQL", message=intermediate_sql)
                df = self.run_sql(intermediate_sql)
                prompt = self.get_sql_prompt(
                    initial_prompt=initial_prompt,
                    question=question,
                    question_sql_list=question_sql_list,
                    ddl_list=[],
                    doc_list=[f"中间查询结果 {intermediate_sql}:\n{df.to_markdown()}"],
                    **kwargs,
                )
                self.log(title="Final SQL Prompt", message=prompt)
                llm_response = self.submit_prompt(prompt, **kwargs)
                self.log(title="LLM Response", message=llm_response)
            except Exception as e:
                return f"Error running intermediate SQL: {e}"

        return self.extract_sql(llm_response)


def parse_mysql_host_port(host_value: str) -> tuple[str, int]:
    """解析 host:port 格式的数据库地址"""
    if ":" in host_value:
        host, port = host_value.rsplit(":", 1)
        return host, int(port)
    return host_value, 3306


@lru_cache(maxsize=1)
def get_agicto_credentials() -> tuple[str | None, str | None]:
    """读取 AGICTO 接口凭证；优先环境变量，与 at/DEV_AGI进行LLM请求.py 一致"""
    cfg = get_vanna_sql_config()
    api_key = os.getenv("DEV_AGI_API_KEY") or cfg.get("dev_agi_api_key") or None
    base_url = os.getenv("DEV_AGI_URL") or cfg.get("dev_agi_url") or None
    return api_key, base_url


def require_agicto_credentials() -> tuple[str, str]:
    """校验 AGICTO 凭证，缺失时抛出明确错误"""
    api_key, base_url = get_agicto_credentials()
    missing = []
    if not api_key:
        missing.append("DEV_AGI_API_KEY")
    if not base_url:
        missing.append("DEV_AGI_URL")
    if missing:
        raise ValueError(
            f"缺少环境变量: {', '.join(missing)}（参考 at/DEV_AGI进行LLM请求.py）"
        )
    return api_key, base_url


def get_mysql_connection_params() -> dict[str, Any]:
    """汇总 MySQL 连接参数，供 pymysql 连接使用（读 config.toml -> vanna_sql）"""
    cfg = get_vanna_sql_config()
    host_value = str(cfg.get("db_host", "127.0.0.1:3306"))
    host, port = parse_mysql_host_port(host_value)
    return {
        "host": host,
        "port": port,
        "user": str(cfg.get("db_user", "root")),
        "password": str(cfg.get("db_password", "")),
        "database": str(cfg.get("db_name", "operationsdb")),
    }


def get_db_unavailable_reply() -> str:
    """订单库连接失败时返回给用户的文案（prompt.yaml -> operations_agent.db_unavailable_reply）"""
    msg = str(
        (load_prompts().get("operations_agent") or {}).get("db_unavailable_reply", "")
    ).strip()
    return msg or "请联系系统管理员。"


def is_mysql_connection_error(exc: BaseException) -> bool:
    """判断是否为 MySQL 连接类错误（可重连）"""
    if isinstance(exc, pymysql.Error):
        code = exc.args[0] if exc.args else None
        if code in (2003, 2006, 2013, 1045, 1049):
            return True
    text = str(exc).lower()
    markers = (
        "can't connect",
        "cannot connect",
        "connection refused",
        "lost connection",
        "gone away",
        "actively refused",
        "无法连接",
        "连接失败",
    )
    return any(marker in text for marker in markers)


def connect_pymysql_with_retry(**connect_kwargs: Any) -> pymysql.Connection:
    """建立 MySQL 连接；失败后额外重连 MYSQL_RECONNECT_ATTEMPTS 次"""
    last_error: Exception | None = None
    for attempt in range(MYSQL_RECONNECT_ATTEMPTS + 1):
        try:
            return pymysql.connect(**connect_kwargs)
        except pymysql.Error as exc:
            last_error = exc
            if not is_mysql_connection_error(exc) or attempt >= MYSQL_RECONNECT_ATTEMPTS:
                break
            print(
                f"MySQL 连接失败，正在重试 ({attempt + 1}/{MYSQL_RECONNECT_ATTEMPTS})...",
                flush=True,
            )
            time.sleep(0.5 * (attempt + 1))
    raise DatabaseUnavailableError(get_db_unavailable_reply()) from last_error


def is_db_unavailable_output(text: str) -> bool:
    """判断工具输出是否为订单库不可达提示"""
    reply = get_db_unavailable_reply()
    return reply in str(text or "")


def verify_vanna_mysql(vn: MyVanna) -> None:
    """校验 Vanna 绑定的 MySQL 连接；不可达时重连，仍失败则抛出 DatabaseUnavailableError"""
    reconnect = getattr(vn, "_mysql_reconnect", None)
    if not callable(reconnect):
        raise DatabaseUnavailableError(get_db_unavailable_reply())

    last_error: Exception | None = None
    for attempt in range(MYSQL_RECONNECT_ATTEMPTS + 1):
        conn = getattr(vn, "_mysql_conn", None)
        if conn is None:
            last_error = RuntimeError("MySQL 连接未初始化")
            break
        try:
            conn.ping(reconnect=True)
            return
        except pymysql.Error as exc:
            last_error = exc
            if not is_mysql_connection_error(exc) or attempt >= MYSQL_RECONNECT_ATTEMPTS:
                break
            print(
                f"MySQL 连接中断，正在重连 ({attempt + 1}/{MYSQL_RECONNECT_ATTEMPTS})...",
                flush=True,
            )
            reconnect()
            time.sleep(0.5 * (attempt + 1))
    raise DatabaseUnavailableError(get_db_unavailable_reply()) from last_error


def fetch_table_ddls(
    host: str,
    port: int,
    user: str,
    password: str,
    database: str,
    table_names: list[str] | None = None,
) -> list[str]:
    """从 MySQL 读取业务表白名单对应表的 DDL"""
    if table_names is None:
        table_names = get_business_tables()

    conn = pymysql.connect(
        host=host,
        port=port,
        user=user,
        password=password,
        database=database,
        charset="utf8mb4",
    )
    ddls: list[str] = []
    try:
        with conn.cursor() as cursor:
            placeholders = ", ".join(["%s"] * len(table_names))
            cursor.execute(
                f"""
                SELECT TABLE_NAME FROM information_schema.TABLES
                WHERE TABLE_SCHEMA = %s AND TABLE_NAME IN ({placeholders})
                """,
                [database, *table_names],
            )
            existing_tables = {row[0] for row in cursor.fetchall()}
            missing = set(table_names) - existing_tables
            if missing:
                print(f"警告：以下业务表在库中不存在: {', '.join(sorted(missing))}")

            for table_name in table_names:
                if table_name not in existing_tables:
                    continue
                cursor.execute(f"SHOW CREATE TABLE `{table_name}`")
                ddls.append(cursor.fetchone()[1])
    finally:
        conn.close()
    return ddls


def connect_vanna_to_mysql(
    vn: MyVanna,
    host: str,
    port: int,
    user: str,
    password: str,
    dbname: str,
    **kwargs,
) -> None:
    """连接 MySQL 并注册 run_sql；Vanna 内置方法不接受空密码，本地 root 无密码时需走此函数"""
    connect_kwargs = {
        "host": host,
        "port": port,
        "user": user,
        "password": password,
        "database": dbname,
        "cursorclass": pymysql.cursors.DictCursor,
        **kwargs,
    }

    class _ConnHolder:
        conn: pymysql.Connection

    holder = _ConnHolder()
    holder.conn = connect_pymysql_with_retry(**connect_kwargs)
    vn._mysql_conn = holder.conn

    def _reconnect_mysql() -> None:
        old = holder.conn
        if getattr(old, "open", False):
            try:
                old.close()
            except Exception:
                pass
        holder.conn = connect_pymysql_with_retry(**connect_kwargs)
        vn._mysql_conn = holder.conn

    vn._mysql_reconnect = _reconnect_mysql

    def run_sql_mysql(sql: str) -> pd.DataFrame | None:
        last_error: Exception | None = None
        for attempt in range(MYSQL_RECONNECT_ATTEMPTS + 1):
            try:
                assert_readonly_sql(sql)
                table_errors = validate_sql_tables(sql, get_business_tables())
                if table_errors:
                    raise ValueError("; ".join(table_errors))
                holder.conn.ping(reconnect=True)
                # A2：执行前列名白名单校验，避免 Unknown column 冒泡到主 Agent
                assert_sql_columns(sql, get_business_table_columns(holder.conn))
                with holder.conn.cursor() as cs:
                    cs.execute(sql)
                    results = cs.fetchall()
                    return pd.DataFrame(
                        results, columns=[desc[0] for desc in cs.description]
                    )
            except pymysql.Error as exc:
                last_error = exc
                if is_mysql_connection_error(exc) and attempt < MYSQL_RECONNECT_ATTEMPTS:
                    print(
                        f"SQL 执行时 MySQL 断开，正在重连 ({attempt + 1}/{MYSQL_RECONNECT_ATTEMPTS})...",
                        flush=True,
                    )
                    _reconnect_mysql()
                    time.sleep(0.5 * (attempt + 1))
                    continue
                try:
                    holder.conn.rollback()
                except Exception:
                    pass
                if is_mysql_connection_error(exc):
                    raise DatabaseUnavailableError(get_db_unavailable_reply()) from exc
                raise ValidationError(exc) from exc
        raise DatabaseUnavailableError(get_db_unavailable_reply()) from last_error

    def close_mysql() -> None:
        if holder.conn.open:
            holder.conn.close()

    vn.dialect = "MySQL"
    vn.run_sql_is_set = True
    vn.run_sql = run_sql_mysql
    vn._mysql_close = close_mysql


def build_agicto_client() -> OpenAI:
    """创建 AGICTO OpenAI 客户端，参考 DEV_AGI进行LLM请求.py"""
    import sys

    sys.path.insert(0, str(PROJECT_ROOT / "agent"))
    from nanobot_config import build_traced_openai_client

    api_key, base_url = require_agicto_credentials()
    return build_traced_openai_client(api_key=api_key, base_url=base_url, timeout=120.0)


def build_vanna() -> MyVanna:
    """初始化 Vanna 实例并连接数据库"""
    config = {
        "path": str(LANCEDB_PATH),
        "model": get_sql_llm_model(),
        "temperature": LLM_TEMPERATURE,
        "dialect": "MySQL",
        "initial_prompt": build_sql_system_prompt(),
        "n_results_ddl": N_RESULTS_DDL,
        "n_results_documentation": N_RESULTS_DOCUMENTATION,
        "n_results_sql": get_n_results_sql(),
        "embedding_model": get_embedding_model(),
        "embedding_dim": EMBEDDING_DIM,
    }

    client = build_agicto_client()
    vn = MyVanna(config=config, client=client)

    mysql = get_mysql_connection_params()
    connect_vanna_to_mysql(
        vn,
        host=mysql["host"],
        port=mysql["port"],
        user=mysql["user"],
        password=mysql["password"],
        dbname=mysql["database"],
        charset="utf8mb4",
    )
    atexit.register(vn.close)
    return vn


def clear_training_data_by_type(vn: MyVanna, training_data_type: str) -> None:
    """按类型清空向量库训练数据，用于训练前移除陈旧记录"""
    training_data = vn.get_training_data()
    if training_data.empty:
        return
    rows = training_data[training_data["training_data_type"] == training_data_type]
    for record_id in rows["id"]:
        vn.remove_training_data(record_id)


def is_training_stale(vn: MyVanna) -> bool:
    """判断训练数据是否与当前业务表/样例库不一致"""
    training_data = vn.get_training_data()
    if training_data.empty:
        return True

    business_tables = get_business_tables()
    ddl_rows = training_data[training_data["training_data_type"] == "ddl"]
    if len(ddl_rows) != len(business_tables):
        return True

    ddl_text = "\n".join(ddl_rows["content"].astype(str).tolist())
    for table_name in business_tables:
        if f"`{table_name}`" not in ddl_text and f" {table_name} " not in ddl_text:
            return True

    doc_rows = training_data[training_data["training_data_type"] == "documentation"]
    if doc_rows.empty:
        return True

    # 方案 B：样例条数或内容变化则需重训
    sample_records = get_sample_sql_pair_records()
    sql_rows = training_data[training_data["training_data_type"] == "sql"]
    if len(sql_rows) != len(sample_records):
        return True

    trained_questions = {
        normalize_sql_question(str(q))
        for q in sql_rows["question"].tolist()
        if q is not None
    }
    config_questions = {
        normalize_sql_question(r["question"]) for r in sample_records
    }
    if trained_questions != config_questions:
        return True

    return False


def train_vanna(vn: MyVanna) -> None:
    """训练 Vanna：同步业务表 DDL、业务文档、SQL 样例与 Schema Linking 索引"""
    mysql = get_mysql_connection_params()
    ddls = fetch_table_ddls(
        mysql["host"],
        mysql["port"],
        mysql["user"],
        mysql["password"],
        mysql["database"],
    )

    clear_training_data_by_type(vn, "ddl")
    for ddl in ddls:
        vn.add_ddl(ddl)

    clear_training_data_by_type(vn, "documentation")
    vn.add_documentation(get_table_documentation())

    clear_training_data_by_type(vn, "sql")
    for record in get_sample_sql_pair_records():
        vn.add_question_sql(record["question"], record["sql"])

    training_data = vn.get_training_data()
    print(f"训练完成，共 {len(training_data)} 条训练数据")
    print(training_data[["training_data_type", "content"]].head(10))

    if is_schema_link_enabled():
        train_schema_index(vn)


def ensure_trained(vn: MyVanna) -> None:
    """向量库无数据或与业务表不一致时自动重新训练"""
    if is_training_stale(vn):
        print("训练数据缺失或已过期，开始自动训练...")
        train_vanna(vn)
    else:
        training_data = vn.get_training_data()
        print(f"已加载 {len(training_data)} 条训练数据")
    if is_schema_link_enabled() and SCHEMA_DOCS_TABLE not in vn._list_table_names():
        print("Schema Linking 索引缺失，开始构建...")
        train_schema_index(vn)

def run_web_ui(vn: MyVanna, host: str = "0.0.0.0", port: int = 8084) -> None:
    """启动 Vanna Web 界面"""
    web_ui = get_web_ui_config()
    assets_folder, index_html_path = ensure_chinese_vanna_assets()
    app = ChineseVannaFlaskApp(
        vn,
        title=web_ui["title"],
        subtitle=web_ui["subtitle"],
        debug=get_web_debug(),
        allow_llm_to_see_data=get_allow_llm_to_see_data(),
        assets_folder=assets_folder,
        index_html_path=index_html_path,
    )
    print(f"Vanna Web 界面: http://localhost:{port}")
    app.run(host=host, port=port)


_SQL_TOOL_NO_RETRY_HINT = (
    "【工具提示】订单库路径已完成列名校验/纠错，请基于本结果直接回答用户，"
    "禁止再次调用 agentic_search。"
)


def _regenerate_sql_after_column_error(
    vn: MyVanna,
    question: str,
    bad_sql: str,
    error_message: str,
    columns_hint: str,
    *,
    allow_data: bool,
) -> str:
    """列名非法时在 Text-to-SQL 内再生成一版 SQL（B4）"""
    from prompt_runtime import PROFILE_SQL_REFINE

    refine_question = (
        f"-- language: SQL\n"
        f"{question}\n"
        f"【列名纠错】上一版 SQL 含非法列名，必须改正。\n"
        f"错误: {error_message}\n"
        f"上一版SQL:\n{bad_sql}\n"
        f"可用列: {columns_hint}\n"
        f"请只输出一条可执行 SELECT，禁止编造字段。"
    )
    print("列名校验失败，正在工具内纠错重生成 SQL...", flush=True)
    return vn.generate_sql(
        question=refine_question,
        allow_llm_to_see_data=allow_data,
        prompt_profile=PROFILE_SQL_REFINE,
    )


def query_database(vn: MyVanna, question: str) -> str:
    """
    使用 Vanna 原生 RAG + SQL 查询数据库

    Args:
        question: 用户的查询问题

    Returns:
        SQL 与查询结果（Markdown 表格）
    """
    try:
        verify_vanna_mysql(vn)
    except DatabaseUnavailableError as exc:
        print(exc.user_message, flush=True)
        return exc.user_message

    allow_data = get_allow_llm_to_see_data()
    try:
        print(f"正在通过 Vanna 调用 LLM（{get_sql_llm_model()}）生成 SQL...")
        sql = vn.generate_sql(question=question, allow_llm_to_see_data=allow_data)
    except Exception as exc:
        msg = f"订单库查询失败: {exc}"
        print(msg)
        return msg

    if not vn.is_sql_valid(sql):
        msg = f"无法生成有效 SQL，请检查问题描述是否完整。\nLLM 回复:\n{sql}"
        print(msg)
        return msg

    refine_budget = get_sql_column_refine_attempts()
    columns_hint = ""
    try:
        conn = getattr(vn, "_mysql_conn", None)
        if conn is not None:
            columns_hint = format_column_catalog_hint(get_business_table_columns(conn))
    except Exception:
        columns_hint = ""

    last_error: str | None = None
    for attempt in range(refine_budget + 1):
        print(f"生成的 SQL（attempt={attempt + 1}）:\n{sql}")
        try:
            df = vn.run_sql(sql)
        except DatabaseUnavailableError as exc:
            print(exc.user_message, flush=True)
            return exc.user_message
        except Exception as exc:
            last_error = str(exc)
            msg = f"SQL 执行失败: {exc}\n执行的 SQL:\n{sql}"
            print(msg)
            if attempt < refine_budget and is_sql_column_error(last_error):
                try:
                    sql = _regenerate_sql_after_column_error(
                        vn,
                        question,
                        sql,
                        last_error,
                        columns_hint,
                        allow_data=allow_data,
                    )
                except Exception as regen_exc:
                    return (
                        f"{msg}\n列名纠错失败: {regen_exc}\n{_SQL_TOOL_NO_RETRY_HINT}"
                    )
                if not vn.is_sql_valid(sql):
                    return (
                        f"{msg}\n列名纠错后仍无法生成有效 SQL。\n"
                        f"{_SQL_TOOL_NO_RETRY_HINT}"
                    )
                continue
            return f"{msg}\n{_SQL_TOOL_NO_RETRY_HINT}"

        if df is None or df.empty:
            msg = f"查询无结果。\n执行的 SQL:\n{sql}\n{_SQL_TOOL_NO_RETRY_HINT}"
            print(msg)
            return msg

        try:
            table = df.to_markdown(index=False)
        except Exception:
            table = df.to_string(index=False)

        output = f"执行的 SQL:\n{sql}\n\n查询结果:\n{table}"
        print(f"查询结果:\n{table}")
        return output

    return (
        f"SQL 列名校验/纠错后仍失败: {last_error}\n执行的 SQL:\n{sql}\n"
        f"{_SQL_TOOL_NO_RETRY_HINT}"
    )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Vanna + LanceDB SQL 智能体")
    parser.add_argument(
        "command",
        nargs="?",
        default="web",
        choices=["web", "train", "train-schema", "demo"],
        help="web=启动Web界面(默认), train=训练向量库, train-schema=仅Schema Linking索引, demo=命令行示例查询",
    )
    parser.add_argument("--host", default="0.0.0.0", help="Web 服务监听地址")
    parser.add_argument("--port", type=int, default=8084, help="Web 服务端口")
    args = parser.parse_args()

    vanna = build_vanna()

    if args.command == "train":
        train_vanna(vanna)
    elif args.command == "train-schema":
        train_schema_index(vanna)
    elif args.command == "web":
        ensure_trained(vanna)
        run_web_ui(vanna, host=args.host, port=args.port)
    else:
        ensure_trained(vanna)
        example_question = get_demo_example_question()
        print(f"\n查询问题: {example_question}")
        query_database(vanna, example_question)
