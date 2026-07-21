# OperationsAgnet

外卖运营 AI 助手，面向美团平台导出的运营报表与订单数据，提供自然语言问答能力。

核心能力：

- **知识库 RAG**：对 `美团/` 目录下的 CSV / XLSX / MD 报表进行向量检索与问答
- **订单库 SQL**：对 MySQL `operationsdb` 进行自然语言转 SQL 查询
- **Agentic Search**：LangGraph 编排、结构化双轨改写、多轮检索、RAG + SQL 跨源融合
- **统一助手**：基于 nanobot 的 CLI / Gradio / 钉钉 Gateway，整合上述能力
- **COT 推理协议**：主 Agent 8 步内部思考 + agentic_search 结构化改写 C1～C6（规格见 `spec/cot_protocol.md`）

默认业务门店：鲸条甄选超市（大居店）（店铺 ID：29800447，城市：上海）

---

## 环境要求


| 项目     | 说明                                                                                      |
| ------ | --------------------------------------------------------------------------------------- |
| 操作系统   | Windows / Linux（开发环境为 Windows）                                                          |
| Python | 3.11 及以上（nanobot-ai 要求 3.11+；代码使用 3.10+ 类型注解）                                           |
| MySQL  | 5.7+ / 8.0，本地或远程均可，需创建 `operationsdb` 数据库                                               |
| 本地模型   | `bge-m3`（Embedding）、`bge-reranker-base`（Rerank），路径在 `config.toml` 中配置                   |
| LLM 接口 | AGICTO OpenAI 兼容接口（模型默认 `qwen3.7-plus`）                                                 |
| 可选 GPU | Faiss GPU 加速（`config.toml` 中 `use_faiss_gpu = true`）；无 GPU 时可改为 `false` 并使用 `faiss-cpu` |


---



## 快速开始



### 1. 克隆与安装依赖

```powershell
cd OperationsAgnet
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
pip install pymysql vanna -i https://pypi.tuna.tsinghua.edu.cn/simple
```

> `requirements.txt` 中未列出 `pymysql`、`vanna`，但 `data/sql/sql_vanna.py` 与 `data/import_order_data_to_mysql.py` 依赖它们，需单独安装。



### 2. 配置环境变量

**LLM 接口（必填，所有涉及大模型的模块共用）：**

```powershell
$env:DEV_AGI_API_KEY = "你的 API Key"
$env:DEV_AGI_URL = "https://你的 AGICTO 接口地址/v1"
```

参考示例：`at/DEV_AGI进行LLM请求.py`

**MySQL（订单库导入与 SQL 查询需要）：**

```powershell
$env:MYSQL_HOST = "127.0.0.1"
$env:MYSQL_PORT = "3306"
$env:MYSQL_USER = "root"
$env:MYSQL_PASSWORD = "你的密码"
$env:MYSQL_DATABASE = "operationsdb"
```

未设置时，`import_order_data_to_mysql.py` 默认连接 `127.0.0.1:3306`，用户 `root`，空密码，库名 `operationsdb`。

### 3. 修改配置文件

编辑项目根目录 `config.toml`：

- `[rag_qa]`：`embedding_model`、`rerank_model` 改为本机模型路径
- `[vanna_sql]`：`db_user`、`db_password`、`db_host`、`db_name` 与 MySQL 一致
- `[rag_qa]`：`scan_root`、`build_stages` 确认与本地 `美团/` 数据目录结构匹配
- `[nanobot_agent]`：`workspace`、`gradio_host`、`gradio_port`、`gateway_port` 等助手运行时参数
- `[nanobot_agent.dingtalk]`：钉钉 Stream 机器人（`enabled`、`client_id`、`allow_from`、`group_user_isolation`）

提示词在 `prompt.yaml`（长文本 prompt，含 `operations_agent.cot_protocol`）和 `language.yaml`（Vanna Web 界面文案）中维护，一般无需改动即可运行。

### 4. 准备数据

**报表数据（RAG 知识库）：**

将美团平台导出的报表放入项目根目录 `美团/` 下，典型结构：

