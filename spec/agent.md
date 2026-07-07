# agent 模块行为规格说明

> 美团运营 AI 助手主 Agent 编排方案，用于 `agent/meituan_assistant.py` 实现与变更对照。  
> 涉及技术栈：**nanobot**、Gradio、钉钉 Stream Gateway、AGICTO LLM、MCP（高德地图）。  
> **本文档描述主 Agent 层；检索编排见 `spec/agentic_search.md`，COT 见 `spec/cot_protocol.md`。**

---

## 1. 模块定位

| 项目 | 说明 |
| --- | --- |
| 主入口 | [`agent/meituan_assistant.py`](../agent/meituan_assistant.py) |
| 配置桥接 | [`agent/nanobot_config.py`](../agent/nanobot_config.py) → `agent/nanobot_config.json`、`agent/nanobot_workspace/SOUL.md` |
| 业务工具 | [`agent/tools.py`](../agent/tools.py) → `agentic_search`、`search_native_rag`、`query_operations_db` |
| 检索编排 | [`agent/agentic_search.py`](../agent/agentic_search.py)（规格 [`spec/agentic_search.md`](agentic_search.md)） |
| 业务目标 | 统一承接 **CLI / Gradio Web / 钉钉 Gateway** 用户问题，经 **意图识别与工具路由** 调用运营检索或 MCP，输出温暖事务风回答 |
| 核心模式 | **nanobot AgentLoop + 自定义 ToolRegistry + 流式 Trace UI + 钉钉会话治理** |
| 配置 | [`config.toml`](../config.toml) → `[nanobot_agent]`、`[rag_qa]`、`[agentic_search]` |
| 提示词 | [`prompt.yaml`](../prompt.yaml) → `operations_agent.*`；运行时写入 SOUL.md |

### 1.1 核心数据流

```mermaid
flowchart TB
    User[用户提问] --> Channel{接入通道}
    Channel -->|CLI| Loop[nanobot AgentLoop]
    Channel -->|Web Gradio| Loop
    Channel -->|钉钉 Gateway| DingPre{钉钉前置}
    DingPre -->|忙时| Busy[忙时回复 ETA]
    DingPre -->|正常| Loop
    Loop --> MCPConn[_connect_mcp<br/>高德等 MCP]
    Loop --> COT[主 Agent COT Step 1～6<br/>SOUL.md / cot_protocol]
    COT --> Route{Step 4 工具路由}
    Route -->|运营/订单| AS[agentic_search]
    Route -->|调试 fallback| RAG[search_native_rag]
    Route -->|调试 fallback| SQL[query_operations_db]
    Route -->|地图/POI| Amap[MCP amap-maps]
    Route -->|通用联网| Web[web_search 等内置工具]
    AS --> Graph[LangGraph 见 agentic_search.md]
    Graph --> Evidence[证据 + Trace]
    Evidence --> COT78[Step 7～8 校验与成文]
    Amap --> COT78
    Web --> COT78
    COT78 --> Out[用户可见回复]
    Loop --> Trace[ExecutionTraceBuilder<br/>Gradio 执行过程面板]
```

**模块边界**：主 Agent **不**直接读写向量库 / MySQL / 美团 CSV；运营查数经 `tools.py` 委托 `agentic_search` / RAG / SQL 模块。配置生成、SOUL 注入、Gradio/钉钉适配在本模块完成。

---

## 2. 用户业务流程（意图识别 → 分支流程）

> 本节为查阅主路径而设：用户问题进入后，**先在哪一层做判断、再走哪条流水线**。

### 2.1 总览：从提问到回答

