# sql_vanna -- 规格文档 (Specification)

> 本文档是项目的「一等公民」。所有实现代码都是本规格的可执行表达。  
> 修改本文档时必须同步更新 [`data/sql/sql_vanna.py`](../data/sql/sql_vanna.py)、[`config.toml`](../config.toml) 与测试。

## 功能目标

对 `operationsdb` 美团运营订单库提供**自然语言 → SQL → MySQL 查询结果**能力，作为 Agentic Search 的 SQL 子引擎。

| 项目 | 说明 |
| --- | --- |
| 源文件 | [`data/sql/sql_vanna.py`](../data/sql/sql_vanna.py) |
| 核心模式 | **LanceDB 训练 + SQL few-shot 召回 + 紧凑 Prompt 生成 SQL + MySQL 执行** |
| 配置 | [`config.toml`](../config.toml) → `[vanna_sql]`、`business_tables`、`sample_sql_pairs` |
| 交互形式 | Web（Vanna Flask）/ CLI demo / Agent 工具 `query_operations_db` |

**模块边界**：仅连接 MySQL 白名单 4 表，不访问 `美团/` 报表、不调用 rag_qa 向量库。

## 系统架构

```
用户自然语言问题
      |
      v
  LanceDB 召回 SQL 样例（few-shot）
      |
      v
  紧凑 Prompt（schema + 样例 + 业务规则）
      |
      v
  AGICTO LLM 生成 SQL
      |
      v
  MySQL operationsdb（4 张白名单表）
      |
      v
  查询结果（DataFrame / 文本）
```

---

## 1. 数据源与业务表

### 2.1 数据库

| 项目 | 说明 |
|------|------|
| 库名 | `operationsdb` |
| 连接 | `config.toml → vanna_sql`（`db_host` / `db_user` / `db_password` / `db_name`） |
| 默认 | `root@127.0.0.1:3306/operationsdb`，空密码（本地开发） |
| 驱动 | Vanna 执行：`pymysql` 长连接 + `DictCursor`；DDL 拉取：`pymysql` 短连接 |

### 2.2 业务表白名单

仅以下 4 张表允许训练、生成 SQL 与执行查询（`config.toml → business_tables`）：

| 表名 | 说明 | 粒度 |
|------|------|------|
| `order_product_item` | 订单商品明细 | 一单多商品行 |
| `order_after_sales` | 售后订单 | 同一订单可多条售后 |
| `order_problem` | 问题订单 | 一单一行 |
| `data_import_log` | CSV 导入日志 | 按导入批次 |

详细字段与关联规则见 `prompt.yaml → table_documentation`、`sql_prompt_schema` 及 `spec/数据.md`。

### 2.3 表关联规则

| 关联 | 连接键 |
|------|--------|
| 订单 ↔ 售后 | `order_product_item.order_no = order_after_sales.display_order_no` |
| 订单 ↔ 问题单 | `order_product_item.order_no = order_problem.order_no` |
| 三表联查 | `p LEFT JOIN order_after_sales a ... LEFT JOIN order_problem pr ...`，推荐别名 `p/a/pr` |

### 2.4 SQL 样例（few-shot 训练与召回）

`config.toml → sample_sql_pairs` 数组，每项含 `question` + `sql`：

| 样例问题 | 用途 |
|----------|------|
| 按订单号查询商品、售后和问题订单信息 | 三表 LEFT JOIN + 精确订单号 |
| 统计每个城市的订单商品记录数 | 单表 GROUP BY 聚合 |

训练时写入 LanceDB `sql` 表；问答时按问题向量相似度召回，最多注入 **2 条** few-shot（`MAX_SQL_FEW_SHOT = 2`）。

---

## 3. Prompt 与 SQL 生成规范

### 3.1 紧凑 Prompt 策略（当前实现）

问答阶段**不**向 LLM 注入完整 `CREATE TABLE` DDL，也不做 DDL/文档向量检索，以降低 token 消耗：

| 组成部分 | 来源 | 说明 |
|----------|------|------|
| 系统规则 | `build_sql_system_prompt()` | `sql_system_prompt` + 注入日期的 `date_time_rules` |
| 表字段说明 | `get_sql_prompt_schema()` | `prompt.yaml → sql_prompt_schema`（fallback：`table_documentation`） |
| 召回文档（可选） | `doc_list` | 仅 `intermediate_sql` 二次推理时注入中间查询结果 |
| 回复规范 | `get_sql_response_guidelines()` | LIMIT、反幻觉、intermediate_sql 规则 |
| Few-shot | LanceDB 召回 | 最多 2 条 question-sql 对，按 question 去重 |
| 用户问题 | 当前输入 | 最后一条 user 消息 |

