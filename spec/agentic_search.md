# agentic_search -- 规格文档 (Specification)

> 本文档是项目的「一等公民」。所有实现代码都是本规格的可执行表达。  
> 修改本文档时必须同步更新 [`agent/agentic_search.py`](../agent/agentic_search.py)、[`prompt.yaml`](../prompt.yaml) 与测试。

## 功能目标

对用户自然语言问题完成 **结构化改写 → 意图校验 → 双引擎检索（RAG + SQL）→ 评估重试 → 跨源融合**，返回证据与 Trace 供主 Agent Step 7～8 成文。

| 项目 | 说明 |
| --- | --- |
| 源文件 | [`agent/agentic_search.py`](../agent/agentic_search.py) |
| 工具注册 | [`agent/tools.py`](../agent/tools.py) → `agentic_search` |
| 核心模式 | **LangGraph 状态图 + 结构化双轨改写（rag_query / sql_query）** |
| 配置 | [`config.toml`](../config.toml) → `[agentic_search]` |
| COT 规格 | [`spec/cot_protocol.md`](cot_protocol.md) §3 |

**模块边界**：编排层不修改向量库与 MySQL；仅调用 `rag_qa.search()` 与 `sql_vanna.query_database()`。

## 系统架构

```
用户问题（经主 Agent 转发）
      |
      v
  preprocess
      |
      v
  structured_rewrite（COT C1～C6 --> JSON）
      |
      v
  confirm_intent --> normalize_rewrite --> build_subtasks
      |
      v
  execute（RAG / SQL 并行子任务）
      |
      v
  finalize（证据融合 + Search Trace）
      |
      v
  返回主 Agent（Step 7～8 成文）
```

---

## 1. 与主 Agent 协作

主 Agent 在调用本工具前完成 **Step 1～6**（听懂问题、定时间、决定调 `agentic_search`）；工具内完成 **C1～C6** 结构化改写与双引擎检索；主 Agent 收到证据后执行 **Step 7～8** 输出温暖事务风正文。

端到端流程图与终稿全文见 **`spec/cot_protocol.md` §1**。

---

## 2. 结构化双轨改写（rewrite_decide）

漏斗 L1/L2/L3 之后，LangGraph 节点 `structured_rewrite` **始终**调用 `rewrite_decide`（单次 `qwen3.5-35b-a3b` / `agentic_llm_model`）：同一次响应同时给出「是否需要改写」置信度与双轨问句。**不读取多轮原始聊天历史**（上下文已由漏斗 L2 处理为 `enriched_question`）。

| 条件 | 行为 |
| --- | --- |
| `confidence > rewrite_decide_confidence_threshold`（默认 90） | `rewrite_decide:use_original`：采用当前/漏斗问句（类别命中时仍用规则双句） |
| `confidence ≤ 阈值` | `rewrite_decide:use_rewrite`：采用**同响应**中的 `rag_query` / `sql_query` |
| 漏斗 `skip_as_rewrite` | **不再跳过**本节点 LLM（兼容字段仍可写入 hint，AS 忽略） |

配置：`[agentic_search] rewrite_decide_enabled=true`，`rewrite_decide_confidence_threshold=90`。

LLM 约束（与 SQL 路径对齐）：`rewrite_max_tokens=512`、`rewrite_enable_thinking=false`，由 `call_llm(profile=agentic_rewrite)` 经 `max_tokens` + `extra_body.enable_thinking` 下发，避免 Qwen 思考链把 completion 拉到数千 token。

### 2.0 normalize 后处理（方案三）

节点 `normalize_rewrite` 在 `confirm_intent` 之后执行，补全空 `rag_query` / `sql_query` 并写入可追溯 notes：

