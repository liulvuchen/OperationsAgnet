# AGENTS.md

美团外卖运营 AI 助手路标。行为规格见 `spec/`，配置见 `config.toml`，提示词见 `prompt.yaml`。

## 定位

面向美团报表与订单数据的 RAG 问答、MySQL 自然语言 SQL、Agentic Search 跨源检索与统一对话（CLI / Gradio / 钉钉 Gateway）。默认门店：鲸条甄选超市（大居店），ID `29800447`，上海。

## 入口与编排

| 路标 | 路径 |
|------|------|
| 主入口（CLI / Gradio / Gateway） | `agent/meituan_assistant.py` |
| nanobot 配置与 SOUL 生成 | `agent/nanobot_config.py` |
| 工作区 / 系统提示 | `agent/nanobot_workspace/`（`SOUL.md`） |
| 业务工具 | `agent/tools.py` → `agentic_search`、`search_native_rag`、`query_operations_db` |

运行模式：`--mode cli` | `web` | `gateway`（钉钉 Stream，端口见 `config.toml` → `gateway_port`）。

## 核心模块

| 能力 | 实现 | 规格 |
|------|------|------|
| Agentic Search（LangGraph） | `agent/agentic_search.py` | `spec/agentic_search.md` |
| COT 推理协议（二 + 三） | `prompt.yaml` → `operations_agent.cot_protocol`、`agentic_search.rewrite_structured_*` | `spec/cot_protocol.md` |
| RAG 知识库 | `data/rag/rag_qa.py` | `spec/rag_qa.md` |
| 订单库 Text-to-SQL | `data/sql/sql_vanna.py` | `spec/sql_vanna.md` |

## 数据层

| 路标 | 路径 |
|------|------|
| 原始报表 | `美团/`（本地，通常不入库） |
| 清洗脚本 | `data/read_*.py` |
| 清洗规格 | `spec/data_cleaning.md`、`spec/数据.md` |
| 订单导入 | `data/import_order_data_to_mysql.py` |
| RAG 索引 | `data/rag/faiss_index/`、`lancedb_data/` |
| SQL 向量库 | `data/sql/lancedb_data/` |

业务表见 `config.toml`：`order_product_item`、`order_after_sales`、`order_problem`、`data_import_log`。

## 配置

- `config.toml`：`[rag_qa]`、`[vanna_sql]`、`[agentic_search]`、`[nanobot_agent]`、`[nanobot_agent.dingtalk]`
- `prompt.yaml`：LLM 提示词（含 `operations_agent.cot_protocol`、钉钉忙时/引用文案）
- `language.yaml`：Vanna Web 文案
- `prompt.md`：开发任务备忘

## 钉钉 Gateway 要点

- 配置：`config.toml` → `[nanobot_agent.dingtalk]`（`group_user_isolation` 群聊按成员隔离）
- 凭证：`client_secret` 优先环境变量 `DINGTALK_CLIENT_SECRET`
- 行为 patch：`meituan_assistant.py`（忙时锁、引用回复）；`tools.py`（ETA、`format_dingtalk_group_quote_reply`）
- 仅保留**单实例** gateway，避免多进程争抢 Stream

## 外部依赖

- LLM：AGICTO（`DEV_AGI_API_KEY`、`DEV_AGI_URL`，参考 `at/DEV_AGI进行LLM请求.py`）
- MySQL：`operationsdb`（`MYSQL_*`）
- 本地模型：`bge-m3`、`bge-reranker-base`（路径在 `config.toml`）

## 测试与启动

- 测试：`tests/`；标记 `integration`、`langgraph`；LangGraph 套件 `test_langgraph_search_*.py`；集成用例 `tests/langgraph_search_integration_cases.py`
- 启动 Web：`python agent/meituan_assistant.py --mode web --no-rerank-warmup --skip-sql-warmup`
- 启动钉钉 Gateway：`python agent/meituan_assistant.py --mode gateway --no-rerank-warmup --skip-sql-warmup`
- 默认 Web：`http://127.0.0.1:7860`；Gateway 健康检查：`http://127.0.0.1:18790/health`