`MyVanna.generate_sql()` **重写**父类逻辑：仅调用 `get_similar_question_sql()`，`ddl_list=[]`、`doc_list=[]`。

### 3.2 业务规则（两条路径均注入）

1. 仅允许 4 张业务表，禁止引用其他表。
2. 仅允许 `SELECT`，禁止写操作。
3. 多表关联使用 `LEFT JOIN`，严格按文档关联键。
4. 不得臆造表名/字段名；信息不足须明确说明。
5. 默认 `LIMIT 100`（用户明确要求全部时除外）。
6. 相对日期以运行日 `{current_date}` 为基准推算（`date_time_rules` 注入）。

### 3.3 intermediate_sql 二次推理

当 LLM 回复含 `intermediate_sql` 且 `allow_llm_to_see_data=True` 时：

1. 提取并执行中间 SQL，获取 distinct 值等探查结果。
2. 将结果以 Markdown 表格追加到 `doc_list`，重新组装 Prompt 并再次调用 LLM。
3. 默认 `allow_llm_see_data=false`（`config.toml → vanna_sql.allow_llm_see_data`），未开启时返回英文提示要求开启。

### 3.4 System Prompt 组装

`build_sql_system_prompt()` 顺序：

1. `sql_system_prompt`：角色、业务背景、表清单、关联规则、反幻觉约束。
2. `date_time_rules`：注入 `current_date`、`current_year`。

---

## 4. Embedding 规范

| 项目 | 值 |
|------|-----|
| 模型 | BAAI/bge-m3 |
| 本地路径 | `config.toml → vanna_sql.embedding_model`（默认 `D:/dev/models/BAAI/bge-m3`） |
| 加载方式 | `SentenceTransformer(model_path)` |
| 向量维度 | 1024 |
| 归一化 | `normalize_embeddings=True`（L2 归一化） |
| 检索度量 | LanceDB 向量 search，内积等价余弦相似度 |

**编码对象**：

- 训练：`ddl` 全文、`documentation` 全文、`question+sql` JSON 字符串。
- 问答：用户问题文本（仅用于 `sql` 表 few-shot 召回）。

---

## 5. 向量存储与 LanceDB 架构

### 5.1 总体设计

```mermaid
flowchart TB
    subgraph Train["训练 train_vanna"]
        DDL[MySQL SHOW CREATE TABLE] --> T1[ddl 表]
        DOC[prompt.yaml table_documentation] --> T2[documentation 表]
        PAIRS[config.toml sample_sql_pairs] --> T3[sql 表]
    end

    subgraph Query["问答 generate_sql"]
        Q[用户问题] --> EMB[bge-m3]
        EMB --> T3
        T3 --> FEW[few-shot 最多 2 条]
    end
```

| 组件 | 职责 |
|------|------|
| **LanceDB** | 存储 DDL / 文档 / SQL 样例的 `id / text / vector`；训练写入；问答仅检索 `sql` 表 |
| **训练守卫** | `ensure_trained()` 启动 Web/demo 前检查数据是否过期 |

### 5.2 持久化目录结构

```
data/sql/
├── lancedb_data/
│   ├── ddl/              # CREATE TABLE 语句
│   ├── documentation/    # 业务文档
│   └── sql/              # question-sql JSON
├── vanna_assets/         # Web 中文化静态资源
│   ├── index.html
│   ├── index-35bab439.js
│   ├── index-f228f78f.css
│   └── .assets_manifest
└── sql_vanna.py
```

### 5.3 LanceDB 表结构

三张表结构一致：

| 列名 | 类型 | 说明 |
|------|------|------|
| `id` | string | `deterministic_uuid(content) + 后缀`（`-ddl` / `-doc` / `-sql`） |
| `text` | string | DDL 原文 / 文档全文 / `{"question","sql"}` JSON |
| `vector` | float32[1024] | bge-m3 Embedding |

**id 安全校验**：仅允许 `[a-zA-Z0-9\-]+`，防止 delete 过滤表达式注入。