| 原因码 | 含义 |
| --- | --- |
| `rag_query_autofill:from_entities_sku` | 从 entities.sku 补 RAG query |
| `rag_query_autofill:from_keywords` | 从 keywords 拼接 |
| `rag_query_autofill:from_colloquial_split` | 口语 mixed 分句补全 |
| `rag_query_autofill:from_raw_question` | 弱 autofill，SQS 降分 |
| `sql_query_autofill:from_order_no_context` | 订单号联查补 SQL query |
| `sql_query_autofill:from_colloquial_split` | 口语 mixed SQL 侧 |
| `rag_query_autofill:data_category:{cat}` | 按 data_category 生成分离 RAG 句（含路径提示） |
| `rag_query_autofill:data_domain:{domain}` | 双句改写时同步记录领域 |
| `rag_query_augment:data_category:{cat}` | 已有 rag_query 时追加类别路径提示 |
| `rag_query_augment:data_domain:{domain}` | 已有 rag_query 时追加领域路径提示（优先于类别） |
| `sql_query_autofill:data_category:{cat}` | 按 data_category 补订单库对照 SQL 句 |
| `time_range_autofill:from_question` | 从原问解析并写入 `time_range`（仅日补当年当月，仅月补当年） |
| `rag_query_augment:time_range` | 缺年/月时才注入中文时间 + 紧凑 `YYYYMMDD-YYYYMMDD`；已有具体年月日则跳过 |
| `intent_override:order_no_primary` | 订单号主诉求 → sql |
| `intent_override:colloquial_mixed` | 口语双问 → mixed |
| `intent_override:data_category_mixed:{cat}` | 商品/服务/交易/流量信号 → 固定 mixed（禁止 rule_wins 吞掉 RAG） |
| `funnel_data_category_mixed:{cat}` | 漏斗层已标类别 MIXED（Trace） |
| `category_aggregate_disable_bm25` | 类目汇总意图：RAG 子任务关闭 BM25 |
| `data_domain:商品分类销售` | 类目汇总强制领域 |
| `rag_query_sanitize:category_aggregate_domain` | 将误写的「商品销售」路径纠正为「商品分类销售」 |

配置：`config.toml` → `normalize_rewrite = true`

### 2.0.1 类目汇总 → 商品分类销售（方案一）

一级/二级/任意层级**类目销售汇总**问句（非 SKU/条码主诉求）：

| 项 | 行为 |
| --- | --- |
| 判定 | `intent_rules.is_category_sales_aggregate`（`category_sales_aggregate_markers` / 类目+指标 / 领域=商品分类销售） |
| 领域 | `resolve_rag_data_domain` → 强制 `商品分类销售`（配置 `category_aggregate_force_domain`） |
| 路径提示 | `build_category_dual_queries` 写入「商品数据 商品分类销售」，纠正误带的「商品销售」 |
| BM25 | SubTask.`disable_bm25=true`（配置 `category_aggregate_disable_bm25`）；重试轮次也不开 BM25 |
| 目的 | 避免商品热销 CSV 在 BM25+Rerank 翻盘，挤掉分类热销榜 MD |

配置：`[agentic_search] category_aggregate_force_domain=true`，`category_aggregate_disable_bm25=true`。

### 2.1 RewriteDecide / StructuredRewrite 契约

LLM 通过 `rewrite_decide_prompt`（兼容旧键 `rewrite_structured_prompt`）输出 JSON。改写前须完成**内部 COT（C0～C6，中文，不输出）**，再仅输出 JSON；用户消息模板见 `rewrite_decide_user_template`。完整终稿见 **`spec/cot_protocol.md` §3**。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `need_rewrite` | bool | 是否建议改写 |
| `confidence` | 0～100 | 「当前问句不必改写、可直接检索」的置信度 |
| `reason` | string | 判定简要理由 |
| `intent_hint` | rag / sql / mixed | LLM 建议意图 |
| `rag_query` | string | 知识库检索问句 |
| `sql_query` | string | 订单库自然语言问句 |
| `keywords` | string[] | SKU/条码等，触发 BM25 |
| `time_range` | {start, end} | ISO 日期，可选 |
| `entities` | {order_no, sku, barcode} | 精确实体 |
| `cot_summary` | string | 中文 1～2 句：intent 选择与 rag/sql 拆分理由（Trace） |
| `answer_hints` | object | 可选；`must_have_evidence`、`risk_notes` 字符串数组 |

**内部 COT 步骤（阶段 A）**：

| 步骤 | 内容 |
| --- | --- |
| C0 | 当前问句是否已足够清晰可直接检索（→ confidence） |
| C1 | 用户真正要的指标/实体（口语归一） |
| C2 | 数据来源：rag / sql / mixed |
| C3 | 时间落 ISO；`{current_year}` / `{current_date}` 占位 |
| C4 | 硬实体：order_no / sku / barcode / 类目 |
| C5 | 口径歧义与 rag_query/sql_query 写法 |
| C6 | 信息不足时的保守查询与风险点 |