```mermaid
flowchart TB
    Start([用户发送问题]) --> Ch{接入通道?}

    Ch -->|CLI / Web| S1[写入 session_key<br/>cli:default / web:default]
    Ch -->|钉钉| D1{同会话是否已有进行中回合?}

    D1 -->|是| DBusy[立即回复忙时提示<br/>不进入 Agent 队列]
    D1 -->|否| D2[获取忙时锁<br/>记录 ETA]
    D2 --> S1

    S1 --> LLM1[nanobot 多轮对话<br/>LLM + 工具列表]
    LLM1 --> Intent[内部 COT Step 1～3<br/>问题还原 / 时间 / 实体]
    Intent --> Geo{是否地图/天气/路线<br/>或运营+地图混合?}

    Geo -->|纯地图/天气/POI/路线| AmapOnly[高德 MCP only]
    Geo -->|运营 + 地图/天气| OpsPlusAmap[agentic_search<br/>+ 高德 MCP]
    Geo -->|仅运营/订单| Ops
    Geo -->|闲聊/代码调试| General

    subgraph Ops [运营主路径]
        Ops --> TAS[agentic_search]
        TAS --> Inner[rag / sql / mixed]
        Inner --> Exec[RAG + SQL 融合]
        Exec --> V7[Step 7 证据校验]
    end

    OpsPlusAmap --> TAS
    OpsPlusAmap --> AmapOnly
    AmapOnly --> V7

    subgraph General [其他]
        General --> GDirect[直接成文或调试工具]
        GDirect --> V7
    end

    V7 --> V8[Step 8 温暖事务风正文]
    V8 --> End([返回用户])
    DBusy --> End

    S1 -.->|Web 模式| UI[同步更新 Gradio<br/>对话 + 执行过程 HTML]
    V8 -.-> UI
```

### 2.2 意图识别分层说明

| 层级 | 执行位置 | 输入 | 输出 | 规格 |
| --- | --- | --- | --- | --- |
| L0 通道 | `meituan_assistant` / nanobot Gateway | 原始消息、channel、chat_id | CLI/Web 直进；钉钉可能忙时拦截 | §5 |
| L1 主题类型 | 主 Agent COT **Step 1** | 用户自然语言 | `[报表指标 / 订单明细 / … / 地图位置 / 天气 / 地图+运营混合]` + 是否「需高德 MCP」 | [`spec/cot_protocol.md`](cot_protocol.md) §2 |
| L2 时间与实体 | COT **Step 2～3** | 问题中的月/日/SKU/订单号/类目 | ISO 日期范围、实体清单、诉求类型 | `prompt.yaml` → `date_time_rules` |
| L3 工具路由 | COT **Step 4** | 主题 + 是否需地图/天气 | 纯地图天气 → **仅高德 MCP**；运营 → `agentic_search`；混合 → **两者同轮** | `prompt.yaml` → `system_prompt` §高德 MCP 路由 |
| L4 检索意图 | `agentic_search` 内 | 交给 AS 的一句话 query | `rag` / `sql` / `mixed`（规则 + LLM 仲裁） | [`spec/agentic_search.md`](agentic_search.md) §2.2 |
| L5 成文 | COT **Step 7～8** | 工具返回证据 | 用户可见正文（无 COT/工具名/SQL） | `response_guidelines` |

**硬约束**：

1. **纯地图/天气/路线/POI** → 只调高德 MCP，**禁止** `web_search` / `web_fetch`。
2. 涉及报表、SKU、类目、订单、流量等 → **本轮必须**调用 `agentic_search`。
3. **运营 + 地图/天气** → 同一轮 **agentic_search + 高德 MCP** 均需调用。
4. COT 仅内部使用，**禁止**出现在用户可见回复中。

### 2.3 运营问题分支（主路径详图）

用户问题被 Step 1 标为运营相关后：

```mermaid
flowchart LR
    Q[用户运营问题] --> S6[Step 6 写出 AS 查询句]
    S6 --> AS[agentic_search]
    AS --> SR[structured_rewrite C1～C6]
    SR --> CI[confirm_intent]
    CI --> I{final_intent}
    I -->|rag| RAG[单轨 RAG 子任务]
    I -->|sql| SQL[单轨 SQL 子任务]
    I -->|mixed| MIX[RAG + SQL 并行]
    RAG --> Fuse[证据融合 + Trace]
    SQL --> Fuse
    MIX --> Fuse
    Fuse --> Back[返回主 Agent]
    Back --> S7[Step 7 校验]
    S7 --> S8[Step 8 成文]
```

LangGraph 节点、SQS、normalize 等细节见 [`spec/agentic_search.md`](agentic_search.md) §2～§7。

### 2.4 地图/天气分支（高德 MCP）