### 5.4 RAG 召回参数

| 常量 | 值 | 用途 |
|------|-----|------|
| `N_RESULTS_SQL` | 2 | `get_similar_question_sql` 向量检索 top-K |
| `MAX_SQL_FEW_SHOT` | 2 | Prompt 实际注入 few-shot 上限（按 question 去重） |
| `N_RESULTS_DDL` | 2 | 配置保留；**问答阶段不再调用** |
| `N_RESULTS_DOCUMENTATION` | 5 | 配置保留；**问答阶段不再调用** |

---

## 6. 训练流程

### 6.1 全量训练

```mermaid
flowchart TB
    A[fetch_table_ddls] --> B[clear ddl + add_ddl x N]
    C[get_table_documentation] --> D[clear documentation + add_documentation]
    E[get_sample_sql_pairs] --> F[clear sql + add_question_sql x N]
    B & D & F --> G[打印训练统计]
```

**步骤说明**：

1. 从 MySQL 拉取白名单表 `SHOW CREATE TABLE`（缺失表打印警告并跳过）。
2. 按类型**先清空再写入**（`clear_training_data_by_type`），非增量合并。
3. DDL → `ddl` 表；`table_documentation` → `documentation` 表；`sample_sql_pairs` → `sql` 表。
4. 打印总条数与前 10 条预览。

**触发方式**：

- 手动：`python data/sql/sql_vanna.py train`
- 自动：`web` / `demo` 启动前 `ensure_trained()`，若 `is_training_stale()` 为真则自动训练。

### 6.2 训练过期检测（is_training_stale）

| 条件 | 判定 |
|------|------|
| 向量库为空 | 过期 |
| DDL 条数 ≠ 白名单表数量 | 过期 |
| DDL 文本缺少某表名 | 过期 |
| 无 documentation 记录 | 过期 |

**不检测**：`sample_sql_pairs` 内容变更、`table_documentation` / `sql_prompt_schema` 正文变更、Embedding 模型路径变更。

### 6.3 失败与边界

| 场景 | 处理 |
|------|------|
| 业务表在 MySQL 不存在 | 警告日志，跳过该表 DDL |
| LanceDB 表不存在 | 检索返回 `[]`；写入时 `create_table` |
| 非法 record id | `ValueError` |
| 单条 JSON 解析失败（sql 召回） | 跳过该条，继续解析 |

---

## 7. 问答与执行流程

### 7.1 Web 问答（默认路径）

```mermaid
sequenceDiagram
    participant U as 用户浏览器
    participant Flask as ChineseVannaFlaskApp
    participant V as MyVanna
    participant L as LanceDB sql 表
    participant LLM as AGICTO
    participant DB as MySQL

    U->>Flask: POST 自然语言问题
    Flask->>V: generate_sql(question)
    V->>L: get_similar_question_sql
    L-->>V: SQL 样例列表
    V->>V: get_sql_prompt（紧凑模式 + few-shot）
    V->>LLM: submit_prompt
    LLM-->>V: SQL 文本
    V->>V: extract_sql
    V->>DB: run_sql(sql)
    DB-->>V: pd.DataFrame
    V-->>Flask: 结果 JSON
    Flask->>Flask: after_request 中文化 header
    Flask-->>U: 展示 SQL + 结果
```

### 7.2 CLI demo 问答

`query_database(vn, question)` 流程：

1. 读取 `allow_llm_to_see_data` 配置。
2. `vn.generate_sql(question, allow_llm_to_see_data=...)`。
3. `vn.is_sql_valid(sql)` 校验；无效则返回 LLM 原文。
4. `vn.run_sql(sql)` 执行；失败或无结果返回明确错误信息。
5. 成功则输出「执行的 SQL + Markdown 表格」。

默认问题来自 `config.toml → demo.example_question`。

### 7.3 run_sql 行为

- 执行前 `conn.ping(reconnect=True)` 自动重连。
- 成功 → `pd.DataFrame`（列名来自 cursor description）。
- 失败 → `rollback` + 抛 `ValidationError`。
- 空密码：须走 `connect_vanna_to_mysql` 自定义注册（Vanna 内置方法不支持空密码）。

### 7.4 LLM 调用