解析入口：`parse_rewrite_decide` → `apply_rewrite_decide_threshold`；兼容 `parse_structured_rewrite(text, raw_question)` → `StructuredRewrite`（含 `AnswerHints`）或 `FallbackRewrite`。

Trace notes：`rewrite_decide:confidence=N`、`rewrite_decide:use_original` / `rewrite_decide:use_rewrite`。

JSON 非法时 **FallbackRewrite**：`rewritten_query = raw_question`，trace 标记 `fallback: true`。

### 2.2 意图校验（confirm_intent）

| 步骤 | 行为 |
| --- | --- |
| 规则层 | `classify_intent_rules()`：订单号 / data_category / SQL 关键词 vs RAG 关键词 |
| data_category | 漏斗原问或当前问句命中 `data_category_markers` → **强制 MIXED**，notes=`intent_override:data_category_mixed:{cat}` |
| 仲裁 | 规则可判定时 **规则优先**；与 `intent_hint` 冲突时 trace 记录 `intent_override: rule_wins`（**data_category 除外**，不得被 rule_wins 改成纯 sql） |
| 规则无法判定 | 采用 `intent_hint` |

### 2.3 子任务构建（build_subtasks_from_structured）

| final_intent | 行为 |
| --- | --- |
| `rag` | 单 SubTask(RAG)，query=`rag_query`；忽略 sql_query |
| `sql` | 单 SubTask(SQL)，query=`sql_query` |
| `mixed` | RAG + SQL 各一条，**不再调用 decompose LLM** |

`SubTask` 可带 `data_category`（商品/服务/交易/流量）与 `data_domain`（门店流量明细/流量渠道明细/门店成交明细/…）；RAG 子任务调用 `rag_qa.search(..., data_category=…, data_domain=…)` 按元数据过滤召回。

缺失 query 时写入 trace 备注 `rag_query_missing` / `sql_query_missing`，并用原问题兜底。

`structured_rewrite=false` 且 `langgraph_enabled=false` 时回退 legacy：`decompose_question()`。

### 2.4 data_category / data_domain 强制双轨（落地方案）

目标：报表类问句（成交/流量/评价/类目等）即使主 Agent 把 `agentic_search.question` 改写成订单量口径，仍能并行查向量库对应类别与领域。

| 环节 | 行为 |
| --- | --- |
| 类别源问句 | `_category_source_question()`：优先本轮漏斗 `enriched_question` |
| classify | 命中类别 → `Intent.MIXED`（先于 order_agg / 纯 SQL 信号） |
| normalize | `build_category_dual_queries` 保证 rag/sql **口径分离**；优先 `data_domain_rag_hints`，否则 `data_category_rag_hints` |
| build_subtasks | RAG SubTask 携带 `data_category` + `data_domain` |
| 执行 | `rag_qa.search(..., data_category=cat, data_domain=domain, time_start/time_end)`；分类/领域+时间时先 `category∩domain∩time` 子集内检索（默认不回退仅类别）；Langfuse 下可见 `rag_search` 及阶段子 span |

词表与冲突序见 [`spec/意图识别框架.md`](意图识别框架.md) §2.1；配置 `config/intent_rules.yaml`。

主 Agent 约束（`config/prompt.yaml` / SOUL）：工具入参须尽量原样传递用户问题（仅可补全年份）；禁止把「成交/类目/流量/评价」改写成「订单量/交易额」。

**时间契约**：`normalize_rewrite` 从原问解析 `time_range`（仅日→当年当月，仅月→当年）；**仅当缺年/月需补默认时**才向 `rag_query` 注入时间 token；已有具体年月日则只填 `time_range` 供检索。`SubTask` 携带 `time_start`/`time_end` 传入检索；RAG 侧在分类/领域命中后于 **分类∩领域∩时间子集** 内召回（见 `spec/rag_qa.md`）。

---

## 3. RAG 检索循环

### 3.1 单次尝试

调用 `rag_qa.search(rag_query, top_k, retrieve_k, use_bm25, return_trace=True, data_category=task.data_category or None, data_domain=task.data_domain or None)`。

