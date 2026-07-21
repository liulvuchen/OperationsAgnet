# AGENTS.md

美团外卖运营 AI 助手路标。行为规格见 `spec/`，配置见 `config/config.toml`，提示词见 `config/prompt.yaml`，意图规则见 `config/intent_rules.yaml`。

## 定位

面向美团报表与订单数据的 RAG 问答、MySQL 自然语言 SQL、Agentic Search 跨源检索与统一对话（CLI / Gradio / 钉钉 Gateway）。默认门店：鲸条甄选超市（大居店），ID `29800447`，上海。

## 入口与编排

| 路标 | 路径 |
|------|------|
| 主入口 | `agent/meituan_assistant.py`（`--mode cli` \| `web` \| `gateway`） |
| nanobot / SOUL / prompt_runtime | `agent/nanobot_config.py`、`agent/prompt_runtime.py`、`agent/nanobot_workspace/SOUL.md` |
| 业务工具 | `agent/tools.py` → `agentic_search`、`search_native_rag`、`query_operations_db` |

## 核心模块

| 能力 | 实现 | 规格 |
|------|------|------|
| 意图识别漏斗（L0 Guard + L1～L3） | `agent/intent_rules.py`、`agent/prompt_guard.py`、`agent/tools.py`；规则 `config/intent_rules.yaml` | `spec/意图识别框架.md` |
| Agentic Search | `agent/agentic_search.py` | `spec/agentic_search.md` |
| COT 协议 | `config/prompt.yaml`（`operations_agent.cot_protocol`、`agentic_search.rewrite_structured_*`） | `spec/cot_protocol.md` |
| RAG | `data/rag/rag_qa.py` | `spec/rag_qa.md` |
| Text-to-SQL | `data/sql/sql_vanna.py` | `spec/sql_vanna.md` |

## 数据层

| 路标 | 路径 |
|------|------|
| 原始报表 | `美团/`（RAG 用，排除 `订单数据/`） |
| 订单 CSV | `美团/订单数据/` → `data/import_order_data_to_mysql.py` → MySQL |
| 清洗 | `data/read_*.py`；规格 `spec/data_cleaning.md`、`spec/数据.md` |
| 同步 | `data/data_sync.py`（content_hash/row_hash、sync_state、manifest）；入口 `data/run_data_cleaning.py --sync` / `--apply` |
| RAG 索引 | `data/rag/faiss_index/`、`data/rag/lancedb_data/` |
| SQL 向量库 | `data/sql/lancedb_data/`（与 RAG 独立） |

MySQL 表：`order_product_item`、`order_after_sales`、`order_problem`、`data_import_log`（`config/config.toml` → `business_tables`）。

## 配置与钉钉

- `config/config.toml`：`[rag_qa]`、`[vanna_sql]`、`[agentic_search]`、`[nanobot_agent]`、`[nanobot_agent.dingtalk]`
- `config/prompt.yaml` / `language.yaml`；意图规则 `config/intent_rules.yaml`；开发备忘 `prompt.md`
- 钉钉：`group_user_isolation` 群聊按人隔离；`DINGTALK_CLIENT_SECRET` 优先；**单实例** gateway（`gateway_port` 默认 18790）

## 测试与启动

- Harness：`python harness/run.py --all`（改代码/导入后建议；**启动 Web/Gateway 不强制**）。全局规格 [`spec/harness_system.md`](spec/harness_system.md)；场景与命令见 [`README.md`](README.md#harness-质量门禁) 与各 `spec/*.md` §Harness 门禁
- 单元：`pytest -m "not integration"`
- RAG 集成：`tests/test_rag_qa_integration.py`；6 月导入回归：`tests/test_june_data_integration.py`
- LangGraph：`tests/test_langgraph_search_*.py`；标记 `integration`、`langgraph`
- Web：`python agent/meituan_assistant.py --mode web --no-rerank-warmup --skip-sql-warmup`（默认 `http://127.0.0.1:7860`）
- Gateway：同上 `--mode gateway`；健康检查 `http://127.0.0.1:18790/health`

## 外部依赖

LLM：AGICTO（`DEV_AGI_API_KEY`、`DEV_AGI_URL`）。MySQL：`MYSQL_*` → `operationsdb`。本地模型：`bge-m3`、`bge-reranker-base`（`config/config.toml`）。