| 项目 | 值 |
|------|-----|
| 客户端 | `OpenAI`（`build_agicto_client`） |
| 入口 | `MyVanna.submit_prompt` |
| 模型 | `qwen3.7-plus` |
| 温度 | 0.2 |
| 凭证 | 环境变量 `DEV_AGI_API_KEY` / `DEV_AGI_URL` 优先，fallback `config.toml → vanna_sql` |

---

## 8. CLI 接口设计

计划入口：`python data/sql/sql_vanna.py <command> [options]`

### 8.1 子命令

| 子命令 | 功能 | 示例 |
|--------|------|------|
| `web`（默认） | 启动 Vanna Web 界面 | `python data/sql/sql_vanna.py web` |
| `train` | 手动全量训练向量库 | `python data/sql/sql_vanna.py train` |
| `demo` | CLI 示例查询（默认 demo 问题） | `python data/sql/sql_vanna.py demo` |

### 8.2 通用参数

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `--host` | `0.0.0.0` | Web 监听地址 |
| `--port` | `8084` | Web 监听端口 |

### 8.3 启动流程

```
__main__
├── build_vanna()                    # 所有命令共用
│   ├── build_sql_system_prompt()
│   ├── build_agicto_client()
│   ├── MyVanna(config, client)
│   ├── connect_vanna_to_mysql()
│   └── atexit.register(vn.close)
├── [train]  train_vanna(vn)
├── [web]    ensure_trained(vn) → run_web_ui(vn)
└── [demo]   ensure_trained(vn) → query_database(vn, get_demo_example_question())
```

---

## 9. Web 界面与本地化

### 9.1 中文化流程

```mermaid
flowchart LR
    LY[language.yaml] --> BL[build_localized_vanna_js/html]
    VJS[vanna 内置 js_content] --> BL
    BL --> EC[ensure_chinese_vanna_assets]
    EC --> VA[vanna_assets/]
    VA --> APP[ChineseVannaFlaskApp]
    APP --> AR[after_request api_headers 映射]
```

| 步骤 | 行为 |
|------|------|
| 资源指纹 | `_localized_assets_key()`：Vanna JS hash + `language.yaml` mtime |
| 按需重建 | manifest 不一致时重写 js/css/html |
| 文案替换 | `apply_ui_label_replacements`，长字符串优先 |
| API 本地化 | `ChineseVannaFlaskApp.after_request` 映射 JSON `header` 字段 |

### 9.2 Web 配置

| 配置项 | 来源 | 说明 |
|--------|------|------|
| 标题 / 副标题 | `language.yaml → web_ui` | 页面 title、subtitle |
| debug | `vanna_sql.vanna_debug` | Flask debug 模式 |
| allow_llm_to_see_data | `vanna_sql.allow_llm_see_data` | 是否允许 intermediate_sql 探查 |

---

## 10. 配置项

### 10.1 config.toml

```toml
# 业务表白名单（训练 DDL 拉取范围）
business_tables = [
    "order_product_item",
    "order_after_sales",
    "order_problem",
    "data_import_log",
]

# SQL 样例（向量库训练 + few-shot 召回源）
[[sample_sql_pairs]]
question = "..."
sql = "..."

[demo]
example_question = "..."

[vanna_sql]
db_user = "root"
db_password = ""
db_host = "127.0.0.1:3306"
db_name = "operationsdb"
embedding_model = "D:/dev/models/BAAI/bge-m3"
vanna_debug = false
allow_llm_see_data = false
# AGICTO 凭证：环境变量 DEV_AGI_API_KEY、DEV_AGI_URL 优先
```

### 10.2 prompt.yaml（sql 相关节点）

| 节点 | 用途 |
|------|------|
| `table_documentation` | 训练写入 LanceDB documentation 表；`sql_prompt_schema` 缺失时 fallback |
| `sql_prompt_schema` | 问答 Prompt 紧凑表字段说明（**替代完整 DDL 注入**） |
| `sql_system_prompt` | 角色、背景、表关系、反幻觉 |
| `sql_response_guidelines` | SQL 输出格式、LIMIT、intermediate_sql 规则 |
| `date_time_rules` | 日期解析规则，运行时注入 `{current_date}` / `{current_year}` |

### 10.3 language.yaml

| 节点 | 用途 |
|------|------|
| `web_ui.title` / `subtitle` | 页面标题 |
| `web_ui.labels` | 前端英文 → 中文替换映射 |
| `web_ui.api_headers` | API 响应 header 中文化 |

