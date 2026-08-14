# agent -- 规格文档 (Specification)

> 本文档是项目的「一等公民」。所有实现代码都是本规格的可执行表达。  
> 修改本文档时必须同步更新 [`agent/meituan_assistant.py`](../agent/meituan_assistant.py)、[`prompt.yaml`](../prompt.yaml) 与测试。

## 功能目标

统一承接 **CLI / Gradio Web / 钉钉 Gateway** 用户问题，经 **意图识别与工具路由** 调用运营检索、weather skill 或高德 MCP，输出温暖事务风回答。

| 项目 | 说明 |
| --- | --- |
| 主入口 | [`agent/meituan_assistant.py`](../agent/meituan_assistant.py) |
| 配置桥接 | [`agent/nanobot_config.py`](../agent/nanobot_config.py) → `nanobot_config.json`、`SOUL.md` |
| 业务工具 | [`agent/tools.py`](../agent/tools.py) → `agentic_search`、`search_native_rag`、`query_operations_db` |
| 核心模式 | **nanobot AgentLoop + ToolRegistry + 流式 Trace + 钉钉会话治理** |
| 关联规格 | 检索 [`agentic_search.md`](agentic_search.md)；COT [`cot_protocol.md`](cot_protocol.md) |

**模块边界**：主 Agent 不直接读写向量库 / MySQL / 美团 CSV；运营查数经 `tools.py` 委托下游模块。

## 系统架构

```
用户提问
      |
      v
接入通道（CLI / Web / 钉钉）
      |
      v
prepare_guarded_inbound_message
  L0 Guard ∥ QueryType SubAgent（classify→rewrite）
      |
      v
意图漏斗 L1～L3（context_dep 跳过 L2）
      |
      v
nanobot AgentLoop + COT Step 1～6
      |
      +-- 运营/订单 --> agentic_search --> LangGraph
      +-- 纯天气 -----> weather skill（read_file + exec）
      +-- 纯地图 -----> 高德 MCP（mcp_amap-maps_*）
      +-- 调试 fallback -> search_native_rag / query_operations_db
      |
      v
Step 7～8 证据校验 --> 温暖事务风回复
      |
      v
Gradio Trace / 钉钉消息
```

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
    Intent --> Geo{Step 1 主题类型?}

    Geo -->|纯天气| WeatherOnly[weather skill<br/>read_file + exec curl]
    Geo -->|纯地图/POI/路线| AmapOnly[高德 MCP only]
    Geo -->|运营 + 天气| OpsPlusWeather[agentic_search<br/>+ weather skill]
    Geo -->|运营 + 地图| OpsPlusAmap[agentic_search<br/>+ 高德 MCP]
    Geo -->|仅运营/订单| Ops
    Geo -->|闲聊/代码调试| General

    subgraph Ops [运营主路径]
        Ops --> TAS[agentic_search]
        TAS --> Inner[rag / sql / mixed]
        Inner --> Exec[RAG + SQL 融合]
        Exec --> V7[Step 7 证据校验]
    end

    OpsPlusWeather --> TAS
    OpsPlusWeather --> WeatherOnly
    OpsPlusAmap --> TAS
    OpsPlusAmap --> AmapOnly
    WeatherOnly --> V7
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
| L1 主题类型 | 主 Agent COT **Step 1** | 用户自然语言 | `[报表指标 / 订单明细 / … / 地图位置 / 天气 / 地图+运营混合]` + 是否「需 weather skill」或「需高德 MCP」 | [`spec/cot_protocol.md`](cot_protocol.md) §2 |
| L2 时间与实体 | COT **Step 2～3** | 问题中的月/日/SKU/订单号/类目 | ISO 日期范围、实体清单、诉求类型 | `prompt.yaml` → `date_time_rules` |
| L3 工具路由 | COT **Step 4** | 主题 + 是否需天气/地图 | 纯天气 → **weather skill**；纯地图/路线 → **仅高德 MCP**；运营 → `agentic_search`；混合 → **对应工具同轮** | `prompt.yaml` → `system_prompt` §weather skill / 高德 MCP 路由 |
| L4 检索意图 | `agentic_search` 内 | 交给 AS 的一句话 query | `rag` / `sql` / `mixed`（规则 + LLM 仲裁） | [`spec/agentic_search.md`](agentic_search.md) §2.2 |
| L5 成文 | COT **Step 7～8** | 工具返回证据 | 用户可见正文（无 COT/工具名/SQL） | `response_guidelines` |

