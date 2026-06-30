# agentic_search 模块行为规格说明

> 美团运营 Agentic Search 编排方案，用于 `agent/agentic_search.py` 实现与变更对照。  
> 涉及技术栈：qwen-agent、`data/rag/rag_qa.py`、`data/sql/sql_vanna.py`、AGICTO LLM。  
> **本文档描述编排层方案；RAG/SQL 底层能力见 `spec/rag_qa.md`、`spec/sql_vanna.md`。**

---

## 1. 模块定位

| 项目 | 说明 |
| --- | --- |
| 计划源文件 | `agent/agentic_search.py` |
| 工具注册 | `agent/tools.py` → `agentic_search` |
| 助手入口 | `agent/meituan_assistant.py` |
| 业务目标 | 对用户自然语言问题完成 **规划 → 多轮检索/查询 → 评估 → 改写重试 → 跨源汇总** |
| 核心模式 | **SearchOrchestrator 状态机 + 单工具暴露给 qwen-agent** |
| 配置 | `config.toml` → `[agentic_search]` |
| 提示词 | `prompt.yaml` → `agentic_search`（分类/分解/改写） |

### 1.1 核心数据流

```mermaid
flowchart TB
    User[用户问题] --> Assistant[qwen-agent Assistant]
    Assistant --> Tool[agentic_search 工具]
    Tool --> Orch[agentic_search.py]
    Orch --> Plan[意图分类与子问题分解]
    Plan --> RAGLoop[RAG 多轮检索]
    Plan --> SQLLoop[SQL 查询重试]
    RAGLoop --> Merge[证据合并]
    SQLLoop --> Merge
    Merge --> Trace[Search Trace + 上下文]
    Trace --> Assistant
    Assistant --> Answer[最终回答]
```

**模块边界**：编排层不修改向量库与 MySQL；仅调用 `rag_qa.search()` 与 `sql_vanna.query_database()`。

---

## 2. 意图分类与子任务

### 2.1 意图类型

| Intent | 说明 |
| --- | --- |
| `rag` | 报表、类目、流量、SKU、评价等知识库问题 |
| `sql` | 订单号、退款、售后、聚合统计 |
| `mixed` | 同时需要报表与订单库 |

### 2.2 规则信号

| 类型 | 信号 |
| --- | --- |
| SQL | 订单号（15~20 位数字）、退款/售后/聚合等关键词 |
| RAG | 类目/流量/曝光/SKU/销售额/评价等关键词、条码 |
| MIXED | 同时命中 SQL 与 RAG 信号 |

规则无法判定时，可选 LLM 分类（`use_llm_classify=true`）。

### 2.3 子任务分解

| Intent | 行为 |
| --- | --- |
| `rag` | 单 SubTask(RAG) |
| `sql` | 单 SubTask(SQL) |
| `mixed` | LLM 输出 JSON 数组 `[{type, query}]`；失败时 fallback 为 RAG+SQL 各一条 |

---

## 3. RAG 检索循环

### 3.1 单次尝试

调用 `rag_qa.search(query, top_k, retrieve_k, use_bm25, return_trace=True)`。

| 参数 | 默认值 | 重试时 |
| --- | --- | --- |
| `top_k` | 5 | 8 |
| `retrieve_k` | 20 | 30 |
| `use_bm25` | SKU/条码/订单号或 attempt>1 时 true | |

### 3.2 充分性评估

| 条件 | 结果 |
| --- | --- |
| 无直接命中（仅父块） | 不充分 |
| top rerank < `rerank_threshold`（默认 0.35） | 不充分 |
| 否则 | 充分，停止循环 |

### 3.3 停止条件

- 充分性满足，或
- 达到 `max_rag_attempts`（默认 3）

不充分时调用 LLM 改写 query（`rewrite_rag_prompt`），进入下一轮。

---

## 4. SQL 查询循环

### 4.1 执行

调用 `sql_vanna.query_database(vn, question)`。

### 4.2 成功判定

输出不含以下标记且含查询结果表：

- `无法生成有效 SQL`
- `查询无结果`
- `SQL 执行失败`
- `订单库查询失败`

### 4.3 停止条件

- 成功，或
- 达到 `max_sql_attempts`（默认 2）

失败时 LLM 改写问题（可注入 `business_tables` hint）。

---

## 5. 跨源并行与汇总

| 配置 | 行为 |
| --- | --- |
| `parallel_mixed=true` 且子任务 >1 | `ThreadPoolExecutor` 并行执行 |
| 否则 | 顺序执行 |

`merge_evidence()` 按子任务合并上下文，标注 `[知识库]` / `[订单库]` 来源。

---

## 6. Search Trace 输出

工具返回结构：

```
【Agentic Search 过程】
原问题: ...
意图: rag|sql|mixed
子任务数: N | 总耗时: X ms

--- 子任务 [rag_1] rag: ... ---
  RAG 第1轮 | query: ... | top_rerank=... | 直接命中=... | 充分/不足 | Xms

===检索与查询证据===
...

===引用来源===
...
```

WebUI 通过 `TimedAssistant` 在工具调用行展示耗时；Search Trace 在工具返回正文中展示。

推荐问题配置：`prompt.yaml` → `operations_agent.prompt_suggestions`，经 `build_web_chatbot_config()` 传入 WebUI `prompt.suggestions`（界面标签「推荐对话」）。

---

## 7. CLI / WebUI

| 命令 | 说明 |
| --- | --- |
| `python agent/meituan_assistant.py --mode cli` | 命令行，优先 `agentic_search` |
| `python agent/meituan_assistant.py --mode web` | Gradio WebUI |

工具列表：`agentic_search`（主）、`search_native_rag`、`query_operations_db`（调试 fallback）。

---

## 8. 配置项（config.toml）

```toml
[agentic_search]
max_rag_attempts = 3
max_sql_attempts = 2
max_planner_calls = 2
rerank_threshold = 0.35
top_k = 5
retrieve_k = 20
top_k_boost = 8
retrieve_k_boost = 30
parallel_mixed = true
use_llm_classify = true
```

---

## 9. 核心方法清单

| 方法 | 职责 |
| --- | --- |
| `classify_intent(question)` | RAG / SQL / MIXED |
| `decompose_question(question, intent)` | SubTask 列表 |
| `run_rag_subtask(task, rag_qa, cfg)` | RAG 多轮循环 |
| `run_sql_subtask(task, sql_vanna, vn, cfg)` | SQL 重试循环 |
| `evaluate_rag(results, trace, cfg)` | rerank 充分性 |
| `evaluate_sql(output)` | SQL 成功判定 |
| `rewrite_rag_query` / `rewrite_sql_query` | LLM 改写 |
| `merge_evidence(sub_results)` | 上下文合并 |
| `format_search_trace(trace)` | 过程日志格式化 |
| `agentic_search(question)` | 总入口 |

---

## 10. 测试

```bash
python -m pytest tests/test_agentic_search.py -v
```

Mock RAG/SQL 后端，覆盖意图分类、RAG/SQL 评估、分解与端到端编排。

---

## 11. 变更记录

| 日期 | 说明 |
| --- | --- |
| 2026-06-29 | 初版：SearchOrchestrator、agentic_search 工具、config/prompt、单测 |
