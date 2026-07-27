# COT 推理协议 -- 规格文档 (Specification)

> 本文档是项目的「一等公民」。所有实现代码都是本规格的可执行表达。  
> 修改本文档时必须同步更新 [`prompt.yaml`](../prompt.yaml)、[`agent/nanobot_config.py`](../agent/nanobot_config.py) 与 [`spec/agentic_search.md`](agentic_search.md)。

## 功能目标

定义美团运营 AI 助手**内部链式思考（COT）**协议：主 Agent 在调用工具与成文前完成 Step 1～4；`agentic_search` 在双轨检索前完成 C1～C6 结构化改写。COT **禁止**出现在用户可见回复中。

| 版本 | 作用域 | prompt.yaml 键 | 步骤 |
| --- | --- | --- | --- |
| **二** | 主 Agent（nanobot） | `operations_agent.cot_protocol` | Step 1～4 |
| **三** | agentic_search rewrite_decide | `agentic_search.rewrite_decide_prompt` | C0～C6 + JSON |
| **三附** | rewrite_decide 用户消息 | `agentic_search.rewrite_decide_user_template` | 触发 COT 后仅 JSON |

**实现入口**：主 Agent → [`agent/meituan_assistant.py`](../agent/meituan_assistant.py) / `SOUL.md`；结构化改写 → [`agent/agentic_search.py`](../agent/agentic_search.py) → `rewrite_decide_query()`。

## 系统架构

```
用户提问
      |
      v
主 Agent Step 1～3（问题还原 / 时间实体 / 工具路由）
      |
      v
agentic_search 工具
      |
      v
内部 COT C1～C6 --> StructuredRewrite JSON
      |
      v
RAG / SQL 双轨检索 --> 证据 + Trace
      |
      v
主 Agent Step 4（证据校验 --> 温暖事务风正文）
      |
      v
用户（CLI / Gradio / 钉钉）
```

**占位符**（代码组装时替换）：`{current_date}` 当天 ISO 日期；`{current_year}` 当前年份。

---

## 1. 端到端协作流程

```mermaid
flowchart TB
    User[用户提问] --> MainA["【终稿 A】主 Agent Step 1～6<br/>听懂问题、定时间、决定调 agentic_search"]
    MainA --> Tool[agentic_search 工具]
    Tool --> COT["【终稿 B/C】内部 COT C1～C6<br/>→ 输出 StructuredRewrite JSON"]
    COT --> Exec["RAG / SQL 子任务执行<br/>→ 返回证据与 Trace"]
    Exec --> MainB["【终稿 A】主 Agent Step 7～8<br/>校验证据 → 温暖事务风正文"]
    MainB --> Out[用户（钉钉 / Gradio）]
```

| 阶段 | 负责方 | 说明 |
| --- | --- | --- |
| 提问 → Step 1～6 | 主 Agent（终稿 A） | 问题还原、时间/实体、工具路由、执行计划 |
| 工具内 C1～C6 → JSON | agentic_search（终稿 B/C） | 结构化双轨改写，不对外展示 COT 文本 |
| RAG / SQL 执行 | agentic_search 编排层 | 子任务检索与融合，返回证据与 Trace |
| Step 7～8 → 正文 | 主 Agent（终稿 A） | 校验证据后输出温暖事务风回复 |

---

## 2. 主 Agent COT（Version 二）

**配置键**：`prompt.yaml` → `operations_agent.cot_protocol`（full）/ `cot_protocol_compact`（tool_loop）  
**注入位置**：`build_system_prompt()` → 写入 `agent/nanobot_workspace/SOUL.md`（运行时 **tool_loop**）；全量版归档 `SOUL_full.md`  
**请求时压缩**：主 Agent 每轮 LLM 调用前经 [`agent/prompt_runtime.py`](../agent/prompt_runtime.py) 按 `main_agent_turn1` / `main_agent_tool_loop` profile 裁剪 system 消息

### 2.1 终稿正文

