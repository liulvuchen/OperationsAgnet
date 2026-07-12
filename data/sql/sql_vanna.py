# -*- coding: utf-8 -*-
"""使用 Vanna + LanceDB + AGICTO 对 operationsdb 进行自然语言 SQL 查询"""

import atexit
import hashlib
import json
import os
import re
import sys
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
from sentence_transformers import SentenceTransformer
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
from harness.verify.sql_vanna import assert_readonly_sql  # noqa: E402
LANCEDB_PATH = Path(__file__).resolve().parent / "lancedb_data"
CONFIG_TOML_PATH = PROJECT_ROOT / "config.toml"
PROMPT_YAML_PATH = PROJECT_ROOT / "prompt.yaml"
LANGUAGE_YAML_PATH = PROJECT_ROOT / "language.yaml"

# Vanna 召回参数（Prompt 侧仅使用 SQL 样例 few-shot，不再注入完整 DDL/文档）
N_RESULTS_DDL = 2
N_RESULTS_DOCUMENTATION = 5
N_RESULTS_SQL = 2
MAX_SQL_FEW_SHOT = 2

# LLM 配置（AGICTO 接口）
LLM_MODEL = "qwen3.7-plus"
LLM_TEMPERATURE = 0.2
EMBEDDING_MODEL_DEFAULT = r"D:\dev\models\BAAI\bge-m3"
EMBEDDING_DIM = 1024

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
    """SQL Prompt 紧凑表结构，替代完整 DDL"""
    return load_prompts().get("sql_prompt_schema", "").strip() or get_table_documentation()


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