| 参数 | 默认值 | 重试时 |
| --- | --- | --- |
| `top_k` | 5 | 8 |
| `retrieve_k` | 20 | 30 |
| `use_bm25` | keywords/entities/SKU/条码/订单号或 attempt>1 | |

### 3.2 充分性评估

| 条件 | 结果 |
| --- | --- |
| 无直接命中（仅父块） | 不充分 |
| top rerank < `rerank_threshold`（默认 0.35） | 不充分 |
| 否则 | 充分，停止循环 |

> 证据组装侧：`rag_qa.search` 的 `score_threshold`（默认 0.35）与本项对齐；低于门槛的切片不会进入证据（不凑满 `top_k`）。

### 3.3 停止条件与扩展

- 充分性满足，或达到 `max_rag_attempts`（默认 3）
- 不充分时调用 `expand_rag_query`（prompt：`expand_rag_prompt`）

---

## 4. SQL 查询循环

### 4.1 执行

调用 `sql_vanna.query_database(vn, sql_query)`。

### 4.2 成功判定

输出不含失败标记且含查询结果表（同 v1）。

### 4.3 停止条件与精炼

- 成功，或达到 `max_sql_attempts`（默认 2）
- 失败时调用 `refine_sql_query`（prompt：`refine_sql_prompt`）

---

## 5. LangGraph 节点

| 节点 | 职责 |
| --- | --- |
| `preprocess` | trim 问题；空问题早停 |
| `structured_rewrite` | `rewrite_decide`：单次 qwen3.5-35b-a3b（判定+双轨 JSON）；confidence 阈值决定用原问或改写 |
| `confirm_intent` | 规则与 hint 仲裁 |
| `normalize_rewrite` | 补全空 query / 实体，写入 autofill notes |
| `build_subtasks` | 双轨 SubTask 列表 |
| `execute` | 并行/顺序 RAG+SQL |
| `finalize` | fuse_evidence + 程序化汇总表注入 + format_search_trace |

边：`confirm_intent` → `normalize_rewrite` → `build_subtasks`（`normalize_rewrite=false` 时跳过补全逻辑）。

图构建：`build_langgraph_search_graph()` → `graph.compile()`。

---

## 6. 跨源并行与融合

| 配置 | 行为 |
| --- | --- |
| `parallel_mixed=true` 且子任务 >1 | `ThreadPoolExecutor` 并行（RAG∥SQL） |
| 否则 | 顺序执行 |

**本地模型串行（方案 2）**：并行只保留远端 LLM / MySQL；`rag_qa.local_model_lock` 串行化 Embedding / Rerank（含 SQL Schema Linking 的 CrossEncoder），避免 mixed 双线程抢同一 GPU/权重导致两边同时膨胀。

**短 RAG query（方案 4）**：`[agentic_search].compact_rag_query=true`（默认）时，`compact_rag_search_query` 在建 SubTask / expand 后去掉已由 `time_*` / `data_category` / `data_domain` 承担的时间与路径噪声；`rewrite_decide` prompt 要求 `rag_query` 仅对象+指标，时间只写 `time_range`。

`fuse_evidence()` / `merge_evidence()` 按子任务合并，标注 `[知识库]` / `[订单库]`。

### 6.1 程序化汇总表（成文护栏）

`finalize`（及 legacy 收口）在融合后调用 `inject_programmatic_evidence_table(context)`：

1. 仅解析 `===参考片段` 块（**忽略** `===父块上下文`，避免一级类目汇总重复）
2. 类目名优先 `二级类目`，否则 `一级类目`
3. 解析片段内 Markdown `| 指标 | 值 |`；销售额键优先「实际销售额（元）」等，可回退「实付销售额」；无销售额则跳过该行
4. 同类目保留首次出现
5. 抽到 ≥1 行时，在 context **最前**注入：

```text
【程序化汇总表】…成文时必须原样粘贴…
<table>
<tr><th>二级类目</th><th>实际销售额（元）</th><th>总销量</th><th>实际销售额占比(%)</th></tr>
…
</table>
```

主 Agent 成文：开场 → **原样粘贴该 HTML 表** → 结论；禁止自填数字/自建同类表。

---

## 7. Search Trace 输出