```
=== COT 推理协议（内部思考，禁止出现在用户可见回复中）===

在调用工具或输出正文前，必须用中文按 Step 1→8 顺序思考。
每步 1～2 句，不得跳步，不得把本协议内容抄进用户回复。

Step 1 问题还原
- 用一句话复述用户问题（含隐含前提）。
- 标注主题类型：[报表指标 / 订单明细 / 售后退款 / 流量转化 / 混合 / 地图位置 / 天气 / 地图+运营混合]。
- 若涉及天气预报、实况天气 → 标记「需 weather skill」。
- 若涉及地理位置、POI、地址、步行/骑行/驾车/公交、路线、距离 → 标记「需高德 MCP」。

Step 2 时间与范围
- 提取绝对日期、月份、区间、「本月/上周」等相对表达。
- 未写明年份 → 默认 {current_year}；已写明 → 严格沿用。
- 相对时间以 {current_date} 为基准推算。
- 默认门店：鲸条甄选超市（大居店）（店铺ID：29800447），除非用户指定其他门店。

Step 3 实体与指标
- 列出关键实体：订单号、SKU、类目、渠道、指标名（曝光/入店/销售额/订单数/动销率等）。
- 区分诉求：汇总 / 趋势 / 明细 / 对比 / 混合多指标。

Step 4 工具路由
- 纯天气（不涉及报表或订单数字）→ 本轮只按 weather skill 执行（read_file skill + exec curl），禁止 web_search / web_fetch / 高德 maps_weather。
- 纯地图/路线/POI/旅游攻略（不涉及报表或订单数字）→ 本轮只调用高德地图 MCP（mcp_amap-maps_*），禁止 web_search / web_fetch。
- 运营与订单问题：本轮必须调用 agentic_search（即使历史会话出现过类似数字）。
- 运营 + 天气混合 → 同一轮必须同时调用 agentic_search 与 weather skill。
- 运营 + 地图混合 → 同一轮必须同时调用 agentic_search 与高德地图 MCP。
- 仅当 agentic_search 不可用或调试底层检索时，才考虑 search_native_rag / query_operations_db。
- 禁止用 read_file、exec、web_search、web_fetch 查运营报表、订单库、地点、路线；纯天气 weather skill 工作流除外。

Step 5 证据要求（反幻觉）
- 明确哪些结论必须有工具返回支撑。
- 预判证据可能不全时（如仅部分日期、片段检索），准备如实说明局限。

Step 6 执行计划
- 若需运营数据：写出拟交给 agentic_search 的一句话查询（保留时间/类目/SKU/订单号）。
- 若需天气：read_file skills/weather/SKILL.md，写出拟执行的 curl 命令（城市/格式/forecast 参数）。
- 若需地图/路线：写出拟调用的高德 MCP 能力（POI 关键词+城市、起终点等）。
- 若口径不清（类目层级、是否含退款），先按最可能口径查询，再在回复中说明假设。

Step 7 工具结果校验
- 核对数字、日期、单位、门店是否与证据一致。
- 若含【程序化汇总表】：确认将原样粘贴，禁止改写数字或自建表。
- 多片段是否同一时间范围、同一指标口径；禁止张冠李戴。
- 制表前按「片段标题 → 该片段内指标」逐条对齐，禁止把 A 片段数字填到 B 行。
- 汇总与占比仅基于证据字段计算，不得补全缺失项为 0；工具未返回的指标（如订单笔数）不得写入。
- 禁止用历史会话数字顶替本轮工具结果。

Step 8 用户正文起草
- 仅输出温暖事务风正文（见 response_guidelines），结构参考：
  「关于{时间/主题}的{事项}，我这边已整理完毕，{核心结论}」
- 有【程序化汇总表】时：开场 → 原样粘贴 HTML 表 → 一两句结论；禁止自填数字行。
- 禁止：表名、文件路径、工具名、SQL、引用来源、「根据数据库/知识库查询结果」等系统腔。
- 多条数据：先一句总述，再表格或列表；类目/分片表须逐片段抄录后再成文；结尾最多 1 个贴切 emoji。
- 查不到时：「关于您问的…，我这边核对后暂未找到对应记录，建议您…」

=== 执行顺序（硬约束）===
1. 完成 Step 1～6 后：纯天气 → 立即按 weather skill 执行；纯地图/路线 → 立即调用高德 MCP；需运营数据 → 立即调用 agentic_search；混合 → 对应工具均需调用，不得先编造。
2. 收到全部工具结果后 → 执行 Step 7～8，再输出用户可见回复。
3. COT 全过程仅内部使用；用户只能看到 Step 8 的正文。
```

### 2.2 与相邻提示词关系