def get_sample_sql_pairs() -> list[tuple[str, str]]:
    """历史 SQL 样例，用于向量库训练与 few-shot 召回"""
    pairs = []
    for item in load_config()["sample_sql_pairs"]:
        pairs.append((item["question"], item["sql"].strip()))
    return pairs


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

        model_name = config.get("embedding_model", get_embedding_model())
        self.embedding_model = SentenceTransformer(model_name)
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
        # bge-m3 推荐对向量做 L2 归一化，便于余弦相似度检索
        embedding = self.embedding_model.encode(data, normalize_embeddings=True)
        return embedding.tolist()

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
        question_sql_json = json.dumps(
            {"question": question, "sql": sql},
            ensure_ascii=False,
        )
        record_id = deterministic_uuid(question_sql_json) + "-sql"
        self._upsert_record(
            "sql",
            {
                "id": record_id,
                "text": question_sql_json,
                "vector": self.generate_embedding(question_sql_json),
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
        rows = self._search_table("sql", question, self.n_results_sql)
        documents = self._extract_text_rows(rows)
        parsed = []
        for doc in documents:
            try:
                parsed.append(json.loads(doc))
            except json.JSONDecodeError:
                parsed.append(doc)
        return parsed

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

        model = kwargs.get("model", self.config.get("model", LLM_MODEL))
        print(f"正在调用 LLM，模型: {model}")
        messages = compress_messages(list(prompt), profile)
        response = self.client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=self.temperature,
        )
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
        """紧凑 Prompt：系统规则 + 表字段说明 + 少量 few-shot，不注入完整 DDL"""
        if initial_prompt is None:
            initial_prompt = build_sql_system_prompt(compact=True)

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
        for example in question_sql_list:
            if len(seen_questions) >= MAX_SQL_FEW_SHOT:
                break
            if example is None or "question" not in example or "sql" not in example:
                continue
            q = example["question"]
            if q in seen_questions:
                continue
            seen_questions.add(q)
            message_log.append(self.user_message(q))
            message_log.append(self.assistant_message(example["sql"]))

        message_log.append(self.user_message(question))

        approx_tokens = self.str_to_approx_token_count(
            "\n".join(
                m.get("content", "") if isinstance(m, dict) else str(m)
                for m in message_log
            )
        )
        print(f"SQL Prompt 约 {approx_tokens} tokens（紧凑模式，未含完整 DDL）")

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
    conn = pymysql.connect(
        host=host,
        port=port,
        user=user,
        password=password,
        database=dbname,
        cursorclass=pymysql.cursors.DictCursor,
        **kwargs,
    )
    vn._mysql_conn = conn

    def run_sql_mysql(sql: str) -> pd.DataFrame | None:
        try:
            assert_readonly_sql(sql)
            conn.ping(reconnect=True)
            with conn.cursor() as cs:
                cs.execute(sql)
                results = cs.fetchall()
                return pd.DataFrame(
                    results, columns=[desc[0] for desc in cs.description]
                )
        except pymysql.Error as e:
            conn.rollback()
            raise ValidationError(e) from e

    def close_mysql() -> None:
        if conn.open:
            conn.close()

    vn.dialect = "MySQL"
    vn.run_sql_is_set = True
    vn.run_sql = run_sql_mysql
    vn._mysql_close = close_mysql


def build_agicto_client() -> OpenAI:
    """创建 AGICTO OpenAI 客户端，参考 DEV_AGI进行LLM请求.py"""
    api_key, base_url = require_agicto_credentials()
    return OpenAI(api_key=api_key, base_url=base_url, timeout=120.0)


def build_vanna() -> MyVanna:
    """初始化 Vanna 实例并连接数据库"""
    config = {
        "path": str(LANCEDB_PATH),
        "model": LLM_MODEL,
        "temperature": LLM_TEMPERATURE,
        "dialect": "MySQL",
        "initial_prompt": build_sql_system_prompt(),
        "n_results_ddl": N_RESULTS_DDL,
        "n_results_documentation": N_RESULTS_DOCUMENTATION,
        "n_results_sql": N_RESULTS_SQL,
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
    """判断训练数据是否与当前业务表白名单不一致"""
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

    return False


def train_vanna(vn: MyVanna) -> None:
    """训练 Vanna：同步业务表 DDL、业务文档与 SQL 样例"""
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
    for question, sql in get_sample_sql_pairs():
        vn.add_question_sql(question, sql)

    training_data = vn.get_training_data()
    print(f"训练完成，共 {len(training_data)} 条训练数据")
    print(training_data[["training_data_type", "content"]].head(10))


def ensure_trained(vn: MyVanna) -> None:
    """向量库无数据或与业务表不一致时自动重新训练"""
    if is_training_stale(vn):
        print("训练数据缺失或已过期，开始自动训练...")
        train_vanna(vn)
    else:
        training_data = vn.get_training_data()
        print(f"已加载 {len(training_data)} 条训练数据")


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


def query_database(vn: MyVanna, question: str) -> str:
    """
    使用 Vanna 原生 RAG + SQL 查询数据库

    Args:
        question: 用户的查询问题

    Returns:
        SQL 与查询结果（Markdown 表格）
    """
    allow_data = get_allow_llm_to_see_data()
    try:
        print(f"正在通过 Vanna 调用 LLM（{LLM_MODEL}）生成 SQL...")
        sql = vn.generate_sql(question=question, allow_llm_to_see_data=allow_data)
    except Exception as exc:
        msg = f"订单库查询失败: {exc}"
        print(msg)
        return msg

    if not vn.is_sql_valid(sql):
        msg = f"无法生成有效 SQL，请检查问题描述是否完整。\nLLM 回复:\n{sql}"
        print(msg)
        return msg

    print(f"生成的 SQL:\n{sql}")
    try:
        df = vn.run_sql(sql)
    except Exception as exc:
        msg = f"SQL 执行失败: {exc}\n执行的 SQL:\n{sql}"
        print(msg)
        return msg

    if df is None or df.empty:
        msg = f"查询无结果。\n执行的 SQL:\n{sql}"
        print(msg)
        return msg

    try:
        table = df.to_markdown(index=False)
    except Exception:
        table = df.to_string(index=False)

    output = f"执行的 SQL:\n{sql}\n\n查询结果:\n{table}"
    print(f"查询结果:\n{table}")
    return output


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Vanna + LanceDB SQL 智能体")
    parser.add_argument(
        "command",
        nargs="?",
        default="web",
        choices=["web", "train", "demo"],
        help="web=启动Web界面(默认), train=训练向量库, demo=命令行示例查询",
    )
    parser.add_argument("--host", default="0.0.0.0", help="Web 服务监听地址")
    parser.add_argument("--port", type=int, default=8084, help="Web 服务端口")
    args = parser.parse_args()

    vanna = build_vanna()

    if args.command == "train":
        train_vanna(vanna)
    elif args.command == "web":
        ensure_trained(vanna)
        run_web_ui(vanna, host=args.host, port=args.port)
    else:
        ensure_trained(vanna)
        example_question = get_demo_example_question()
        print(f"\n查询问题: {example_question}")
        query_database(vanna, example_question)