```
美团/
├── 商品列表.xlsx
├── 商品数据/
│   ├── 商品分类销售/    # .md 类目热销榜
│   └── 商品销售/        # .csv 商品热销
├── 交易数据/
│   ├── 门店成交明细/
│   └── 门店财务明细/
├── 流量数据/
│   ├── 门店流量明细/
│   └── 流量渠道明细/
├── 服务数据/
│   └── 评价数据/
└── 订单数据/            # 仅用于导入 MySQL，不参与 RAG 建库
    ├── 商品数据/
    ├── 售后订单数据/
    └── 问题订单数据/
```

**订单数据（MySQL）：**

```powershell
# 先创建数据库
mysql -u root -p -e "CREATE DATABASE IF NOT EXISTS operationsdb DEFAULT CHARSET utf8mb4;"

# 导入 CSV 到 MySQL（自动建表、去重、记录导入日志）
python data/import_order_data_to_mysql.py
```



### 5. 构建向量索引

```powershell
# RAG 知识库建库（首次较慢，需加载 bge-m3；支持分阶段断点续建）
python data/rag/rag_qa.py build --stages

# 新增月份报表后：按阶段追加或强制重建该阶段
python data/rag/rag_qa.py build --stage "美团/商品数据/商品销售" --force-stage

# 查看索引统计
python data/rag/rag_qa.py stats

# SQL 向量库训练（首次使用 sql_vanna 前执行）
python data/sql/sql_vanna.py train
```

**数据隔离说明**：RAG 索引（`data/rag/`）与 MySQL 订单库相互独立；RAG 扫描 `美团/` 报表并**排除** `美团/订单数据/`；订单 CSV 仅通过 `import_order_data_to_mysql.py` 写入 MySQL。两类 LanceDB（`data/rag/lancedb_data` 与 `data/sql/lancedb_data`）用途不同，互不混用。

### 6. 启动主助手（推荐入口）