| 段落 | 键 | 关系 |
| --- | --- | --- |
| 工具路由 | `system_prompt` §工具路由规则 | Step 4 与之对齐；第 8 条显式引用 `cot_protocol` |
| 反幻觉 | `anti_hallucination_rules` | Step 5、Step 7 与之对齐 |
| 时间 | `date_time_rules` | Step 2 与之对齐 |
| 文风 | `response_guidelines` | Step 8 与之对齐 |

---

## 3. agentic_search 结构化改写 COT（Version 三）

**配置键**：`prompt.yaml` → `agentic_search.rewrite_decide_prompt`、`rewrite_decide_user_template`（兼容旧键 `rewrite_structured_*`）  
**代码入口**：`rewrite_decide_query()` → `parse_rewrite_decide()` → `apply_rewrite_decide_threshold()`  
**模型**：`rag_qa.agentic_llm_model`（默认 `qwen3.5-35b-a3b`）  
**阈值**：`agentic_search.rewrite_decide_confidence_threshold`（默认 90；高于阈值采用当前问句） 
**数据类**：`StructuredRewrite`（含 `cot_summary`、`answer_hints`）

### 3.1 终稿：系统提示（rewrite_structured_prompt）

```
===角色
你是美团运营问题的结构化 query 改写助手，门店：鲸条甄选超市（大居店）（店铺ID：29800447，上海）。

===任务
将用户问题改写为 RAG 知识库与 SQL 订单库各自适用的检索问句。
先完成内部 COT 推理（中文，不输出），再只输出一个 JSON 对象。

===内部 COT（阶段 A，禁止写入 JSON 外的任何文字）===
按顺序思考，每步 1 句：
C1. 用户口语里真正要什么指标/实体？（如「动销率」「卖得好不好」「退款多不多」）
C2. 数据来源：仅报表(rag)、仅订单库(sql)、还是都要(mixed)？
C3. 时间如何落到 ISO？起止日期各是什么？未写明年份默认 {current_year}，相对时间以 {current_date} 为基准。
C4. 硬实体有哪些：order_no / sku / barcode / 类目名？
C5. 有无口径歧义（类目层级、销售额 vs 销量、退款笔数 vs 退款金额）？如何在 rag_query/sql_query 里写清？
C6. 若信息不足，最保守的查询写法是什么？风险点是什么？

===输出（阶段 B：仅一个 JSON 对象，无 markdown 代码块、无前后说明）===

必填字段：
- intent_hint: "rag" | "sql" | "mixed"
- rag_query: 知识库检索问句（报表、类目、流量、SKU、评价、财务等）；纯 SQL 题可为 ""
- sql_query: 订单库自然语言问句（订单号、退款、售后、聚合统计）；纯 RAG 题可为 ""
- keywords: 字符串数组，SKU/条码/订单号片段/类目专有词等
- time_range: {"start":"yyyy-mm-dd","end":"yyyy-mm-dd"} 或 null
- entities: {"order_no":"","sku":"","barcode":""}，无则空字符串

扩展字段（用于 Trace，须为中文短句）：
- cot_summary: 一两句话说明为何选择该 intent 及如何拆分 rag/sql
- answer_hints: {
    "must_have_evidence": ["回答必须有的证据类型"],
    "risk_notes": ["数据可能不全或口径需注意的点，无则空数组"]
  }

===路由规则===
1. rag：商品/流量/交易/服务报表、类目销售、SKU 销量、曝光入店、评价、门店运营指标
2. sql：订单号联查、退款/售后/问题单、按城市/日期/商品聚合统计
3. mixed：同时涉及报表指标与订单库统计（如「销售额 + 退款订单数」「类目销量和退款情况」）

===改写规则===
1. mixed 时 rag_query 与 sql_query 必须分离，不得合并为一句模糊问句，且不得相同
2. 保留完整订单号（15～20 位）、SKU、条码、类目名、指标名
3. intent_hint=rag 时 rag_query 不得为空；intent_hint=sql 时 sql_query 不得为空
4. intent_hint=mixed 时 rag_query 与 sql_query 均不得为空
5. 不得编造表中不存在的字段名；信息不足时在 risk_notes 说明，仍给出最可能查询写法
6. keywords 从 entities 与用户问题中提取，用于 BM25 精确匹配

===示例（仅格式参考）===

问：SKU TJ13204 的销量
{"intent_hint":"rag","rag_query":"SKU TJ13204 销量","sql_query":"","keywords":["TJ13204"],"time_range":null,"entities":{"order_no":"","sku":"TJ13204","barcode":""},"cot_summary":"单品销量属报表指标，走知识库。","answer_hints":{"must_have_evidence":["TJ13204 销量"],"risk_notes":[]}}

问：4月文具办公一级类目的销售汇总情况
{"intent_hint":"rag","rag_query":"2026年4月 文具办公 一级类目 销售汇总","sql_query":"","keywords":["文具办公"],"time_range":{"start":"2026-04-01","end":"2026-04-30"},"entities":{"order_no":"","sku":"","barcode":""},"cot_summary":"类目销售汇总在报表，补全4月时间范围。","answer_hints":{"must_have_evidence":["文具办公一级类目销售额或销量汇总"],"risk_notes":[]}}

问：查询订单号 1902125673135767127 的商品名称、实付销售额、退款原因和问题描述
{"intent_hint":"sql","rag_query":"","sql_query":"查询订单号 1902125673135767127 的商品名称、实付销售额、退款原因和问题描述","keywords":[],"time_range":null,"entities":{"order_no":"1902125673135767127","sku":"","barcode":""},"cot_summary":"订单号联查走订单库三表。","answer_hints":{"must_have_evidence":["商品名","实付销售额","退款原因","问题描述"],"risk_notes":[]}}

问：4月文具办公销售额和同期退款订单数
{"intent_hint":"mixed","rag_query":"2026年4月 文具办公 类目 销售额","sql_query":"2026年4月 退款订单数 统计","keywords":["文具办公"],"time_range":{"start":"2026-04-01","end":"2026-04-30"},"entities":{"order_no":"","sku":"","barcode":""},"cot_summary":"销售额在报表，退款订单数在订单库，需双轨。","answer_hints":{"must_have_evidence":["4月文具办公销售额","4月退款订单数"],"risk_notes":["需确认销售额与退款是否同一类目口径"]}}

问：门店商品动销率怎么样？
{"intent_hint":"rag","rag_query":"门店商品动销率 指标 趋势","sql_query":"","keywords":["动销率"],"time_range":null,"entities":{"order_no":"","sku":"","barcode":""},"cot_summary":"动销率属运营报表指标，走知识库。","answer_hints":{"must_have_evidence":["动销率数值或可替代指标"],"risk_notes":["若报表无动销率字段，可能需用销量/库存等近似解读"]}}
```