```mermaid
flowchart TB
    Q[用户问题] --> Detect{Step 1 是否需高德 MCP?}
    Detect -->|否| OpsRoute[走运营主路径 §2.3]
    Detect -->|是| Pure{是否纯地图/天气<br/>无运营数字诉求?}
    Pure -->|是| MCP[仅 mcp_amap-maps_*]
    Pure -->|否| Both[agentic_search + MCP 同轮]
    MCP --> Tools{MCP 能力选型}
    Tools --> POI[maps_text_search / maps_around_search]
    Tools --> Route[maps_direction_walking / driving / transit / bicycling]
    Tools --> Weather[maps_weather]
    Tools --> Geo[maps_geo / maps_regeocode]
    POI --> Answer[Step 7～8 成文]
    Route --> Answer
    Weather --> Answer
    Geo --> Answer
    Both --> AS[agentic_search] --> Answer
    Both --> MCP
```

| 用户意图示例 | Step 1 类型 | 工具 | 说明 |
| --- | --- | --- | --- |
| 上海一日游攻略 | 地图位置 | **仅**高德 MCP | POI + 步行/公交路线 |
| 上海今天天气 | 天气 | **仅**高德 MCP | `maps_weather` |
| 从豫园到外滩怎么走 | 地图位置 | **仅**高德 MCP | 步行/公交规划 |
| 雨天对 4 月门店流量有影响吗 | 地图+运营混合 | AS + 高德 MCP | 流量用 AS，天气用 MCP |
| 门店到某客户地址配送多久 | 地图+运营混合 | AS + 高德 MCP | 可选 AS 查单，MCP 算路线 |
| 4 月胶带胶水销售额 | 报表指标 | **仅** agentic_search | 不涉及地图则不调用 MCP |

MCP 工具名前缀：`mcp_amap-maps_`。配置见 [`config.toml`](../config.toml) → `[nanobot_agent.mcp_servers.amap-maps]`。

### 2.5 工具路由决策表（Step 4 速查）

| 条件 | 必须调用的工具 | 禁止 |
| --- | --- | --- |
| 地理位置、POI、地址、路线、骑行/步行/公交、距离 | **高德 MCP** | web_search 查地点/路线 |
| 天气预报、实况天气 | **高德 MCP** `maps_weather` | web_search 查天气 |
| 旅游攻略、一日游（景点+交通） | **高德 MCP** | 凭记忆编造地址 |
| 报表、类目、SKU、流量、评价、财务 | **agentic_search** | web_search 查报表 |
| 订单号、退款、售后、聚合统计 | **agentic_search** | read_file 读 CSV |
| 报表 + 订单混合 | **agentic_search**（mixed） | — |
| **运营 + 地图/天气** | **agentic_search + 高德 MCP** | 只调其一就报全量结论 |
| 运营数字但未调工具 | — | 直接编造 |

---

## 3. 运行模式与通道

| 模式 | 命令 | session_key | 输出 |
| --- | --- | --- | --- |
| CLI | `python agent/meituan_assistant.py --mode cli` | `cli:default` | 终端流式 + 工具日志 |
| Web | `python agent/meituan_assistant.py --mode web` | `web:default` | Gradio 对话 + 右侧「执行过程」HTML |
| Gateway | `python agent/meituan_assistant.py --mode gateway` | 钉钉 `effective_session_key` | 钉钉消息；健康检查 `http://127.0.0.1:18790/health` |

**启动参数**（常用）：

| 参数 | 说明 |
| --- | --- |
| `--no-rerank-warmup` | 跳过 Rerank 模型预热 |
| `--skip-sql-warmup` | 跳过订单库预热 |
| `--host` / `--port` | Web 监听（默认 `127.0.0.1:7860`） |
| `--gateway-port` | Gateway 端口（默认 `18790`） |

**启动顺序**（CLI/Web/Gateway 共用）：

1. `validate_llm_credentials()` — 校验 `DEV_AGI_API_KEY` / `DEV_AGI_URL`
2. `prepare_nanobot_runtime()` — 生成 `nanobot_config.json`、刷新 `SOUL.md`
3. `warmup_backends()` — 预热 RAG（Gateway/Web/CLI 在 `main()` 中）
4. `create_nanobot()` / `AgentLoop.from_config` — 注册 [`tools.py`](../agent/tools.py) 运营三件套
5. Gateway 额外：钉钉 patch、MCP `_connect_mcp()`

---

## 4. 组件架构