**硬约束**：

1. **纯天气** → 只按 **weather skill**（`read_file` skill + `exec curl`），**禁止** `maps_weather` / `web_search` / `web_fetch`。
2. **纯地图/路线/POI** → 只调高德 MCP，**禁止** `web_search` / `web_fetch`。
3. 涉及报表、SKU、类目、订单、流量等 → **本轮必须**调用 `agentic_search`。
4. **运营 + 天气** → 同一轮 **agentic_search + weather skill** 均需调用。
5. **运营 + 地图** → 同一轮 **agentic_search + 高德 MCP** 均需调用。
6. COT 仅内部使用，**禁止**出现在用户可见回复中。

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

### 2.4 天气与地图分支（weather skill / 高德 MCP）

#### 2.4.1 纯天气（weather skill）

```mermaid
flowchart TB
    Q[用户问题] --> Detect{Step 1 是否纯天气?}
    Detect -->|否| MapRoute[见 §2.4.2 或运营路径 §2.3]
    Detect -->|是| Skill[read_file skills/weather/SKILL.md]
    Skill --> Curl[exec curl wttr.in / Open-Meteo]
    Curl --> Answer[Step 7～8 成文]
```

Skill 路径：`agent/nanobot_workspace/skills/weather/SKILL.md`（ClawHub `@steipete/weather` 安装后需拍平到此目录）。

#### 2.4.2 纯地图/交通（高德 MCP）

```mermaid
flowchart TB
    Q[用户问题] --> Detect{Step 1 是否需高德 MCP?}
    Detect -->|否| OpsRoute[走运营主路径 §2.3]
    Detect -->|是| Pure{是否纯地图/路线<br/>无运营数字诉求?}
    Pure -->|是| MCP[仅 mcp_amap-maps_*]
    Pure -->|否| Both[agentic_search + MCP 同轮]
    MCP --> Tools{MCP 能力选型}
    Tools --> POI[maps_text_search / maps_around_search]
    Tools --> Route[maps_direction_walking / driving / transit / bicycling]
    Tools --> Geo[maps_geo / maps_regeocode]
    POI --> Answer[Step 7～8 成文]
    Route --> Answer
    Geo --> Answer
    Both --> AS[agentic_search] --> Answer
    Both --> MCP
```

| 用户意图示例 | Step 1 类型 | 工具 | 说明 |
| --- | --- | --- | --- |
| 上海今天天气 | 天气 | **仅** weather skill | `read_file` + `exec curl`（wttr.in） |
| 上海一日游攻略 | 地图位置 | **仅**高德 MCP | POI + 步行/公交路线 |
| 从豫园到外滩怎么走 | 地图位置 | **仅**高德 MCP | 步行/公交规划 |
| 雨天对 4 月门店流量有影响吗 | 天气+运营混合 | AS + weather skill | 流量用 AS，天气用 skill |
| 门店到某客户地址配送多久 | 地图+运营混合 | AS + 高德 MCP | 可选 AS 查单，MCP 算路线 |
| 4 月胶带胶水销售额 | 报表指标 | **仅** agentic_search | 不涉及地图/天气则不调用 MCP/skill |

MCP 工具名前缀：`mcp_amap-maps_`。配置见 [`config.toml`](../config.toml) → `[nanobot_agent.mcp_servers.amap-maps]`。

### 2.5 工具路由决策表（Step 4 速查）

| 条件 | 必须调用的工具 | 禁止 |
| --- | --- | --- |
| 天气预报、实况天气、未来几天天气 | **weather skill**（read_file + exec curl） | `maps_weather` / web_search 查天气 |
| 地理位置、POI、地址、路线、骑行/步行/公交、距离 | **高德 MCP** | web_search 查地点/路线 |
| 旅游攻略、一日游（景点+交通） | **高德 MCP** | 凭记忆编造地址 |
| 报表、类目、SKU、流量、评价、财务 | **agentic_search** | web_search 查报表 |
| 订单号、退款、售后、聚合统计 | **agentic_search** | read_file 读 CSV |
| 报表 + 订单混合 | **agentic_search**（mixed） | — |
| **运营 + 天气** | **agentic_search + weather skill** | 只调其一就报全量结论 |
| **运营 + 地图** | **agentic_search + 高德 MCP** | 只调其一就报全量结论 |
| 运营数字但未调工具 | — | 直接编造 |

