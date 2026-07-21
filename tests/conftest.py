# -*- coding: utf-8 -*-
"""rag_qa 测试公共 fixture"""

from __future__ import annotations

import os

# pytest 进程默认关闭 Langfuse，避免单测/集成测调用 LLM 时污染 Langfuse 平台
os.environ.setdefault("OPS_DISABLE_LANGFUSE", "1")

import asyncio
import importlib.util
import os
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = PROJECT_ROOT / "agent"
RAG_QA_PATH = PROJECT_ROOT / "data" / "rag" / "rag_qa.py"
IMPORT_ORDER_PATH = PROJECT_ROOT / "data" / "import_order_data_to_mysql.py"


def _load_module_from_path(module_name: str, path: Path):
    """从文件路径加载非包模块"""
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载模块: {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_rag_qa():
    """从文件路径加载 rag_qa 模块（data 非 Python 包）"""
    return _load_module_from_path("rag_qa", RAG_QA_PATH)


def _load_import_order_module():
    """从文件路径加载订单导入模块"""
    data_dir = str(PROJECT_ROOT / "data")
    if data_dir not in sys.path:
        sys.path.insert(0, data_dir)
    return _load_module_from_path("import_order_data_to_mysql", IMPORT_ORDER_PATH)


def _ensure_agent_dir() -> None:
    agent_dir = str(AGENT_DIR)
    if agent_dir not in sys.path:
        sys.path.insert(0, agent_dir)


def _warmup_agent_backends() -> None:
    """预加载 embedding / rerank / SQL 后端，避免每个用例冷启动"""
    _ensure_agent_dir()
    from tools import warmup_backends

    warmup_backends(include_rerank=True, warmup_sql=True)


@pytest.fixture(scope="session", autouse=True)
def integration_backend_warmup(request: pytest.FixtureRequest) -> None:
    """续跑批量 pytest 会话启动时预加载后端（同进程内后续用例复用）"""
    if os.environ.get("INTEGRATION_RESUME_TRACK") != "1":
        return
    has_integration = any(
        item.get_closest_marker("integration") is not None
        for item in request.session.items
    )
    if has_integration:
        _warmup_agent_backends()


@pytest.fixture(scope="session")
def agent_integration_bot() -> Any:
    """Agent 集成测试共享 nanobot（会话级单例）"""
    _warmup_agent_backends()
    _ensure_agent_dir()
    from meituan_assistant import create_nanobot

    bot = create_nanobot()
    yield bot
    asyncio.run(bot.aclose())


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """续跑模式下逐条回写 integration_progress.json"""
    if report.when != "call":
        return
    if os.environ.get("INTEGRATION_RESUME_TRACK") != "1":
        return
    from agent_integration_helpers import record_integration_test_result

    if report.passed:
        record_integration_test_result(report.nodeid, "passed")
    elif report.failed:
        tail = str(getattr(report, "longrepr", "") or "")[-4000:]
        record_integration_test_result(report.nodeid, "failed", output_tail=tail)


@pytest.fixture(scope="session")
def rag_qa():
    """会话级 rag_qa 模块"""
    return _load_rag_qa()


@pytest.fixture(scope="session")
def import_order_module():
    """会话级订单导入模块"""
    return _load_import_order_module()


@pytest.fixture(scope="session")
def mysql_conn(import_order_module):
    """MySQL 连接；不可用则 skip"""
    import pymysql

    config = import_order_module.get_mysql_config()
    try:
        conn = pymysql.connect(
            host=config["host"],
            port=config["port"],
            user=config["user"],
            password=config["password"],
            database=config["database"],
            connect_timeout=3,
            init_command="SET NAMES utf8mb4 COLLATE utf8mb4_unicode_ci",
        )
    except pymysql.Error as exc:
        pytest.skip(f"MySQL 不可用: {exc}")
    yield conn
    conn.close()


@pytest.fixture(autouse=True)
def reset_rag_qa_caches(rag_qa):
    """每个用例前清空配置与持久化缓存（保留 embedding/rerank 单例，避免 Windows 下重复加载崩溃）"""
    rag_qa._config_cache = None
    rag_qa._config_mtime = 0.0
    rag_qa._prompts_cache = None
    rag_qa._prompts_mtime = 0.0
    rag_qa._persistence_cache = None
    yield


@pytest.fixture
def store_config() -> dict[str, str]:
    return {
        "store_name": "鲸条甄选超市（大居店）",
        "store_id": "29800447",
        "store_city": "上海",
    }


@pytest.fixture
def rag_project_root(rag_qa, tmp_path: Path, monkeypatch):
    """将 rag_qa.PROJECT_ROOT 指向临时目录，使相对路径与 spec 一致"""
    monkeypatch.setattr(rag_qa, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(rag_qa, "CONFIG_TOML_PATH", PROJECT_ROOT / "config" / "config.toml")
    monkeypatch.setattr(rag_qa, "PROMPT_YAML_PATH", PROJECT_ROOT / "config" / "prompt.yaml")
    return tmp_path


@pytest.fixture
def sample_csv(tmp_path: Path, rag_project_root: Path, store_config: dict[str, str]) -> Path:
    """最小 CSV 切片样例"""
    rel_dir = tmp_path / "美团" / "商品数据" / "商品销售"
    rel_dir.mkdir(parents=True)
    fp = rel_dir / "20260401-20260430-test.csv"
    fp.write_text(
        "商品名称,销量,实际销售额（元）\n"
        "测试商品A,2,39.79\n"
        "测试商品B,1,10.00\n"
        "\n",
        encoding="utf-8",
    )
    return fp


@pytest.fixture
def sample_md(tmp_path: Path, rag_project_root: Path) -> Path:
    """层次 MD 切片样例（含父块关系）"""
    rel_dir = tmp_path / "美团" / "商品数据" / "商品分类销售"
    rel_dir.mkdir(parents=True)
    fp = rel_dir / "20260401-20260430-test.md"
    fp.write_text(
        "> 门店：鲸条甄选超市（大居店）\n\n"
        "# 一级类目：文具办公\n\n"
        "一级汇总说明\n\n"
        "## 二级类目：胶带胶水\n\n"
        "| 指标 | 值 |\n|------|-----|\n| 原价销售额（元） | 459.46 |\n\n"
        "## 二级类目：空白页\n\n",
        encoding="utf-8",
    )
    return fp


@pytest.fixture
def sample_scan_root(tmp_path: Path, rag_project_root: Path, sample_csv: Path, sample_md: Path) -> Path:
    """含 CSV/MD 及应排除目录的扫描根"""
    order_dir = tmp_path / "美团" / "订单数据"
    order_dir.mkdir(parents=True)
    (order_dir / "secret.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (tmp_path / "美团" / "ignore.txt").write_text("skip", encoding="utf-8")
    return tmp_path


def make_chunk_record(
    rag_qa,
    *,
    chunk_id: str,
    source_file: str,
    text: str,
    file_type: str = "csv",
    row_number: int | None = 2,
    heading_path: str | None = None,
    parent_chunk_id: str | None = None,
    store_id: str = "29800447",
) -> Any:
    """构造 ChunkRecord 测试数据"""
    return rag_qa.ChunkRecord(
        chunk_id=chunk_id,
        source_file=source_file,
        file_type=file_type,
        row_number=row_number,
        heading_path=heading_path,
        data_category="商品",
        date_range="20260401-20260430",
        text=text,
        file_mtime=1.0,
        parent_chunk_id=parent_chunk_id,
        store_name="鲸条甄选超市（大居店）",
        store_id=store_id,
        store_city="上海",
    )


@pytest.fixture
def mini_persistence(rag_qa, tmp_path: Path):
    """构建 3 条 chunk 的内存索引，供检索单测使用"""
    texts = [
        "29800447 流量 曝光人数 1000 门店流量",
        "29800447 商品 胶带胶水 销售额 459.46",
        "99999999 其他门店 流量 数据",
    ]
    chunks = [
        make_chunk_record(
            rag_qa,
            chunk_id="cid_flow",
            source_file="美团/流量数据/门店流量明细/a.csv",
            text=texts[0],
            file_type="csv",
            row_number=2,
            store_id="29800447",
        ),
        make_chunk_record(
            rag_qa,
            chunk_id="cid_glue",
            source_file="美团/商品数据/商品分类销售/a.md",
            text=texts[1],
            file_type="md",
            row_number=None,
            heading_path="一级类目:文具办公 > 二级类目:胶带胶水",
            parent_chunk_id="cid_parent",
            store_id="29800447",
        ),
        make_chunk_record(
            rag_qa,
            chunk_id="cid_other",
            source_file="美团/流量数据/other.csv",
            text=texts[2],
            file_type="csv",
            row_number=2,
            store_id="99999999",
        ),
    ]
    parent = make_chunk_record(
        rag_qa,
        chunk_id="cid_parent",
        source_file="美团/商品数据/商品分类销售/a.md",
        text="一级类目 文具办公 汇总",
        file_type="md",
        row_number=None,
        heading_path="一级类目:文具办公",
        parent_chunk_id=None,
        store_id="29800447",
    )
    chunks.insert(1, parent)

    vectors = np.eye(1024, dtype=np.float32)[: len(chunks)]
    vectors[0] = vectors[0] / np.linalg.norm(vectors[0])
    vectors[1] = vectors[1] / np.linalg.norm(vectors[1])
    vectors[2] = vectors[2] / np.linalg.norm(vectors[2])
    vectors[3] = vectors[3] / np.linalg.norm(vectors[3])

    metadata, page_info = rag_qa._build_metadata_and_page_info(chunks)
    bm25_data = rag_qa.build_bm25_index(chunks)
    stores = rag_qa.build_stores_summary(chunks)
    index = rag_qa.build_faiss_index(vectors)

    base = tmp_path / "faiss_index"
    base.mkdir(parents=True)
    paths = {
        "base": base,
        "index": base / "index.faiss",
        "metadata": base / "metadata.pkl",
        "page_info": base / "page_info.pkl",
        "bm25": base / "bm25_index.pkl",
        "stores": base / "stores.pkl",
        "build_meta": base / "build_meta.json",
    }
    rag_qa.save_persistence(index, metadata, page_info, bm25_data, stores, paths)
    rag_qa._persistence_cache = None
    return rag_qa.load_persistence(paths)