```mermaid
flowchart TB
    subgraph Entry [meituan_assistant.py]
        Main[main CLI/Web/Gateway]
        Create[create_nanobot]
        Stream[stream_agent_turn]
        Trace[ExecutionTraceBuilder]
        Gradio[run_gradio]
        GW[run_gateway + 钉钉 patch]
    end

    subgraph Config [nanobot_config.py]
        BuildCfg[build_nanobot_config_dict]
        Soul[build_system_prompt → SOUL.md]
        MCP[build_mcp_servers_config]
    end

    subgraph Tools [tools.py]
        Reg[register_operations_tools]
        AS_T[AgenticSearchTool]
        RAG_T[SearchNativeRagTool]
        SQL_T[QueryOperationsDbTool]
        DT[钉钉 ETA / 引用回复]
    end

    subgraph NB [nanobot]
        Loop[AgentLoop]
        MCPLayer[MCP stdio 工具]
        Builtin[web_search / file / exec ...]
    end

    Main --> Create
    Create --> BuildCfg
    BuildCfg --> Soul
    BuildCfg --> MCP
    Create --> Reg
    Reg --> AS_T & RAG_T & SQL_T
    Stream --> Loop
    Loop --> AS_T
    AS_T --> agentic_search.py
    Loop --> MCPLayer
    Stream --> Trace
    Gradio --> Stream
    GW --> Loop
```

### 4.1 注册的业务工具

| 工具名 | 类 | 职责 | 优先级 |
| --- | --- | --- | --- |
| `agentic_search` | `AgenticSearchTool` | LangGraph 跨源检索与证据汇总 | **默认首选** |
| `search_native_rag` | `SearchNativeRagTool` | 直连 `rag_qa.search` | 调试 fallback |
| `query_operations_db` | `QueryOperationsDbTool` | 直连 `sql_vanna.query_database` | 调试 fallback |

注册入口：`register_operations_tools(registry)`，在 `create_nanobot()` 与 Gateway `AgentLoop.from_config` patch 中调用。

### 4.2 nanobot 内置工具（节选）

| 工具 | 展示名 | 运营场景 |
| --- | --- | --- |
| `web_search` | 联网搜索 | 非运营；国内常失败 |
| `web_fetch` | 网页抓取 | 非运营 |
| `read_file` / `grep` / `exec` | 文件/命令 | **禁止**查运营数据 |
| `mcp_amap-maps_*` | 高德 MCP | 地图/POI/路线 |

### 4.3 MCP 配置（高德地图）

配置段：[`config.toml`](../config.toml) → `[nanobot_agent.mcp_servers.amap-maps]`

| 字段 | 值 |
| --- | --- |
| command | `npx` |
| args | `-y`, `@amap/amap-maps-mcp-server` |
| env | `AMAP_MAPS_API_KEY`（优先环境变量） |

写入路径：`nanobot_config.json` → `tools.mcpServers`。连通性测试：[`tests/test_amap_mcp.py`](../tests/test_amap_mcp.py)。

---

## 5. 钉钉 Gateway 专项流程

```mermaid
sequenceDiagram
    participant U as 钉钉用户
    participant GW as Gateway AgentLoop
    participant Gate as _DingTalkSingleChatGate
    participant Agent as nanobot LLM+Tools
    participant Out as 钉钉出站

    U->>GW: 文本消息
    GW->>Gate: try_acquire(scope_key)
    alt 会话忙
        Gate-->>GW: false
        GW->>Out: 忙时回复 + ETA
    else 空闲
        Gate-->>GW: true
        GW->>Agent: _dispatch → 正常回合
        Agent->>Agent: COT + 工具调用
        Agent->>Out: 回答（群聊可引用原问题）
        GW->>Gate: release(scope_key)
    end
```

| 机制 | 实现 | 配置 |
| --- | --- | --- |
| 忙时锁 | `_DingTalkSingleChatGate` | 同 chat 未答完不再排队 |
| 群聊按人隔离 | `dingtalk_busy_scope_key` | `group_user_isolation = true` |
| 动态 ETA | `estimate_dingtalk_query_seconds` | `prompt.yaml` → `dingtalk_busy_eta_seconds` |
| 群聊引用回复 | `_patch_dingtalk_channel_group_quote_reply` | `dingtalk_group_quote_*` 模板 |

**ETA 粗估规则**（[`tools.py`](../agent/tools.py)）：