### 10.4 代码内常量（未外置 config）

| 常量 | 值 |
|------|-----|
| `LLM_MODEL` | qwen3.7-plus |
| `LLM_TEMPERATURE` | 0.2 |
| `EMBEDDING_DIM` | 1024 |
| `N_RESULTS_SQL` | 2 |
| `MAX_SQL_FEW_SHOT` | 2 |
| Web 默认端口 | 8084 |

---

## 11. 业务逻辑域与核心方法清单

模块按职责划分为 6 个业务域。

### 11.1 配置加载域

| 方法 | 职责 |
|------|------|
| `load_config()` | 读取 `config.toml`，按 mtime 缓存 |
| `get_vanna_sql_config()` | 返回 `config.toml → vanna_sql` |
| `load_prompts()` | 读取 `prompt.yaml`，按 mtime 缓存 |
| `load_language()` | 读取 `language.yaml`，按 mtime 缓存 |
| `get_business_tables()` | 返回 `config.toml → business_tables` |
| `get_sample_sql_pairs()` | 返回 `config.toml → sample_sql_pairs` |
| `get_demo_example_question()` | 返回 `config.toml → demo.example_question` |
| `get_agicto_credentials()` | 环境变量 + config fallback，`@lru_cache` |
| `require_agicto_credentials()` | 凭证校验，缺失抛 `ValueError` |
| `get_mysql_connection_params()` | 汇总 MySQL 连接参数 |
| `get_embedding_model()` / `get_web_debug()` / `get_allow_llm_to_see_data()` | 读取 vanna_sql 子项 |

### 11.2 提示词构建域

| 方法 | 职责 |
|------|------|
| `build_sql_system_prompt()` | 系统 prompt + 日期规则注入 |
| `get_sql_prompt_schema()` | 紧凑表结构（优先 `sql_prompt_schema`） |
| `get_sql_response_guidelines()` | SQL 回复规范 |
| `get_table_documentation()` | 业务文档全文（训练用） |
| `MyVanna.get_sql_prompt()` | 紧凑 Prompt + few-shot 消息列表组装 |
| `MyVanna.generate_sql()` | 仅 SQL 样例召回，跳过 DDL/文档检索 |

### 11.3 向量训练与 RAG 域

| 方法 | 职责 |
|------|------|
| `LanceDB_VectorStore` | LanceDB 连接、Embedding、增删查 |
| `add_ddl` / `add_documentation` / `add_question_sql` | 训练写入 |
| `get_similar_question_sql` | 问答时 SQL few-shot 召回 |
| `get_related_ddl` / `get_related_documentation` | 保留接口；**当前 generate_sql 不调用** |
| `get_training_data` / `remove_training_data` | 训练数据导出与按 id 删除 |
| `train_vanna()` | 全量训练入口 |
| `ensure_trained()` / `is_training_stale()` | 启动守卫 |
| `clear_training_data_by_type()` | 按类型清空 |

### 11.4 MySQL 与 LLM 域

| 方法 | 职责 |
|------|------|
| `fetch_table_ddls()` | 从 MySQL 拉取白名单表 DDL |
| `connect_vanna_to_mysql()` | 注册 `run_sql` 闭包与 dialect |
| `build_agicto_client()` | OpenAI 兼容 AGICTO 客户端 |
| `MyVanna.submit_prompt()` | LLM 调用 |
| `query_database()` | CLI demo：generate_sql → run_sql → 格式化输出 |

### 11.5 Web 界面与本地化域

| 方法 / 类 | 职责 |
|-----------|------|
| `ensure_chinese_vanna_assets()` | 写入/校验 vanna_assets |
| `build_localized_vanna_js()` / `build_localized_vanna_html()` | 中文化静态资源 |
| `apply_ui_label_replacements()` | 批量文案替换 |
| `ChineseVannaFlaskApp` | Flask 子类，API header 中文化 |
| `run_web_ui()` | 启动 Web 服务 |

### 11.6 工厂与生命周期

| 方法 | 职责 |
|------|------|
| `build_vanna()` | 组装 config / client / MyVanna / MySQL 连接 |
| `MyVanna.close()` | 释放 pymysql 连接 |
| `atexit.register(vn.close)` | 进程退出时清理 |