> **Harness 门禁**：启动 Web / Gateway / CLI **不强制**先跑 Harness。改代码、改配置、导入数据或发布前，建议执行 `python harness/run.py --all`（详见下文 [Harness 质量门禁](#harness-质量门禁)）。

```powershell
# 命令行模式
python agent/meituan_assistant.py --mode cli

# 浏览器 Gradio 界面（默认 http://127.0.0.1:7860）
python agent/meituan_assistant.py --mode web

# 钉钉等 IM 通道（nanobot gateway，默认健康检查 http://127.0.0.1:18790/health）
python agent/meituan_assistant.py --mode gateway

# 加快启动：跳过 Rerank 预热或 SQL 预热
python agent/meituan_assistant.py --mode web --no-rerank-warmup --skip-sql-warmup
python agent/meituan_assistant.py --mode gateway --no-rerank-warmup --skip-sql-warmup
```

**钉钉 Gateway 额外配置**（`config.toml` → `[nanobot_agent.dingtalk]`）：

- `enabled = true` 开启通道
- `client_id` / `client_secret`：钉钉应用凭证（`client_secret` 优先读环境变量 `DINGTALK_CLIENT_SECRET`）
- `allow_from`：允许对话的钉钉用户 ID 列表
- `group_user_isolation = true`：群聊内按成员隔离会话与忙时锁（不同成员可并行提问）

群聊回复支持引用原问题（Markdown `>` 块）；同一成员连发时返回带预计剩余秒数的忙时提示（`prompt.yaml` → `dingtalk_busy_reply`）。

---



## 各模块独立启动

除主助手外，各子模块也可单独运行，便于调试：


| 模块           | 路径                                   | 启动命令                                                         |
| ------------ | ------------------------------------ | ------------------------------------------------------------ |
| RAG 知识库问答    | `data/rag/rag_qa.py`                 | `python data/rag/rag_qa.py chat`                             |
| RAG 单次提问     | `data/rag/rag_qa.py`                 | `python data/rag/rag_qa.py ask "4月胶带胶水类目销售额"`                |
| RAG 仅检索      | `data/rag/rag_qa.py`                 | `python data/rag/rag_qa.py search "门店曝光人数"`                  |
| RAG 索引统计     | `data/rag/rag_qa.py`                 | `python data/rag/rag_qa.py stats`                            |
| SQL 智能查询 Web | `data/sql/sql_vanna.py`              | `python data/sql/sql_vanna.py web`（默认 `http://0.0.0.0:8084`） |
| SQL 命令行示例    | `data/sql/sql_vanna.py`              | `python data/sql/sql_vanna.py demo`                          |
| 订单 CSV 导入    | `data/import_order_data_to_mysql.py` | `python data/import_order_data_to_mysql.py`                  |


---



## 项目结构

```
OperationsAgnet/
├── agent/                          # AI 助手与编排层
│   ├── meituan_assistant.py        # 主入口：CLI / Gradio / 钉钉 Gateway
│   ├── nanobot_config.py           # config.toml -> nanobot 配置与 SOUL.md 生成
│   ├── nanobot_config.json         # 运行时生成（勿手改，由 nanobot_config.py 写入）
│   ├── agentic_search.py           # Agentic Search（LangGraph + 结构化双轨改写）
│   ├── tools.py                    # nanobot 业务工具与钉钉忙时/引用回复
│   ├── nanobot_workspace/          # nanobot 工作区（SOUL.md、会话、cron 等）
│   └── webui/                      # Gradio 辅助（如 token 用量统计）
├── data/                           # 数据处理与检索层
│   ├── rag/
│   │   ├── rag_qa.py               # 知识库 RAG（扫描、建库、检索、问答）
│   │   ├── lancedb_data/           # RAG LanceDB 向量数据
│   │   └── faiss_index/            # RAG Faiss 索引
│   ├── sql/
│   │   ├── sql_vanna.py            # Vanna + LanceDB 自然语言 SQL
│   │   └── lancedb_data/           # SQL 样例向量数据
│   ├── read_common.py              # 数据清洗公共工具
│   ├── read_product_list.py        # 商品列表 Excel 清洗
│   ├── read_category_sales.py      # 类目销售 MD 清洗
│   ├── read_order_product_data.py  # 订单商品 CSV 清洗
│   ├── read_after_sales_order_data.py  # 售后订单 CSV 清洗
│   ├── read_review_data.py         # 评价数据清洗
│   ├── read_store_finance_detail.py    # 门店财务明细清洗
│   ├── read_store_transaction_detail.py # 门店成交明细清洗
│   ├── read_store_traffic_detail.py    # 门店流量明细清洗
│   ├── read_traffic_channel_detail.py  # 流量渠道明细清洗
│   └── import_order_data_to_mysql.py   # 订单 CSV 批量导入 MySQL
├── 美团/                           # 美团平台导出原始报表（需自行放置）
├── at/                             # 开发调试脚本（非主流程）
│   ├── DEV_AGI进行LLM请求.py       # LLM 接口调用示例
│   └── sql_vanna.py                # 早期 LangChain SQL Agent 实验（已弃用）
├── spec/                           # 模块设计规格文档
│   ├── rag_qa.md
│   ├── sql_vanna.md
│   ├── agentic_search.md
│   ├── cot_protocol.md             # COT 推理协议终稿（主 Agent + 结构化改写）
│   ├── agent.md
│   ├── data_cleaning.md
│   ├── 数据.md
│   ├── harness_system.md           # Harness 全局规格（Inform/Constrain/Verify）
│   └── Harness改造方案.md          # Harness 方案背景（非运行时规格）
├── harness/                        # Harness 门禁（Inform → Constrain → Verify）
│   ├── registry.yaml               # 43 条 C 约束注册表
│   ├── constrain.py                # 项目结构 Lint
│   ├── run.py                      # 统一门禁入口
│   └── verify/                     # 各领域 Validator
├── tests/                          # 单元/集成测试（含 test_harness_*、6 月导入回归）
├── config.toml                     # 运行时配置（数据库、模型路径、检索参数等）
├── prompt.yaml                     # 提示词配置（RAG / SQL / Agent / Agentic Search）
├── language.yaml                   # Vanna Web 界面中文文案
├── requirements.txt                # Python 依赖
└── pytest.ini                      # 测试配置
```

---



## 模块说明



### `agent/meituan_assistant.py` — 主助手入口

基于 [nanobot](https://github.com/HKUDS/nanobot) Python SDK 的统一问答入口，注册三个业务工具：

- `agentic_search`：智能跨源检索（推荐）
- `search_native_rag`：直接检索知识库
- `query_operations_db`：直接查询订单库

支持三种运行模式：


| 模式      | 命令               | 说明                    |
| ------- | ---------------- | --------------------- |
| CLI     | `--mode cli`     | 命令行多轮对话               |
| Web     | `--mode web`     | Gradio 界面，含执行过程 Trace |
| Gateway | `--mode gateway` | 钉钉 Stream 等 IM 通道     |


系统提示词由 `prompt.yaml` → `operations_agent`（含 `cot_protocol`）经 `nanobot_config.build_system_prompt()` 写入 `agent/nanobot_workspace/SOUL.md`。Gateway 模式额外 patch 钉钉忙时回复、群聊引用格式与按成员会话隔离。

### `agent/nanobot_config.py` — nanobot 配置桥接

从 `config.toml` 与环境变量生成 `agent/nanobot_config.json`，维护 nanobot workspace，并将 `operations_agent`（反幻觉、日期规则、文风、`cot_protocol`）组装为 `SOUL.md`。

### `agent/agentic_search.py` — Agentic Search 编排器

对用户问题执行 **LangGraph 状态图**编排：结构化双轨改写（`rag_query` / `sql_query`，内部 COT C1～C6）→ 意图规则仲裁 → normalize 补全 → 双轨子任务 → RAG 多轮扩展 / SQL 精炼 → 证据融合与 Trace。

配置见 `config.toml` → `[agentic_search]`（`structured_rewrite`、`langgraph_enabled`、`normalize_rewrite` 等）。行为规格见 `spec/agentic_search.md`；COT 终稿见 `spec/cot_protocol.md`。

### `agent/tools.py` — 工具注册层

将 `data/rag/rag_qa.py` 与 `data/sql/sql_vanna.py` 封装为 nanobot 工具；启动时预热模型与数据库连接。钉钉相关：`dingtalk_busy_scope_key`、忙时 ETA 回复、群聊引用块格式化（`prompt.yaml` → `dingtalk_*`）。

### `data/rag/rag_qa.py` — 知识库 RAG

扫描 `美团/` 下报表文件，经层次切片、BM25 + Faiss 混合检索、bge-reranker 重排后，调用 LLM 生成答案。不连接 MySQL。

子命令：`build`（建库）、`ask`（单次问答）、`chat`（交互）、`search`（仅检索）、`stats`（统计）、`delete-stage`（删除指定阶段索引）。

### `data/sql/sql_vanna.py` — 订单库 SQL 智能体

基于 Vanna + LanceDB + bge-m3，对 `operationsdb` 四张业务表进行自然语言 SQL 查询。不访问 `美团/` 报表文件。

子命令：`web`（Web 界面）、`train`（训练向量库）、`demo`（命令行示例）。

业务表白名单（`config.toml` → `business_tables`）：


| 表名                   | 说明       |
| -------------------- | -------- |
| `order_product_item` | 订单商品明细   |
| `order_after_sales`  | 售后订单     |
| `order_problem`      | 问题订单     |
| `data_import_log`    | CSV 导入日志 |




### `data/read_*.py` — 数据清洗脚本

对各类美团导出文件进行编码检测、空列删除、格式标准化等清洗，供人工核对或作为 RAG 建库前的数据预处理。各脚本均可直接 `python data/read_xxx.py` 运行。

### `data/import_order_data_to_mysql.py` — 订单数据导入

扫描 `美团/订单数据/` 下 CSV，清洗后批量写入 MySQL，支持按文件 MD5 去重与 `data_import_log` 记录。

### `at/` — 开发调试

`DEV_AGI进行LLM请求.py` 为 LLM 环境变量配置参考；`at/sql_vanna.py` 为早期 LangChain 方案，**非当前主流程**。

### `spec/` — 设计文档

各模块的详细行为规格，实现变更时可对照阅读。

### `tests/` — 测试



#### Harness 质量门禁

项目采用 **Guides + Sensors** 闭环（Inform → Constrain → Verify），入口为 `[harness/run.py](harness/run.py)`。全局规格见 `[spec/harness_system.md](spec/harness_system.md)`；约束注册见 `[harness/registry.yaml](harness/registry.yaml)`；各模块细则见对应 `spec/*.md` 的 **Harness 门禁** 小节。


| 场景                                     | 是否必跑   | 命令                                                        |
| -------------------------------------- | ------ | --------------------------------------------------------- |
| 日常启动 Web / Gateway / CLI               | **否**  | 直接 `python agent/meituan_assistant.py --mode web|gateway` |
| 修改 agent / rag / sql / prompt / spec 后 | **建议** | `python harness/run.py --all`                             |
| 数据清洗、建库、MySQL 导入后                      | **建议** | `python harness/run.py --all`；全链路再加 `--integration`       |
| 提交 PR / 上线前                            | **建议** | `python harness/run.py --all --integration`               |
| 仅快速自检（秒级结构检查）                          | 可选     | `python harness/run.py --lint`                            |
| 仅 Harness 约束测试（~15 秒）                  | 可选     | `python harness/run.py --verify`                          |


`--all` 包含：Constrain Lint（`harness/constrain.py`）→ Harness Verify 测试（`tests/test_harness_*.py`）→ 全项目单元 pytest（`-m "not integration"`）。

#### pytest 命令

```powershell
# 运行全部测试
pytest

# 仅单元测试（不含需加载模型的集成测试）
pytest -m "not integration"

# Agentic Search / LangGraph 单元测试
python -m pytest tests/test_langgraph_search_*.py tests/test_agentic_search.py -v -m "not integration"

# RAG 切片准确性集成（需已 build 索引）
python -m pytest tests/test_rag_qa_integration.py -v -m integration

# 6 月数据导入回归（MySQL 订单 + RAG 向量库 + 4–5 月历史不受影响）
python -m pytest tests/test_june_data_integration.py -v

# Agentic Search 全链路集成（需 DEV_AGI 凭证 + RAG build + MySQL）
pytest -m integration
```

主要测试文件：


| 文件                                                  | 说明                                                |
| --------------------------------------------------- | ------------------------------------------------- |
| `test_langgraph_search_*.py`                        | Agentic Search 编排、SQS 防假通过                        |
| `test_rag_qa_*.py`                                  | RAG 扫描/切片/检索/集成（24 条切片用例）                         |
| `test_june_data_integration.py`                     | 6 月 MySQL + RAG 导入与历史回归（15 条）                     |
| `june_data_cases.py` / `rag_integration_helpers.py` | 6 月用例常量与共享断言                                      |
| `test_meituan_assistant_tools.py`                   | nanobot 配置、SOUL、钉钉文案                              |
| `test_harness_*.py`                                 | Harness C 约束 Verify（与 `harness/registry.yaml` 对齐） |


---



## 配置项说明



### 环境变量


| 变量                       | 必填  | 说明                                               |
| ------------------------ | --- | ------------------------------------------------ |
| `DEV_AGI_API_KEY`        | 是   | AGICTO LLM API Key                               |
| `DEV_AGI_URL`            | 是   | AGICTO OpenAI 兼容接口 Base URL                      |
| `MYSQL_HOST`             | 否   | MySQL 主机，默认 `127.0.0.1`                          |
| `MYSQL_PORT`             | 否   | MySQL 端口，默认 `3306`                               |
| `MYSQL_USER`             | 否   | MySQL 用户，默认 `root`                               |
| `MYSQL_PASSWORD`         | 否   | MySQL 密码，默认空                                     |
| `MYSQL_DATABASE`         | 否   | 数据库名，默认 `operationsdb`                           |
| `DINGTALK_CLIENT_SECRET` | 否   | 钉钉应用 Secret，优先于 `config.toml` 中的 `client_secret` |




### `config.toml` 主要节点


| 节点                         | 说明                                                               |
| -------------------------- | ---------------------------------------------------------------- |
| `business_tables`          | SQL 模块允许查询的业务表白名单                                                |
| `sample_sql_pairs`         | SQL few-shot 样例（问题 + SQL）                                        |
| `[demo]`                   | SQL demo 默认示例问题                                                  |
| `[rag_qa]`                 | Embedding/Rerank 模型路径、检索参数、建库目录、LLM 模型名                          |
| `[rag_qa.store]`           | 默认门店名称、ID、城市                                                     |
| `[agentic_search]`         | 多轮检索次数、Rerank 阈值、并行策略、`structured_rewrite` / `normalize_rewrite` |
| `[nanobot_agent]`          | workspace、Gradio/Gateway 端口、`max_concurrent_requests`            |
| `[nanobot_agent.dingtalk]` | 钉钉 Stream 开关、凭证、`allow_from`、`group_user_isolation`              |
| `[vanna_sql]`              | MySQL 连接、Embedding 模型、调试开关                                       |




### `prompt.yaml` 主要节点


| 节点                                        | 对应模块                              |
| ----------------------------------------- | --------------------------------- |
| `rag_qa`                                  | 知识库问答系统提示词                        |
| `table_documentation`                     | SQL 模块数据库说明                       |
| `sql_system_prompt` / `sql_prompt_schema` | SQL 生成提示词                         |
| `operations_agent`                        | 主助手系统提示词、`cot_protocol`、工具描述、钉钉文案 |
| `agentic_search`                          | 结构化改写（COT + JSON）、RAG 扩展、SQL 精炼   |


---



## 架构概览

```
用户（CLI / Gradio / 钉钉）
    │
    ▼
meituan_assistant.py (nanobot AgentLoop)
    │  SOUL.md ← prompt.yaml (cot_protocol + 工具路由)
    │
    ├── agentic_search ──┬── LangGraph 编排
    │                    │     structured_rewrite (C1～C6 → JSON)
    │                    │     → RAG 循环 / SQL 循环 → fuse + Trace
    │                    ├── rag_qa (Faiss + LanceDB + Rerank)
    │                    └── sql_vanna (Vanna + MySQL)
    │
    ├── search_native_rag ──► rag_qa
    │
    └── query_operations_db ──► sql_vanna ──► MySQL operationsdb
```

- **配置分离**：`config.toml` 管运行时参数，`prompt.yaml` 管长文本提示词
- **规格分离**：`spec/agentic_search.md` 编排行为，`spec/cot_protocol.md` COT 终稿与端到端协作流程
- **数据分离**：`美团/` 报表走 RAG 向量库；订单 CSV 导入 MySQL 后走 SQL 查询
- **向量库分离**：`data/rag/lancedb_data` 与 `data/sql/lancedb_data` 相互独立
- **Harness 门禁**：全局规格 `[spec/harness_system.md](spec/harness_system.md)`；`harness/registry.yaml` 注册 43 条 C 约束；`python harness/run.py --all` 为开发/发布前质量检查（启动服务不强制）

---



## 常见问题

**启动报缺少** `DEV_AGI_API_KEY` **或** `DEV_AGI_URL`

先设置 LLM 环境变量，参考 `at/DEV_AGI进行LLM请求.py`。

**RAG 检索无结果**

确认已执行 `python data/rag/rag_qa.py build --stages`，且 `config.toml` 中 `scan_root`、`build_stages` 与本地 `美团/` 目录一致。新增月份文件后需对该阶段重新 `build --stage ... --force-stage` 或增量建库。

**验证 6 月数据是否导入正常**

```powershell
python -m pytest tests/test_june_data_integration.py -v
```

通过即表示 6 月 MySQL 与 RAG 均已就绪，且 4–5 月历史数据未被破坏。

**SQL 查询失败**

1. 确认 MySQL 已启动且 `operationsdb` 有数据（先运行 `import_order_data_to_mysql.py`）
2. 确认已执行 `python data/sql/sql_vanna.py train`
3. 检查 `config.toml` 中 `[vanna_sql]` 数据库配置

**内存不足（建库 OOM）**

将 `config.toml` 中 `[rag_qa].batch_size` 从 `128` 调低至 `64`。

**无 GPU**

将 `[rag_qa].use_faiss_gpu` 设为 `false`，并确保安装 `faiss-cpu`（已在 `requirements.txt` 中）。

**钉钉 Gateway 无回复或日志错乱**

确认仅有一个 gateway 进程在运行（端口 `18790` 独占）。多实例会争抢钉钉 Stream 连接。重启前先结束旧进程。