---

## 3. 运行模式与通道

| 模式 | 命令 | session_key | 输出 |
| --- | --- | --- | --- |
| CLI | `python agent/meituan_assistant.py --mode cli` | `cli:default` | 终端流式 + 工具日志 |
| Web | `python agent/meituan_assistant.py --mode web` | `web:default` | Gradio 对话 + 推荐问题 + 输入卡 |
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
3. `warmup_backends()` — 预热 RAG Embedding/Rerank + Faiss/BM25 索引空推理，以及 SQL 建连与 Schema Reranker（与 RAG 共享权重时仅触发懒加载）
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
        Soul[build_system_prompt → SOUL.md tool_loop]
        Runtime[prompt_runtime → AgentRunner]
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
        GW->>Out: 进度 received（单条）
        GW->>Agent: _dispatch → 正常回合
        Agent->>Out: 进度 searching / summarizing（发新撤旧）
        Agent->>Out: 撤回进度 + 纯答案（群聊可引用原问题）
        GW->>Gate: release(scope_key)
    end
```

| 机制 | 实现 | 配置 |
| --- | --- | --- |
| 忙时锁 | `_DingTalkSingleChatGate` | 同 chat 未答完不再排队 |
| 群聊按人隔离 | `dingtalk_busy_scope_key` | `group_user_isolation = true` |
| 动态 ETA | `estimate_dingtalk_query_seconds` | `prompt.yaml` → `dingtalk_busy_eta_seconds` |
| 群聊引用回复 | `_patch_dingtalk_channel_group_quote_reply` | `dingtalk_group_quote_*` 模板 |
| Markdown title | `_send_markdown_text` 补丁 | 正文首行（fallback「回复」），替代 Nanobot Reply |
| 阶段进度（方案二） | `dingtalk_progress_set_stage` / `finalize` | `progress_enabled`；文案 `dingtalk_progress` |

**阶段进度**（单条气泡，发新撤旧；终态只留纯答案）：

| 时机 | 阶段键 | 文案键 |
| --- | --- | --- |
| turn 获得锁并开始 | `received` | `dingtalk_progress.received`（含 `@{sender_name}`，**不展示预计秒数**） |
| 首次工具开始 | `searching` | `dingtalk_progress.searching` |
| 无工具终答迭代 | `summarizing` | `dingtalk_progress.summarizing` |
| 最终 Outbound（非 `_progress`） | 撤回当前进度 | 再发纯答案（正文不含进度句） |

文案样式：`@{sender_name}，请稍等，当前进程：正在整理答复…`（`sender_name` 来自入站 metadata）。

撤回时机：出站 `send` 前先 `dingtalk_progress_finalize`（**空内容出站不撤**；ContextVar 丢失时按 `chat_id` 反查 session）；turn `finally` 再兜底一次。刚发出的进度若立刻撤回，钉钉可能报「机器人不是消息的发送者」——`dingtalk_recall_messages_with_retry` 先等满约 0.8s 再按 0.6/1.2/2.0s 退避重试。`processQueryKey` 解析兼容嵌套 `result`/`body`；撤旧失败的 key 记入 `pending_recall_keys` 终态一并撤。

撤回失败时打 WARN，仍发送最终答案（可能残留 1 条进度）。Web/Gradio 流式行为不变。

**ETA 粗估规则**（[`tools.py`](../agent/tools.py)）：

| 问题特征 | 预估秒数键（配置默认） |
| --- | --- |
| 订单/退款/SKU，或类目/流量/销售等运营报表 | `agentic_search`（25s） |
| 短句 ≤12 字 | `simple`（15s） |
| 纯天气快路径 | `weather_fast`（10s） |
| 纯地图 MCP | `amap_mcp`（25s） |
| 默认 | `default`（25s） |

配置见 `config/prompt.yaml` → `dingtalk_busy_eta_seconds`（按钉钉实测下调，略留缓冲）。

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

### 6.1.1 死循环检测（`dead_loop_detector.py`）

三层防护（可叠加）：

| 层 | 触发条件 | 行为 |
| --- | --- | --- |
| A. Action 相似死循环 | 最近 `dead_loop_window`（默认 3）次 Action 相似度 ≥ `dead_loop_similarity_threshold`，且结果签名相同（护栏/错误类结果会归一） | 首次注入 `stuck_hint`；再次抛 `DeadLoopAbort` → 用户见 `user_abort_message` |
| B. 同轮 `agentic_search` 围栏 | `agentic_search_once_per_turn=true`：本轮已登记过相似问题（`question`/`query` 归一后比）再调 | **直接 `DeadLoopAbort`**（不再把护栏文案当工具结果塞回，避免模型继续空转） |
| C. 最大迭代硬顶 | `iteration >= max_agent_iterations`（默认 8，0-based） | 立即 `DeadLoopAbort` |

Action 签名对 `agentic_search` / `search_native_rag` / `query_operations_db` 统一把 `question`/`query` 归一为 `{"question": ...}`，避免换参名或微调措辞绕开相似度。

配置：`config.toml` → `[nanobot_agent]` 的 `dead_loop_enabled` / `dead_loop_similarity_threshold` / `dead_loop_window` / `max_agent_iterations` / `agentic_search_once_per_turn` / `agentic_search_once_similarity`。Hook 经 `CompositeHook` 挂载；`DeadLoopAbort` 在 Web/Gateway 转为正常回复。

**同轮运营证据护栏（方案二）**：`agentic_search` 返回有效证据后打标 `ops_evidence_ready`，并在结果文首注入 `【检索充分】`。同轮再调 `find_files`、读 `美团/**` 的 `read_file`、针对报表目录的 `list_dir`/`grep`/`exec` 时，由 `prepare_call` 拦截并返回 `agentic_search_fence.ops_bypass_blocked_message`（`skills/weather` 的 `read_file` 放行）。提示词路由表与 COT Step 3/4 同步要求「有证据须直接成文」。

### 6.2 Gradio 布局

对话居中的单栏壳：品牌顶栏 + 主对话 + 推荐问题 + 输入卡（无执行过程栏、无全新对话按钮）。

| 区域 | 内容 |
| --- | --- |
| 顶栏 | 品牌标题「美团运营 AI 助手」+ 门店副标题 |
| 主对话 Chatbot | 用户浅灰圆角气泡（右）；发送后经 `append_user_message(queue=False)` **立刻上屏**并清空输入，再 `stream_assistant` 排队流式回复；助手文首可折叠「思考中… / 思考已完成」；对话区不设内嵌滚动（`height=None` + overflow visible），滚动复用浏览器页面滚轮；`sanitize_html=False` |
| 推荐问题 chips | `prompt_suggestions`（最多 3 条；与输入卡一并贴页面底部） |
| 输入卡 | `#ops-composer` 视口 fixed；内层 `#ops-composer-card` 白底圆角卡片统一包裹推荐问题+输入行，`padding: 20px`；与对话区同宽 `--ops-content-w: 760px` |

样式：`meituan_assistant._WEB_UI_CSS`（Noto Sans SC / Outfit，浅灰底 `#f7f7f5`）。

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
| `[nanobot_agent.dingtalk]` | 钉钉 clientId/Secret、allowFrom、group_user_isolation、progress_enabled |
| `[nanobot_agent.mcp_servers.*]` | MCP stdio 服务列表 |
| `[rag_qa]` | LLM model、AGICTO URL（经 env 覆盖） |

### 7.2 SOUL.md 组装

[`build_system_prompt(variant)`](../agent/nanobot_config.py) 按 `variant` 拼接：

| variant | 用途 | 写入文件 |
| --- | --- | --- |
| `tool_loop` | **运行时默认**（nanobot 读取） | `SOUL.md`、`SOUL_compact.md` |
| `full` | 全量归档 / 对照 | `SOUL_full.md` |

拼接顺序（`tool_loop` 与 `full` 共用骨架，键名不同）：

1. `system_prompt` 或 `system_prompt_compact`
2. `anti_hallucination_rules`
3. `date_time_rules`（替换 `{current_date}` / `{current_year}`）
4. `response_guidelines` 或 `response_guidelines_compact`
5. `cot_protocol`（full）或 `cot_protocol_compact`（tool_loop，3 步摘要）

`prepare_nanobot_runtime()` → `write_workspace_files()` 刷新上述三文件，并调用 `ensure_workspace_memory_files()` 启用长期记忆。

### 7.2.1 长期记忆（memory/MEMORY.md）

Nanobot 双层记忆（`dream_enabled=true`）：

| 层 | 路径 | 作用 |
| --- | --- | --- |
| 长期事实 | `agent/nanobot_workspace/memory/MEMORY.md` | Dream 维护；非空且非官方空模板时注入 system prompt `# Memory` |
| 事件日志 | `agent/nanobot_workspace/memory/history.jsonl` | 追加 JSONL；默认不整文件进上下文，可用 grep 检索 |

约定：

- `write_workspace_files()` 在文件缺失或空时写入**项目种子**（门店、工具路由、禁编造指标）；**不覆盖**已有 Dream 内容
- 目录 `memory/` 在 `.gitignore` 中（运行时产物）；启动 Gateway/CLI/Web 时由 `prepare_nanobot_runtime` 自动创建
- 运营数字仍须本轮 `agentic_search` 等工具取证，MEMORY 只记项目级事实与偏好

### 7.3 请求时 Prompt 压缩（主 Agent）

[`agent/prompt_runtime.py`](../agent/prompt_runtime.py) 在 nanobot `AgentRunner._request_model` 前按迭代轮次压缩 system 消息：

| 轮次 | profile | 说明 |
| --- | --- | --- |
| `iteration == 0` | `main_agent_turn1` | 首轮理解 + 规划 |
| `iteration >= 1` | `main_agent_tool_loop` | 工具循环后续轮 |

接入点：[`create_nanobot()`](../agent/meituan_assistant.py) 与 [`run_gateway()`](../agent/meituan_assistant.py) 调用 `apply_prompt_runtime_to_runner()`。

开关：`config.toml` → `[prompt_runtime] enabled`；字符上限见 `[prompt_runtime.max_system_chars]`。

子模块（Agentic Search / RAG / SQL）在各自 `call_llm` / `ask_llm` / `submit_prompt` 内独立调用 `compress_messages`。

### 7.4 默认门店上下文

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
| COT 协议 | Step 1～4（full）/ 内部 3 步摘要（tool_loop）与 AS C1～C6 分工 | [`spec/cot_protocol.md`](cot_protocol.md) |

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
| 联网搜索国内不稳定 | 地图类问题应优先高德 MCP；纯天气应走 weather skill，见 §2.4 |
| Web 与 Gateway 共用 SOUL | 钉钉不单独改 COT，仅出站格式不同 |
| `nanobot_config.json` 为生成物 | 修改 MCP/通道请改 `config.toml` 后重启 |
| Gateway 单实例 | 同端口仅一个 gateway 进程（`gateway_port` 默认 18790） |

---

## 10. 测试与 Agent 集成 TDD

### 10.1 测试分层

| 层级 | 路径 | 说明 |
| --- | --- | --- |
| 工具层单元 | [`tests/test_meituan_assistant_tools.py`](../tests/test_meituan_assistant_tools.py) | 工具 schema、nanobot 配置结构 |
| Harness Verify | [`tests/test_harness_verify_agent.py`](../tests/test_harness_verify_agent.py) | agent + cot_protocol C 约束；`agent.C8` 用例表门禁 |
| **Agent 集成 TDD** | [`tests/test_meituan_assistant_integration.py`](../tests/test_meituan_assistant_integration.py) | **120 条**全链路（`run_agent_stream`） |
| 用例表 | [`tests/agent_integration_cases.py`](../tests/agent_integration_cases.py) | 9 套件 seed/ext 定义 |
| 断言 helper | [`tests/agent_integration_helpers.py`](../tests/agent_integration_helpers.py) | 工具路由、COT 泄露、skip 条件 |
| 高德 MCP smoke | [`tests/test_amap_mcp.py`](../tests/test_amap_mcp.py) | 与 `map_03` 对齐的一日游 smoke |
| Agentic Search | `tests/test_langgraph_search_*.py` | 见 [`spec/agentic_search.md`](agentic_search.md) §10（直调编排，非 Agent 层） |
| 数据导入 TDD | [`tests/test_data_import_tdd.py`](../tests/test_data_import_tdd.py) | 索引/MySQL 回归 |

**Harness 门禁**：改编 agent 相关代码后建议 `python harness/run.py --all`；启动 Web/Gateway **不强制**。详见 §Harness 门禁。

### 10.2 Agent 集成用例规模（120 条）

| 套件 | 条数 | 种子 | 期望工具链 |
| --- | --- | --- | --- |
| `map_only` | 10 | seed_map_01 | 高德 MCP（禁止 AS） |
| `weather_only` | 10 | seed_weather_01 | weather skill（禁止 AS/高德） |
| `as_sql` | 20 | seed_ops_02 | agentic_search → SQL |
| `as_rag` | 20 | seed_ops_01 | agentic_search → RAG |
| `as_mixed` | 20 | seed_mixed_01 | agentic_search → mixed |
| `as_map` | 10 | — | AS + 高德 MCP |
| `as_map_weather` | 10 | — | AS + 高德 MCP + 高德天气 |
| `as_weather` | 10 | — | AS + weather skill |
| `ext_neg` | 10 | ext_neg_01 | 反幻觉 / 禁泄露 |

与 Agentic Search 集成的区别：本方案经 **nanobot COT 选工具**，断言 `ExecutionTraceBuilder.tools` 与出站 `format_user_visible_reply`。

### 10.3 断言规则

1. **工具路由**：`required_tools` / `forbidden_tools` 对照 tool 名与 tool_log 中文标签
2. **出站质量**：无 Step/COT/SQL/表名泄露（复用 `harness/verify/cot_agent.py`）；温暖事务风
3. **Skip**：缺 `DEV_AGI_*`、RAG 索引（`as_rag`/`as_mixed` 等）、MySQL（`as_sql`/`as_mixed`）时 `pytest.skip`
4. **负向 `ext_neg`**：validator 单元 + 可选 live；不得在未查工具时编造数字/POI/天气

### 10.4 TDD 迭代顺序

1. 红：用例表 120 条 + registry 结构测试 + 负向 validator
2. 绿 Iter A：`map_only` + `weather_only`（10+10）
3. 绿 Iter B：`as_rag` + `as_sql`（20+20）
4. 绿 Iter C：`as_mixed`（20）
5. 绿 Iter D：`as_map` / `as_map_weather` / `as_weather`（30）
6. 绿 Iter E：`ext_neg` live（10）
7. Harness：`agent.C8` + `python harness/run.py --all --integration`

### 10.5 命令

```bash
# 用例表结构 + 负向 validator（无需 LLM）
python -m pytest tests/test_meituan_assistant_integration.py -m "not integration" -q

# 全量 Agent 集成（110 条 live + 负向 live，耗时长）
python -m pytest tests/test_meituan_assistant_integration.py -m integration -v

# 按套件
python -m pytest tests/test_meituan_assistant_integration.py -m "integration and agent_map" -v
python -m pytest tests/test_meituan_assistant_integration.py -m "integration and agent_ops" -v
python -m pytest tests/test_meituan_assistant_integration.py -m agent_neg -v

# 工具层单元
python -m pytest tests/test_meituan_assistant_tools.py -m "not integration" -q

# 高德 MCP smoke（map_03 对齐）
python -m pytest tests/test_amap_mcp.py -m integration
```

---

## 11. 约束条件 (Constraints)

### C1: 运营查数必经 agentic_search
- 涉及报表、SKU、类目、订单、流量时，每轮必须调用 `agentic_search`，不得仅凭会话记忆回答

### C2: 工具路由
- 纯天气 → weather skill；纯地图/路线 → 高德 MCP；运营+天气 → AS + weather skill；运营+地图 → AS + 高德 MCP

### C3: 反幻觉
- 禁止在未调用工具前编造数字、订单号、商品、地址、路线或天气
- 多片段成表时：行标题与销售额/销量/占比等须来自同一证据片段，禁止跨片段挪数字或用历史会话数字填表；工具未返回的指标不得写入
- 工具结果含【程序化汇总表】时：必须原样粘贴该 HTML 表，禁止改数字、自建同类表；成文仅写开场与结论

### C4: COT 不可外露
- 链式思考仅内部使用，用户可见回复禁止出现 Step/COT/工具名/SQL/表名

### C5: 温暖事务风
- 所有面向用户回复须符合 `response_guidelines`，禁止公文式「根据数据库查询结果」开头

### C6: 钉钉单实例
- 同会话忙时立即 ETA 回复，不进入 Agent 队列；Gateway 同端口单实例

### C7: SOUL 同步
- 修改 `prompt.yaml` 后须 `prepare_nanobot_runtime()` 刷新 `SOUL.md`（运行时 `tool_loop`）
- 全量对照版见 `SOUL_full.md`；主 Agent LLM 请求经 `prompt_runtime` 二次压缩

---

## Harness 门禁（Guides + Sensors）

> 全局 Harness 规格：[`spec/harness_system.md`](harness_system.md)。全局注册表：[`harness/registry.yaml`](../harness/registry.yaml)。方案背景：[`spec/Harness改造方案.md`](Harness改造方案.md)。

### 本模块约束（Inform）

| 约束 ID | 标题 | Harness 测试类 |
| --- | --- | --- |
| `agent.C1`～`C7` | 运营查数、工具路由、反幻觉、COT 不可外露、温暖事务风、钉钉单实例、SOUL 同步 | `tests/test_harness_verify_agent.py` |
| `agent.C8` | Agent 集成用例表 120 条 + 集成测试文件存在 | `TestAgent_C8_IntegrationGate` |

运行时 Constrain：[`agent/tools.py`](../agent/tools.py) `format_user_visible_reply()` 过滤 COT/工具/SQL 泄露；[`agent/meituan_assistant.py`](../agent/meituan_assistant.py) 最终回复经 sanitize。

### 何时跑 Harness

| 场景 | 命令 |
| --- | --- |
| 修改 `meituan_assistant.py` / `tools.py` / `nanobot_config.py` / `prompt.yaml`（operations_agent）后 | `python harness/run.py --all` |
| 修改钉钉文案或 SOUL 生成逻辑后 | 同上；改 prompt 后另须 `prepare_nanobot_runtime()` |
| 日常启动 Web / Gateway / CLI | **不强制**跑 Harness |

### 命令速查

```bash
python harness/run.py --all                    # Constrain + Harness Verify + 单元 pytest
python harness/run.py --verify                 # 含 test_harness_verify_agent.py
python -m pytest tests/test_meituan_assistant_tools.py -m "not integration" -q
```

---

## 12. 相关文件索引

| 文件 | 说明 |
| --- | --- |
| [`agent/meituan_assistant.py`](../agent/meituan_assistant.py) | 主入口、Gradio、Gateway、Trace |
| [`agent/nanobot_config.py`](../agent/nanobot_config.py) | config.toml → nanobot JSON / SOUL |
| [`agent/tools.py`](../agent/tools.py) | 运营三件套 + 钉钉辅助 |
| [`agent/agentic_search.py`](../agent/agentic_search.py) | LangGraph 编排 |
| [`agent/nanobot_workspace/SOUL.md`](../agent/nanobot_workspace/SOUL.md) | 运行时系统提示（`tool_loop` 生成） |
| [`agent/nanobot_workspace/SOUL_full.md`](../agent/nanobot_workspace/SOUL_full.md) | 全量 SOUL 归档 |
| `agent/nanobot_workspace/memory/MEMORY.md` | 长期记忆（gitignore；启动时 ensure） |
| `agent/nanobot_workspace/memory/history.jsonl` | 记忆事件日志（gitignore） |
| [`agent/prompt_runtime.py`](../agent/prompt_runtime.py) | 请求时 Prompt 压缩网关 |
| [`agent/nanobot_config.json`](../agent/nanobot_config.json) | 运行时 nanobot 配置（生成，gitignore） |
| [`config.toml`](../config.toml) | 主配置 |
| [`prompt.yaml`](../prompt.yaml) | 提示词源 |
| [`spec/agent.md`](agent.md) | 本文件 |
| [`spec/agentic_search.md`](agentic_search.md) | 检索编排 |
| [`spec/cot_protocol.md`](cot_protocol.md) | COT Step 1～8 / C1～C6 |
| [`spec/agent_test.md`](agent_test.md) | Agent 集成 120 条用例表 |
| [`spec/harness_system.md`](harness_system.md) | Harness 全局门禁规格 |
| [`spec/context_compress.md`](context_compress.md) | 会话上下文压缩 C0–C3（与意图漏斗无关） |

---

## 13. 变更记录

| 日期 | 说明 |
| --- | --- |
| 2026-07-07 | 初版：主 Agent 规格；用户业务流程图（通道 → COT 意图 → 工具分支）；Gradio Trace、钉钉、MCP 高德 |
| 2026-07-07 | 意图路由：纯地图/天气 → 仅高德 MCP；运营+地图/天气 → agentic_search 与 MCP 同轮；禁止 web_search 替代 |
| 2026-07-07 | 纯天气改走 weather skill（read_file + exec curl）；纯地图仍走高德 MCP；运营+天气与运营+地图拆分双工具路由 |
| 2026-07-08 | §Harness 门禁：启动服务不强制跑 Harness；改代码/配置后建议 `python harness/run.py --all` |
| 2026-07-08 | §10 Agent 集成 TDD：120 条用例（9 套件）；`agent_integration_cases.py` / `test_meituan_assistant_integration.py`；`agent.C8` |
| 2026-07-09 | §Harness 门禁交叉引用 [`spec/harness_system.md`](harness_system.md) |
| 2026-07-12 | §7.2～7.3：SOUL 运行时改为 `tool_loop`；主 Agent 接入 `prompt_runtime`（`AgentRunner._request_model` 前压缩） |
| 2026-07-23 | §6.1.1：同轮 `ops_evidence_ready` 护栏——agentic_search 有效证据后禁止 find_files/读美团报表绕路；提示词 COT 补强 |
| 2026-07-24 | 钉钉进度文案加 `@{sender_name}`；出站前按 chat_id 反查撤回；增强 processQueryKey 解析与 pending 补撤 |
| 2026-07-24 | 进度撤回：空内容不提前 finalize；刚发送气泡退避重试（防「不是消息的发送者」） |
| 2026-07-24 | ETA：运营/类目问句统一按 agentic_search≈25s 估算；下调 prompt.yaml 各档秒数 |
| 2026-07-24 | 进度文案去掉「预计约 N 秒」，仅保留阶段描述 |
| 2026-07-27 | C3/成文：多片段制表须同行同片段抄录数字；【检索充分】前缀与 anti_hallucination_rules 同步禁跨片段挪数、禁臆造未返回指标 |
| 2026-07-27 | C3：【程序化汇总表】须原样粘贴；成文开场+粘贴表+结论，禁止自填数字 |
| 2026-07-27 | 钉钉 Markdown title：用正文首行替代框架默认 Nanobot Reply（会话列表预览） |
| 2026-07-28 | 入站 QueryType SubAgent：L0∥分类+分型改写；漏斗 context_dep 跳过 L2；模型 qwen-flash→qwen3.5-35b-a3b |
| 2026-08-05 | **启用 memory/MEMORY.md**：`ensure_workspace_memory_files` 种子化长期记忆；配合 Dream 注入 system prompt |
| 2026-08-05 | 会话上下文压缩 C0–C3：`compress_context` / `recall_unloaded_memory`；见 [`spec/context_compress.md`](context_compress.md) |
| 2026-08-06 | **首问加速**：`warmup_backends` 含索引与 SQL schema rerank；RAG/SQL/漏斗共享 bge 单例 + 本地模型锁 |
| 2026-08-07 | Gradio Web：去掉执行过程栏/全新对话/运营问答标签；保留推荐问题回填与可编辑输入卡 |
| 2026-08-07 | Gradio：用户气泡/推荐问题优先单行超宽再折行；发送按钮相对输入框垂直居中 |
| 2026-08-07 | Gradio：用户气泡改 max-content 撑开，去掉 anywhere 导致短句提前折行 |
| 2026-08-07 | Gradio：用户气泡去掉嵌套双 padding，收紧行高与内边距；覆盖 message-content min-height，折叠尾随换行 |
| 2026-08-14 | 死循环加固：question/query 归一、同轮重复 agentic_search 直接 Abort、`max_agent_iterations` 硬顶 |
| 2026-08-14 | Gradio：答案上方可折叠「思考已完成」栏（默认收起，展开灰字步骤）；去掉独立状态行 |
| 2026-08-14 | Gradio：思考箭头改为矢量旋转；发送后立刻上屏用户消息并清空输入框 |
| 2026-08-14 | Gradio：用户上屏与助手推理拆成两步（queue=False → then），消除排队导致的 2～3s 延迟 |
| 2026-08-14 | Gradio：去掉「内容由 AI 生成」；推荐问题与输入区固定页面底部 |
| 2026-08-14 | Gradio：取消对话区内嵌滚动条，改用浏览器页面滚动 |
| 2026-08-14 | Gradio：输入区改为 viewport fixed 悬浮底部，对话随页面滚动不被挡住 |
| 2026-08-14 | Gradio：对话区与悬浮栏统一 760 宽；composer 卡片包裹 chips+输入并 padding 20px |

---

*文档版本：与 [`agent/meituan_assistant.py`](../agent/meituan_assistant.py)、[`agent/nanobot_config.py`](../agent/nanobot_config.py)、[`agent/tools.py`](../agent/tools.py) 当前实现同步。*