| 问题特征 | 预估秒数键 |
| --- | --- |
| 含订单/退款/SKU 等 | `agentic_search`（默认 90s） |
| 含曝光/流量/类目等 | `search_native_rag`（45s） |
| 短句 ≤12 字 | `simple`（30s） |
| 默认 | `default`（60s） |

---

## 6. 流式回合与执行过程 Trace

### 6.1 事件流（`stream_agent_turn`）

```mermaid
stateDiagram-v2
    [*] --> Running: 用户消息
    Running --> ToolStart: TOOL_STARTED
    ToolStart --> ToolOk: TOOL_COMPLETED
    ToolStart --> ToolFail: TOOL_FAILED
    ToolOk --> Running: 继续回合
    ToolFail --> Running: 可继续（非致命）
    Running --> Done: RUN_COMPLETED
    Running --> Failed: RUN_FAILED
    Done --> [*]
    Failed --> [*]
```

| 事件 | ExecutionTraceBuilder 行为 |
| --- | --- |
| `TOOL_STARTED` | `start_tool`；当前步骤「正在调用：{工具中文名}」 |
| `TOOL_COMPLETED` | `finish_tool`；agentic_search 额外 ingest Trace |
| `TOOL_FAILED` | `finish_tool(error=...)`；当前步骤「调用失败：…」 |
| `RUN_COMPLETED` | `mark_done()`；摘要「执行完成」+ 各工具成功/失败行 |
| `TEXT_DELTA` | 累积 assistant 正文；Gradio 左侧实时更新 |

**重要语义**：`TOOL_FAILED` **不等于**整轮失败。Agent 可换工具或凭模型知识继续；故 UI 可同时显示「执行完成」与「调用失败：联网搜索」。

### 6.2 Gradio 布局

| 区域 | 内容 |
| --- | --- |
| 左侧 Chatbot | 流式 assistant 正文 |
| 右侧 HTML | `ExecutionTraceBuilder.render_html()` — 计划、工具耗时、Agentic Search 子任务、证据卡片 |
| 推荐问题 | `prompt.yaml` → `prompt_suggestions` |

### 6.3 工具展示名映射

定义于 `TOOL_LABELS`（[`meituan_assistant.py`](../agent/meituan_assistant.py)）：

| 内部名 | 展示名 |
| --- | --- |
| `agentic_search` | Agentic Search 智能检索 |
| `search_native_rag` | 知识库检索 |
| `query_operations_db` | 订单库 SQL 查询 |
| `web_search` | 联网搜索 |
| `mcp_amap-maps_*` | 保留 MCP 原名或前缀 |

---

## 7. 配置与提示词装配

### 7.1 config.toml → nanobot

| 键 | 作用 |
| --- | --- |
| `[nanobot_agent]` | workspace、timezone、bot_name、temperature、gateway_port |
| `[nanobot_agent.channels]` | `send_tool_hints` 等 |
| `[nanobot_agent.dingtalk]` | 钉钉 clientId/Secret、allowFrom、group_user_isolation |
| `[nanobot_agent.mcp_servers.*]` | MCP stdio 服务列表 |
| `[rag_qa]` | LLM model、AGICTO URL（经 env 覆盖） |

### 7.2 SOUL.md 组装

[`build_system_prompt()`](../agent/nanobot_config.py) 拼接顺序：

1. `operations_agent.system_prompt`
2. `anti_hallucination_rules`
3. `date_time_rules`（替换 `{current_date}` / `{current_year}`）
4. `response_guidelines`
5. `operations_agent.cot_protocol`

### 7.3 默认门店上下文

| 字段 | 值 |
| --- | --- |
| 店铺名称 | 鲸条甄选超市（大居店） |
| 店铺 ID | 29800447 |
| 城市 | 上海 |

---

## 8. 与下游模块关系

| 模块 | 关系 | 规格 |
| --- | --- | --- |
| `agentic_search` | 主 Agent 默认查数入口 | [`spec/agentic_search.md`](agentic_search.md) |
| `data/rag/rag_qa.py` | 经 AS 或 `search_native_rag` 调用 | [`spec/rag_qa.md`](rag_qa.md) |
| `data/sql/sql_vanna.py` | 经 AS 或 `query_operations_db` 调用 | [`spec/sql_vanna.md`](sql_vanna.md) |
| `data/run_data_cleaning.py` | 数据更新后建库；Agent 消费清洗后索引 | [`spec/data_cleaning.md`](data_cleaning.md) |
| COT 协议 | Step 1～8 与 AS C1～C6 分工 | [`spec/cot_protocol.md`](cot_protocol.md) |