### 11.7 方法调用关系

```mermaid
flowchart TB
    CLI[run_cli __main__] --> BV[build_vanna]
    CLI --> Train[train_vanna]
    CLI --> Web[ensure_trained → run_web_ui]
    CLI --> Demo[ensure_trained → query_database]

    BV --> MV[MyVanna]
    BV --> MY[connect_vanna_to_mysql]

    Train --> DDL[fetch_table_ddls]
    Train --> ADD[add_ddl / add_documentation / add_question_sql]

    Web --> GEN[generate_sql]
    Demo --> GEN
    GEN --> RAG[get_similar_question_sql]
    GEN --> PROMPT[get_sql_prompt]
    PROMPT --> LLM[submit_prompt]
    GEN --> SQL[run_sql]

    Web --> CFA[ChineseVannaFlaskApp]
```

---

## 12. 类继承关系

```mermaid
classDiagram
    class VannaBase {
        <<vanna.legacy>>
        extract_sql()
        add_documentation_to_prompt()
        is_sql_valid()
    }
    class OpenAI_Chat {
        <<vanna.legacy>>
        client
        temperature
        system_message()
        user_message()
    }
    class LanceDB_VectorStore {
        +db: lancedb
        +embedding_model
        +generate_embedding()
        +add_ddl/sql/documentation()
        +get_similar_question_sql()
        -_search_table()
        -_upsert_record()
    }
    class MyVanna {
        +close()
        +submit_prompt()
        +get_sql_prompt()
        +generate_sql()
        +run_sql
    }
    class VannaFlaskApp {
        <<vanna.legacy>>
        run()
    }
    class ChineseVannaFlaskApp {
        after_request localize_api_headers
    }

    VannaBase <|-- LanceDB_VectorStore
    OpenAI_Chat <|-- MyVanna
    LanceDB_VectorStore <|-- MyVanna
    VannaFlaskApp <|-- ChineseVannaFlaskApp
    MyVanna <-- ChineseVannaFlaskApp : 持有 vn 实例
```

---

## 13. 错误与边界行为

| 场景 | 行为 |
|------|------|
| AGICTO 凭证缺失 | `ValueError`，指明缺失环境变量名 |
| 业务表在 MySQL 不存在 | 警告日志，跳过该表 DDL |
| SQL 执行失败 | pymysql 错误 → `ValidationError`；demo 返回错误 + SQL 原文 |
| SQL 无效 / 无法生成 | demo 返回 LLM 原文与提示 |
| 查询无结果 | demo 返回「查询无结果」+ SQL |
| LanceDB 表不存在 | 检索返回 `[]` |
| 非法 record id | `ValueError` |
| Prompt 为空 | `ValueError` |
| Windows 控制台中文 | `stdout.reconfigure(encoding="utf-8")` |

---

## 14. 关键设计决策

| 决策 | 理由 |
|------|------|
| 紧凑 Prompt + sql_prompt_schema | 完整 DDL  token 过大；字段摘要 + 业务规则足够生成 SQL |
| 问答仅召回 SQL few-shot | DDL/文档已在 Prompt 静态注入或训练备用；减少检索延迟与 Prompt 膨胀 |
| 训练仍写入 DDL + documentation | 保留 Vanna 训练数据完整性；Web 界面「训练数据」管理仍可用 |
| 移除 LangChain Agent | 统一 Vanna 链路，降低依赖与双路径维护成本 |
| config.toml 管表名单与样例 | 结构化配置与长文本 prompt 分离（TOML + YAML） |
| pymysql 长连接 + ping 重连 | Web 长驻进程稳定执行 SQL |
| 中文化 vanna_assets | 不 fork Vanna 前端，运行时替换文案与 API header |
| 凭证环境变量优先 | 与 `at/DEV_AGI进行LLM请求.py`、rag_qa 保持一致 |

---

## 15. 依赖与环境

| 依赖 | 用途 |
|------|------|
| `vanna`（legacy） | VannaBase、Flask Web、OpenAI_Chat |
| `lancedb` | 向量表存储 |
| `sentence-transformers` | bge-m3 Embedding |
| `pymysql` | MySQL 连接与 SQL 执行 |
| `pandas` | 查询结果 DataFrame |
| `openai` | AGICTO 兼容 LLM 客户端 |
| `pyyaml` / `tomllib` | prompt.yaml / config.toml 加载 |
| `numpy` | 向量 search |