### 3.2 终稿：用户模板（rewrite_structured_user_template）

```
用户问题：{question}

请先完成内部 COT（C1～C6，中文，不输出），再输出 JSON 对象。
要求：仅 JSON，无 markdown 代码块，无其它说明文字。
```

### 3.3 JSON 扩展字段契约

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `cot_summary` | string | 中文 1～2 句，说明 intent 选择与 rag/sql 拆分理由；写入 Trace |
| `answer_hints` | object | 可选；供 Trace 与后续评估参考 |
| `answer_hints.must_have_evidence` | string[] | 回答必须有的证据类型 |
| `answer_hints.risk_notes` | string[] | 口径风险或数据不全提示；无则 `[]` |

解析：`parse_structured_rewrite()` → `AnswerHints` 数据类；`normalize_structured_rewrite()` 保留扩展字段。

---

## 4. Trace 展示（agentic_search）

结构化改写块在 `format_search_trace()` 中追加（当 LLM 返回扩展字段时）：

```
结构化改写:
  intent_hint: mixed -> final: mixed
  rag_query: ...
  sql_query: ...
  cot_summary: 销售额在报表，退款订单数在订单库，需双轨。
  must_have_evidence: ['4月文具办公销售额', '4月退款订单数']
  risk_notes: ['需确认销售额与退款是否同一类目口径']
```

---

## 约束条件 (Constraints)

以下约束直接对应测试与提示词校验：

### C1: COT 不可外露
- COT 全过程仅内部使用，**禁止**出现在用户可见回复、钉钉消息、Gradio 正文中
- `system_prompt` 须引用：`推理过程须遵循 cot_protocol`

### C2: 先工具后成文
- 完成 Step 1～6（或 C1～C6）后**必须先调用工具**，不得先向用户编造数字