```
【Agentic Search 过程】
原问题: ...
结构化改写:
  intent_hint: mixed -> final: mixed
  rag_query: ...
  sql_query: ...
  keywords: [...]
  time_range: 2026-04-01 ~ 2026-04-30
  entities: order_no=...
  cot_summary: ...
  must_have_evidence: [...]
  risk_notes: [...]
意图: rag|sql|mixed
  freshness_warning: 202607 报表已索引但订单未导入
子任务数: N | 总耗时: X ms

--- 子任务 [rag_1] rag: ... ---
  RAG 第1轮 | query: ... | ...

===检索与查询证据===
...

===引用来源===
...
```

Gradio 通过 `_parse_agentic_search_subtools` 解析子任务块；结构化改写块为新增展示内容。

**freshness_warning（Phase2）**：`mixed` 且 rewrite 含 `time_range` 时，只读读取 `data/data_manifest.json`；若查询月份 ∉ `freshness.aligned_months`，写入 Trace `freshness_warning` 并合并至 `answer_hints.risk_notes`。**不阻断检索**。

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
compact_rag_query = true
use_llm_classify = true
structured_rewrite = true
langgraph_enabled = true
normalize_rewrite = true
rewrite_decide_enabled = true
rewrite_decide_confidence_threshold = 90
rewrite_max_tokens = 512
rewrite_enable_thinking = false
```

| 键 | 含义 |
| --- | --- |
| `rewrite_max_tokens` | `agentic_rewrite`（rewrite_decide / 结构化改写）completion 上限 |
| `rewrite_enable_thinking` | 是否经 `extra_body.enable_thinking` 打开 Qwen 思考链；默认 `false` |
---

## 9. 核心方法清单

| 方法 | 职责 |
| --- | --- |
| `parse_structured_rewrite` | JSON → `StructuredRewrite`（含 `AnswerHints`）/ `FallbackRewrite` |
| `parse_rewrite_decide` / `apply_rewrite_decide_threshold` | 解析 need_rewrite/confidence 并按阈值选用原问或改写 |
| `rewrite_decide_query` | 单次 qwen3.5-35b-a3b 判定+双轨改写 |
| `get_rewrite_max_tokens` / `get_rewrite_enable_thinking` / `build_rewrite_llm_create_kwargs` | rewrite 路径 max_tokens / thinking 约束 |
| `structured_rewrite_query` | 兼容入口（委托 rewrite_decide） |
| `classify_intent_rules` | 纯规则意图 |
| `confirm_intent` | 规则与 hint 仲裁 |
| `build_subtasks_from_structured` | 双轨 SubTask（mixed 无 decompose） |
| `expand_rag_query` / `refine_sql_query` | RAG 扩展 / SQL 精炼 |
| `run_rag_subtask` / `run_sql_subtask` | 子任务多轮循环 |
| `evaluate_rag` / `evaluate_sql` | 充分性 / 成功判定 |
| `fuse_evidence` | 证据融合 |
| `normalize_rewrite` | 检索前结构化字段补全 |
| `build_langgraph_search_graph` | LangGraph 图 |
| `run_langgraph_search` | 图执行入口 |
| `agentic_search` | nanobot 工具总入口 |

---

## 10. TDD 测试方案（红-绿-重构）

测试代码位于 `tests/`，使用 **pytest**。默认单元测试 **mock** LLM/RAG/SQL；集成测试标记 `@pytest.mark.integration`。

### 10.1 目录结构

```
tests/
├── langgraph_search_fixtures.py          # 结构化 JSON 样例
├── langgraph_search_integration_cases.py # seed + ext 集成用例表
├── test_langgraph_search_parse.py        # §2.1 JSON 解析
├── test_langgraph_search_intent.py       # §2.2 意图仲裁
├── test_langgraph_search_route.py        # §2.3 双轨路由
├── test_langgraph_search_fuse.py         # §6 证据融合
├── test_langgraph_search_trace.py        # §7 Trace 格式
├── langgraph_search_quality.py           # SQS / PureFallback / L3 评估
├── test_langgraph_search_normalize.py    # normalize 补全
├── test_langgraph_search_rules_v2.py     # 订单号主诉求 / 口语 mixed
├── test_langgraph_search_quality.py      # SQS 单元测试
├── test_langgraph_search_antifake.py     # 防假通过负向用例
├── test_langgraph_search_graph.py        # §5 LangGraph 端到端 mock
├── test_langgraph_search_integration.py  # §10.4 全链路 + SQS
├── test_meituan_assistant_tools.py       # nanobot 配置 / SOUL / 钉钉文案
├── test_agentic_search.py                # 兼容：分类/评估/decompose + mock 入口
├── test_june_data_integration.py         # 6 月 MySQL + RAG 导入与历史回归（§10.7）
├── june_data_cases.py                    # 6 月用例常量
├── rag_integration_helpers.py            # RAG 集成共享断言（search / metadata）
├── test_rag_qa_*.py                      # RAG 单元与切片集成（见 spec/rag_qa.md §16）
└── rag_qa_integration_cases.py           # RAG 24 条切片用例
```

### 10.2 运行方式

```bash
pip install pytest langgraph langchain-core -i https://pypi.tuna.tsinghua.edu.cn/simple