**模型文件**：

| 模型 | 路径 |
|------|------|
| bge-m3 | `D:/dev/models/BAAI/bge-m3`（可 config 覆盖） |

---

## 16. 相关文件索引

```text
OperationsAgnet/
├── config.toml              # business_tables、sample_sql_pairs、vanna_sql
├── prompt.yaml              # sql_system_prompt、sql_prompt_schema、table_documentation
├── language.yaml            # Web 中文化
├── data/sql/
│   ├── sql_vanna.py         # 本规格对应源码
│   ├── lancedb_data/        # 向量库（运行时）
│   └── vanna_assets/        # Web 静态资源（运行时）
└── spec/
    ├── 数据.md              # MySQL 表字段与数据来源说明
    └── sql_vanna.md         # 本文件
```

---

## 16. 约束条件 (Constraints)

### C1: 表白名单
- 仅 `business_tables` 配置的 4 张表允许训练、生成 SQL 与执行

### C2: 只读查询
- 生成的 SQL 必须为 SELECT；禁止 INSERT/UPDATE/DELETE/DROP

### C3: 订单号联查
- 三表 JOIN 须以 `order_no` / `display_order_no` 为键，见 [`spec/数据.md`](数据.md)

### C4: 紧凑 Prompt
- Web/CLI 统一走 Vanna `generate_sql` + `submit_prompt`，禁止回退 LangChain Agent 双路径

### C5: 凭证
- LLM 凭证优先环境变量 `DEV_AGI_API_KEY`、`DEV_AGI_URL`

### C6: allow_llm_see_data
- 默认 `false`；仅当配置显式开启时 LLM 可见查询结果样本

---

## Harness 门禁（Guides + Sensors）

> 全局 Harness 规格：[`spec/harness_system.md`](harness_system.md)。全局注册表：[`harness/registry.yaml`](../harness/registry.yaml)。

### 本模块约束（Inform）

| 约束 ID | 标题 | Harness 测试类 / Lint |
| --- | --- | --- |
| `sql_vanna.C1` | 表白名单 | `TestSqlVanna_C1_TableWhitelist` |
| `sql_vanna.C2` | 只读 SELECT | `TestSqlVanna_C2_Readonly`；[`harness/verify/sql_vanna.py`](../harness/verify/sql_vanna.py) `assert_readonly_sql` |
| `sql_vanna.C3`～`C6` | 订单号联查、紧凑 Prompt、凭证、allow_llm_see_data | `tests/test_harness_verify_sql.py` |

Constrain Lint：禁止 LangChain SQL Agent 双路径（C4）；`run_sql` 执行前强制只读校验（C2）。

### 何时跑 Harness

| 场景 | 命令 |
| --- | --- |
| 修改 `sql_vanna.py` / `[vanna_sql]` / SQL 相关 prompt 后 | `python harness/run.py --all` |
| 仅 SQL 约束快速验证 | `python -m pytest tests/test_harness_verify_sql.py tests/test_config_prompt_split.py -q` |
| 日常启动 Web 助手或 `sql_vanna web` | **不强制**跑 Harness |

---

## 17. 变更记录

| 日期 | 说明 |
|------|------|
| 2026-06-25 | 初版：Vanna + LanceDB + 双路径（Web Vanna / Demo LangChain Agent） |
| 2026-06-29 | 对齐 `rag_qa.md` 规格结构重写；移除 LangChain Agent，统一 Vanna 单路径 |
| 2026-06-29 | 配置改为 `config.toml`；`business_tables` / `sample_sql_pairs` 外置 TOML |
| 2026-06-29 | 紧凑 Prompt：`sql_prompt_schema` 替代 DDL 注入；`generate_sql` 仅召回 SQL few-shot |
| 2026-06-29 | MySQL 连接改读 `config.toml → vanna_sql`；AGICTO 凭证环境变量优先 |
| 2026-06-29 | `N_RESULTS_SQL=2`、`MAX_SQL_FEW_SHOT=2`；`query_database` 走 Vanna 原生链路 |
| 2026-07-08 | §Harness 门禁：`run_sql` 前 `assert_readonly_sql`；C1～C6 注册 registry |

---

*文档版本：与 `data/sql/sql_vanna.py` 当前实现（约 965 行）同步。*