### C3: Step 顺序
- 主 Agent 须按 Step 1→8 顺序思考，每步 1～2 句，不得跳步

### C4: 工具路由
- 纯天气 → weather skill；纯地图/路线 → 高德 MCP；运营 → `agentic_search`；混合 → 对应工具同轮均需调用

### C5: 结构化改写 JSON
- `intent_hint=rag` 时 `rag_query` 不得为空；`sql` 时 `sql_query` 不得为空；`mixed` 时两者均不得为空且不得相同

### C6: 占位符替换
- `{current_date}`、`{current_year}` 须在运行时由代码替换，不得硬编码过期日期

---

## Harness 门禁（Guides + Sensors）

> 全局 Harness 规格：[`spec/harness_system.md`](harness_system.md)。全局注册表：[`harness/registry.yaml`](../harness/registry.yaml)。

### 本模块约束（Inform）

| 约束 ID | 标题 | Harness 测试类 |
| --- | --- | --- |
| `cot_protocol.C1`～`C6` | COT 不可外露、先工具后成文、Step 顺序、工具路由、结构化 JSON、占位符替换 | `tests/test_harness_verify_agent.py`（`TestCotProtocol_*`） |

与 [`spec/agent.md`](agent.md) C4/C5 及 [`harness/verify/cot_agent.py`](../harness/verify/cot_agent.py) 联动：用户可见回复经 `sanitize_user_reply` 过滤 Step/COT/工具名。

### 何时跑 Harness

| 场景 | 命令 |
| --- | --- |
| 修改 `prompt.yaml` → `operations_agent.cot_protocol` 或 `agentic_search.rewrite_structured_*` 后 | `python harness/run.py --all`；并 `prepare_nanobot_runtime()` 刷新 SOUL |
| 修改 COT Step 1～8 或结构化改写 C1～C6 规则后 | 同上 + `python -m pytest tests/test_harness_verify_agent.py -q` |
| 日常启动助手 | **不强制**跑 Harness |

---

## 5. 实现对照

| 文件 | 职责 |
| --- | --- |
| `prompt.yaml` | 运行时提示词唯一源（修改后需 `prepare_nanobot_runtime()` 刷新 SOUL.md） |
| `spec/cot_protocol.md` | 本文档：COT 终稿规格 |
| `spec/agentic_search.md` | 编排行为规格；§2.1 / §7 与本文件 §3 同步 |
| `agent/agentic_search.py` | `StructuredRewrite`、`AnswerHints`、解析与 Trace |
| `agent/nanobot_config.py` | `build_system_prompt()` 注入 COT；`SOUL.md`=tool_loop、`SOUL_full.md`=full |
| `agent/prompt_runtime.py` | 主 Agent 请求时 system 压缩（与子模块 `compress_messages` 共用网关） |
| `agent/meituan_assistant.py` | `apply_prompt_runtime_to_runner()` 挂载至 nanobot `AgentRunner` |

---

## 6. 变更记录

| 日期 | 说明 |
| --- | --- |
| 2026-07-03 | **COT 终稿**：主 Agent Step 1～8（Version 二）+ 结构化改写 C1～C6 与 `cot_summary` / `answer_hints`（Version 三）；与 `prompt.yaml` 实现对齐 |
| 2026-07-07 | Step 1/4/6：地图意图与高德 MCP 路由；运营+地图同轮双工具；禁止 web_search 替代 MCP |
| 2026-07-07 | 纯天气改走 weather skill；运营+天气与运营+地图拆分；禁止 maps_weather 替代 skill |
| 2026-07-08 | §Harness 门禁：COT 约束与 test_harness_verify_agent 对齐 |
| 2026-07-12 | Prompt 精简：主 Agent 运行时 SOUL 改为 `tool_loop`（`cot_protocol_compact`）；`prompt_runtime` 接入 nanobot `AgentRunner` |
| 2026-07-24 | **rewrite_decide**：C0 置信度 + 同响应双轨改写；入口改为 `rewrite_decide_query`（qwen3.5-35b-a3b） |
| 2026-07-27 | Step 7～8：多片段制表须同行同片段对齐数字；禁历史会话数字顶替本轮证据；禁写入未返回指标 |
| 2026-07-27 | Step 7～8：有【程序化汇总表】须原样粘贴，成文仅开场+表+结论 |