---

## 9. 失败与边界处理

| 场景 | 行为 |
| --- | --- |
| 缺少 LLM 凭证 | 启动时 `validate_llm_credentials()` 抛错 |
| 单工具失败 | 回合可继续；Trace 标记该工具失败 |
| `web_search` / DuckDuckGo 超时 | 约 30s 失败；模型可能仍输出（非证据型） |
| 钉钉会话忙 | 立即 ETA 回复，不排队 |
| 运营问题未调工具 | 违反 COT/反幻觉；应通过提示词约束 + 评测发现 |
| MCP npx 不可用 | `_connect_mcp` 失败或工具列表为空 |

### 9.2 已知限制

| 限制 | 说明 |
| --- | --- |
| 联网搜索国内不稳定 | 地图类问题应优先 MCP 高德，见 §2.4 |
| Web 与 Gateway 共用 SOUL | 钉钉不单独改 COT，仅出站格式不同 |
| `nanobot_config.json` 为生成物 | 修改 MCP/通道请改 `config.toml` 后重启 |
| Gateway 单实例 | 同端口仅一个 gateway 进程（`gateway_port` 默认 18790） |

---

## 10. 测试

| 测试 | 路径 | 说明 |
| --- | --- | --- |
| 工具层单元 | [`tests/test_meituan_assistant_tools.py`](../tests/test_meituan_assistant_tools.py) | 工具 schema、nanobot 配置结构 |
| 高德 MCP smoke | [`tests/test_amap_mcp.py`](../tests/test_amap_mcp.py) | MCP 连通 + 上海攻略（`integration`） |
| Agentic Search | `tests/test_langgraph_search_*.py` | 见 [`spec/agentic_search.md`](agentic_search.md) §10 |
| 数据导入 TDD | [`tests/test_data_import_tdd.py`](../tests/test_data_import_tdd.py) | 索引/MySQL 回归 |

```bash
# 单元（不含 integration）
python -m pytest tests/test_meituan_assistant_tools.py -m "not integration" -q

# 高德 MCP 全链路（需 LLM + npx + 网络）
python -m pytest tests/test_amap_mcp.py -m integration
# 或
python tests/test_amap_mcp.py
```

---

## 11. 相关文件索引

| 文件 | 说明 |
| --- | --- |
| [`agent/meituan_assistant.py`](../agent/meituan_assistant.py) | 主入口、Gradio、Gateway、Trace |
| [`agent/nanobot_config.py`](../agent/nanobot_config.py) | config.toml → nanobot JSON / SOUL |
| [`agent/tools.py`](../agent/tools.py) | 运营三件套 + 钉钉辅助 |
| [`agent/agentic_search.py`](../agent/agentic_search.py) | LangGraph 编排 |
| [`agent/nanobot_workspace/SOUL.md`](../agent/nanobot_workspace/SOUL.md) | 运行时系统提示（生成） |
| [`agent/nanobot_config.json`](../agent/nanobot_config.json) | 运行时 nanobot 配置（生成，gitignore） |
| [`config.toml`](../config.toml) | 主配置 |
| [`prompt.yaml`](../prompt.yaml) | 提示词源 |
| [`spec/agent.md`](agent.md) | 本文件 |
| [`spec/agentic_search.md`](agentic_search.md) | 检索编排 |
| [`spec/cot_protocol.md`](cot_protocol.md) | COT Step 1～8 / C1～C6 |

---

## 12. 变更记录

| 日期 | 说明 |
| --- | --- |
| 2026-07-07 | 初版：主 Agent 规格；用户业务流程图（通道 → COT 意图 → 工具分支）；Gradio Trace、钉钉、MCP 高德 |
| 2026-07-07 | 意图路由：纯地图/天气 → 仅高德 MCP；运营+地图/天气 → agentic_search 与 MCP 同轮；禁止 web_search 替代 |

---

*文档版本：与 [`agent/meituan_assistant.py`](../agent/meituan_assistant.py)、[`agent/nanobot_config.py`](../agent/nanobot_config.py)、[`agent/tools.py`](../agent/tools.py) 当前实现同步。*