# 单元测试（默认，不调用真实 LLM/索引）
python -m pytest tests/test_langgraph_search_*.py tests/test_agentic_search.py -v -m "not integration"

# 集成测试（需 DEV_AGI 凭证 + RAG build + MySQL）
python -m pytest tests/test_langgraph_search_integration.py -v -m integration

# 6 月数据导入回归（MySQL 订单 + RAG 索引 + 4–5 月历史）
python -m pytest tests/test_june_data_integration.py -v

# 全部
python -m pytest tests/ -v
```

### 10.3 用例矩阵

| 测试类 | spec 章节 | 红阶段验证点 | 绿阶段通过条件 |
| --- | --- | --- | --- |
| `TestParseStructuredRewrite` | §2.1 | JSON 合法/非法/围栏；cot_summary/answer_hints | StructuredRewrite 或 FallbackRewrite |
| `TestConfirmIntent` | §2.2 | hint vs 规则 | final_intent + override 备注 |
| `TestBuildSubTasksFromStructured` | §2.3 | mixed 无 decompose | SubTask 列表、双 query 分离 |
| `TestFuseEvidence` | §6 | 分源合并 | [知识库]/[订单库] 标签 |
| `TestFormatSearchTraceV2` | §7 | 结构化块 | 「结构化改写:」字段 |
| `TestLangGraphFlow` | §5 | 图节点/mock 后端 | trace_steps、双引擎调用 |
| `TestNormalizeStructuredRewrite` | §2.0 | autofill 补全 | notes 原因码 |
| `TestOrderNoPrimarySql` / `TestColloquialMixed` | §2.2 | 规则精调 | intent 与 override |
| `TestPureFallback` / `TestComputeSqs` | §10.6 | SQS / 假通过 | passed + failures |
| `TestAntiFakePass*` | §10.6 | 负向 mock | normalize 关闭必 FAIL |
| `TestAgenticSearchIntegrationMock` | §9 | agentic_search 入口 | 与 v1 兼容断言 |

### 10.6 防假通过（SQS 三层断言）

**L1 硬门槛**：intent、引擎调用（`evaluate_l3_behavior`）

**L2 结构化质量（SQS 0~100）**：通用计分，非 case_id 硬编码

| 项 | 分值 | 说明 |
| --- | --- | --- |
| intent 一致 | 15 | |
| 主 query 非空 | 20 | `from_raw_question` autofill 降分 |
| 关键词在有效 query | 25 | effective = structured 或 subtask |
| mixed 双轨分离 | 20 | rag_query ≠ sql_query |
| autofill 可追溯 | 10 | notes 含 autofill 前缀 |
| 非 partial | 10 | |

**PureFallback**：弱/无 autofill 且 structured query 空或等于原问题 → `forbid_pure_fallback=true` 时 FAIL

**L3 行为**：纯 RAG 不调 SQL；mixed 双引擎均调用

负向 mock：`test_langgraph_search_antifake.py`（`normalize_rewrite=false` 时空 rag 不得 PASS）

### 10.4 集成用例（seed + ext）

定义于 `langgraph_search_integration_cases.py`：

| ID | 验证问题 | 期望 intent | 关键断言 |
| --- | --- | --- | --- |
| seed_01 | 4月胶带胶水类目的销售额是多少？ | rag | rag_query 含胶带胶水、销售 |
| seed_02 | SKU TJ13204 的销量 | rag | rag_query 含 TJ13204 |
| seed_03 | 查询订单号 1902125673135767127 ... | sql | sql_query 含完整订单号 |
| seed_04 | 4月文具办公销售额和同期退款订单数 | mixed | rag_query ≠ sql_query |
| ext_01 | 4月文具办公一级类目的销售汇总情况 | rag | rag_query 含文具办公 |
| ext_02 | 统计每个城市的订单商品记录数 | sql | sql_query 含城市 |
| ext_12 | 胶带胶水卖了多少，退款多不多 | mixed | 双轨分离 |

集成断言规则：

1. `assert_integration_quality`：SQS ≥ `min_sqs` 且无 failures、无 PureFallback
2. `evaluate_l3_behavior`：引擎调用正确
3. 输出含「结构化改写:」块

索引不存在或 LLM/MySQL 不可用时 `pytest.skip`。

### 10.5 TDD 迭代顺序

1. 迭代 0~1：Schema 解析 + 意图仲裁（`test_langgraph_search_parse/intent`）
2. 迭代 2：双轨路由（`test_langgraph_search_route`）
3. 迭代 5：融合 + Trace（`test_langgraph_search_fuse/trace`）
4. 迭代 6：LangGraph 整图（`test_langgraph_search_graph`）
5. 迭代 8：集成（`test_langgraph_search_integration`）

### 10.7 数据导入回归（6 月 MySQL + RAG）

与编排层独立，验证**数据层**增量导入是否正确、是否破坏历史数据。用例位于 `tests/test_june_data_integration.py`，常量见 `tests/june_data_cases.py`。

| 层级 | 用例 | 断言要点 |
| --- | --- | --- |
| 快速 | `test_rag_storage_counts_consistent` 等 6 条 | Faiss/LanceDB/metadata/BM25 计数一致；无重复 chunk_id；6 月七类报表路径已索引 |
| integration + MySQL | `test_mysql_june_*` 等 5 条 | 2026-06 订单行与 import_log；4–5 月行数与 source_file 仍在 |
| integration + RAG search | `test_june_search_cases`、`test_april_seed_still_works` | 6 月检索召回；4 月种子问题仍命中 202604 |

共享断言：`tests/rag_integration_helpers.py`（`assert_search_case`、metadata 过滤）。RAG 切片细节见 **`spec/rag_qa.md` §16.6**。

---

## 约束条件 (Constraints)

### C1: 双轨分离
- `mixed` 意图时 `rag_query` 与 `sql_query` 必须分离，不得合并为一句模糊问句，且不得相同

### C2: 意图非空
- `intent_hint=rag` → `rag_query` 非空；`sql` → `sql_query` 非空；`mixed` → 两者均非空

### C3: 实体保留
- 完整订单号（15～20 位）、SKU、条码、类目名、指标名须保留在改写结果中

### C4: 模块边界
- 编排层不得直接读写 Faiss/LanceDB/MySQL；仅通过 `rag_qa` / `sql_vanna` 接口

### C5: SQS 防假通过
- 集成测试须三层断言（结构化改写、子任务、证据内容），见 §10.6

### C6: Trace 可追溯
- `cot_summary`、`answer_hints` 须写入 Search Trace，便于 Gradio 执行过程面板展示

---

## Harness 门禁（Guides + Sensors）

> 全局 Harness 规格：[`spec/harness_system.md`](harness_system.md)。全局注册表：[`harness/registry.yaml`](../harness/registry.yaml)。

### 本模块约束（Inform）

| 约束 ID | 标题 | Harness 测试类 |
| --- | --- | --- |
| `agentic_search.C1`～`C6` | 双轨分离、意图非空、实体保留、模块边界、SQS 防假通过、Trace 可追溯 | `tests/test_harness_verify_as.py` |

Constrain Lint：[`harness/constrain.py`](../harness/constrain.py) 检查 `agentic_search.py` 不得直接 import `faiss` / `lancedb` / `pymysql`（C4）。

### 何时跑 Harness

| 场景 | 命令 |
| --- | --- |
| 修改 `agentic_search.py` / LangGraph 图 / 结构化改写 prompt 后 | `python harness/run.py --all` |
| 仅验证编排约束 | `python -m pytest tests/test_harness_verify_as.py tests/test_langgraph_search_*.py -m "not integration" -q` |
| Agentic Search 全链路（需 LLM + 索引 + MySQL） | `python -m pytest tests/test_langgraph_search_integration.py -m integration` |
| 日常启动 Web / Gateway | **不强制**跑 Harness |

### 命令速查

```bash
python harness/run.py --all
python harness/run.py --all --integration   # 含 test_langgraph_search_integration
```

---

## 11. 入口与通道

| 命令 | 说明 |
| --- | --- |
| `python agent/meituan_assistant.py --mode cli` | 命令行，优先 `agentic_search` |
| `python agent/meituan_assistant.py --mode web` | Gradio Web 界面 |
| `python agent/meituan_assistant.py --mode gateway` | 钉钉 Stream Gateway（`config.toml` → `[nanobot_agent.dingtalk]`） |

工具列表：`agentic_search`（主）、`search_native_rag`、`query_operations_db`（调试 fallback）。

Gateway 与 CLI/Web 共用同一套 `agentic_search` 编排；主 Agent 系统提示含 `cot_protocol`（见 `spec/cot_protocol.md`）。钉钉侧额外行为（忙时回复、群聊引用、按成员隔离）在 `agent/meituan_assistant.py` / `agent/tools.py` 实现，不改变本模块 LangGraph 图结构。

---

## 12. 变更记录

| 日期 | 说明 |
| --- | --- |
| 2026-06-29 | 初版：SearchOrchestrator、agentic_search 工具、config/prompt、单测 |
| 2026-06-30 | **第二版**：LangGraph 编排、结构化双轨改写、expand/refine、TDD 套件、spec §10 |
| 2026-06-30 | **第三版**：normalize 后处理、规则精调、SQS 防假通过、负向 TDD |
| 2026-07-03 | **COT 终稿**：结构化改写 C1～C6 + `cot_summary`/`answer_hints`；规格见 `spec/cot_protocol.md`；主 Agent Step 1～8 经 `operations_agent.cot_protocol` 注入 SOUL.md |
| 2026-07-05 | **数据导入 TDD**：`test_june_data_integration.py`（6 月 MySQL + RAG + 历史回归）；§10.7；共享 helper `rag_integration_helpers.py` |
| 2026-07-08 | §Harness 门禁：C1～C6 注册于 registry；改编排代码后建议 `python harness/run.py --all` |
| 2026-07-23 | **data_category 双轨**：命中商品/服务/交易/流量 → MIXED；normalize 分离双句；SubTask 传 `data_category` 过滤 RAG；漏斗原问纠偏工具入参 |
| 2026-07-23 | RAG 轨 Langfuse：`rag_qa.search` 挂 `rag_search` 及阶段子 span（与控制台召回日志互补） |
| 2026-07-23 | **时间契约**：改写强制 `time_range` + rag_query 时间 token；分类命中后检索侧 date 硬过滤与 `time_overlap` 加权 |
| 2026-07-23 | RAG 检索改为分类∩时间子集内召回；默认不回退仅类别（防错月） |
| 2026-07-24 | **data_domain**：SubTask/search 传递领域硬过滤；改写优先 `data_domain_rag_hints` |
| 2026-07-24 | **rewrite_decide**：单次 qwen3.5-35b-a3b 判定+双轨；confidence>90 用原问；取消 funnel_skip_rewrite |
| 2026-07-27 | **类目汇总方案一**：强制 `商品分类销售` 域 + 关闭 BM25；Trace `category_aggregate_disable_bm25` |
| 2026-07-27 | RAG 证据 `score_threshold` 与 `rerank_threshold` 对齐（0.35）：低分切片不入证据、不凑满 top_k |
| 2026-07-27 | **程序化汇总表**：finalize 从参考片段抽类目→指标 HTML 表注入证据；主 Agent 原样粘贴成文 |
| 2026-07-28 | 入站已可经 QueryType SubAgent 消歧；AS rewrite_decide 仍负责双轨；全库 qwen-flash→qwen3.5-35b-a3b |
| 2026-07-28 | **方案 A**：`rewrite_max_tokens=512` + `rewrite_enable_thinking=false`；`call_llm(agentic_rewrite)` 下发，防思考链爆长 |
| 2026-08-06 | **首问加速 1+2+3+4**：本地模型锁 + 共享 ST/CE；`compact_rag_query`；时间/路径不再堆进 rag_query |
