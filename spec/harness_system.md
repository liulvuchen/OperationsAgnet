# harness_system -- 规格文档 (Specification)

> 本文档是 **Harness 质量门禁** 的一等公民规格。  
> 实现入口：[`harness/run.py`](../harness/run.py)；约束注册：[`harness/registry.yaml`](../harness/registry.yaml)。  
> 各业务模块的 C 约束细则仍写在对应 `spec/*.md`；本文描述 **Inform → Constrain → Verify** 全局闭环。

## 功能目标

将分散在 7 份业务规格中的 **46 条 C 约束**，映射为可机械执行的 **Lint + Validator + pytest**，在改代码、改配置、导入数据或发布前快速阻断回归。

| 项目 | 说明 |
| --- | --- |
| 设计范式 | **Guides + Sensors**（Harness Engineering） |
| 三阶段 | **Inform**（告知）→ **Constrain**（约束）→ **Verify**（验证） |
| 统一入口 | `python harness/run.py --all` |
| Guides 源 | `AGENTS.md`、`spec/*.md`、`prompt.yaml` / `SOUL.md` |
| Sensors 源 | `harness/constrain.py`、`harness/verify/*.py`、`tests/test_harness_*.py` |
| 关联方案 | 背景与选型见 [`spec/Harness改造方案.md`](Harness改造方案.md)（已落地 **方案二**） |

**模块边界**：Harness 不替代业务集成测试（RAG search、Agent live、MySQL 全链路）；它验证 **规格 C 约束的机械合规** 与 **项目结构完整性**。

---

## 系统架构

```
Guides（规格 / 路标 / 提示词）
        |
        v
Inform（harness/registry.yaml  46 条 C 映射）
        |
        +--> Constrain（harness/constrain.py  结构 Lint）
        |
        +--> Verify（harness/verify/*.py + tests/test_harness_*.py）
        |
        v
harness/run.py 统一门禁
        |
        +--> --lint      Constrain only
        +--> --verify    Harness TDD（69 项）
        +--> --pytest-fast  全项目单元 pytest（~230 项，不含 integration）
        +--> --all       以上三者（默认）
        +--> --integration  追加 Agent 负向 + 全量 pytest（CI 夜间）
```

### 1.1 总览：Guides → Sensors 闭环

```mermaid
flowchart TB
    subgraph Guides [Guides 引导器]
        AGENTS[AGENTS.md 路标]
        Spec[spec/*.md C1-Cn 约束]
        Prompt[prompt.yaml / SOUL.md]
    end

    subgraph Inform [Inform 告知]
        Registry[harness/registry.yaml<br/>46 条 C 映射表]
    end

    subgraph Constrain [Constrain 约束传感器]
        StructLint[harness/constrain.py<br/>目录/文件/导入边界]
        CodeLint[AST: agentic_search 禁 faiss/lancedb/pymysql<br/>sql_vanna 禁 LangChain SQL Agent]
        Runtime[可选运行时: sanitize_user_reply<br/>assert_readonly_sql]
    end

    subgraph Verify [Verify 验证传感器]
        Validators[harness/verify/*.py]
        Pytest[tests/test_harness_*.py]
        Coverage[tests/test_harness_coverage.py<br/>registry 覆盖率门禁]
    end

    subgraph Gate [统一门禁]
        Run[harness/run.py]
    end

    Guides --> Registry
    Registry --> StructLint
    Registry --> Validators
    Validators --> Pytest
    Registry --> Coverage
    StructLint --> Run
    Pytest --> Run
    Coverage --> Run
    Run --> FastPytest[pytest -m not integration]
    Run -->|可选 --integration| FullPytest[pytest 全量 + Agent neg]
```

### 1.2 开发者执行流程（何时跑、跑什么）

```mermaid
flowchart TB
    Start([改代码 / 改配置 / 导入数据]) --> Q{变更类型?}

    Q -->|agent / prompt / tools| A1[python harness/run.py --all]
    Q -->|rag_qa / 建库 / 切片| R1[python harness/run.py --all]
    Q -->|sql_vanna / vanna_sql| S1[python harness/run.py --all]
    Q -->|agentic_search / LangGraph| AS1[python harness/run.py --all]
    Q -->|read_*.py / 数据清洗| D1[python harness/run.py --all]
    Q -->|仅改文档 / 注释| Doc[可选 --lint]

    R1 --> Idx{建库或增量索引?}
    Idx -->|是| R2[再加 --integration]
    Idx -->|否| Done

    D1 --> Imp{run_data_cleaning 全流程?}
    Imp -->|是| D2[再加 --integration]
    Imp -->|否| Done

    A1 --> PR{提交 PR / 上线?}
    S1 --> PR
    AS1 --> PR
    R2 --> PR
    D2 --> PR

    PR -->|是| Full[python harness/run.py --all --integration]
    PR -->|否| Done

    Start2([日常启动 Web / Gateway / CLI]) --> NoForce[不强制跑 Harness]
    NoForce --> Done([继续开发])

    Full --> Done
    A1 --> Done
    S1 --> Done
    AS1 --> Done
    Doc --> Done
```

### 1.3 `harness/run.py --all` 内部流水线

```mermaid
flowchart LR
    A([python harness/run.py --all]) --> B[1. Constrain Lint<br/>harness/constrain.py]
    B --> C[2. Harness Verify<br/>test_harness_*.py 69 项]
    C --> D[3. 单元 pytest<br/>tests/ -m not integration ~230 项]
    D --> E{--integration?}
    E -->|否| OK([门禁通过 exit 0])
    E -->|是| F[4. Agent 负向 + 全量 pytest]
    F --> OK
    B -->|失败| Fail([exit 1])
    C -->|失败| Fail
    D -->|失败| Fail
    F -->|失败| Fail
```

---

## 2. Inform：约束注册表

### 2.1 registry.yaml 条目结构

每条 C 约束在 [`harness/registry.yaml`](../harness/registry.yaml) 中登记：

| 字段 | 含义 | 示例 |
| --- | --- | --- |
| `id` | 全局唯一约束 ID | `sql_vanna.C2` |
| `spec` | 来源规格文件 | `spec/sql_vanna.md` |
| `title` | 约束标题 | `只读查询` |
| `priority` | P0 / P1 / P2 | `P0` |
| `impl` | 实现或门禁文件 | `data/sql/sql_vanna.py` |
| `lint_rule` | Constrain 规则 ID（可为 null） | `readonly_sql` |
| `test_class` | pytest 测试类名 | `TestSqlVanna_C2_Readonly` |
| `integration` | 是否标记 integration 门禁 | `false`（默认） |

加载与覆盖率检查：[`harness/registry.py`](../harness/registry.py) → `load_registry()`、`check_registry_coverage()`、`check_impl_paths()`。

### 2.2 约束分布（46 条）

| 来源 spec | C 数量 | Verify 测试文件 | Validator 模块 |
| --- | --- | --- | --- |
| [`spec/rag_qa.md`](rag_qa.md) | 6 | `tests/test_harness_verify_rag.py` | —（测试直接断言 rag_qa API） |
| [`spec/sql_vanna.md`](sql_vanna.md) | 9 | `tests/test_harness_verify_sql.py` | [`harness/verify/sql_vanna.py`](../harness/verify/sql_vanna.py) |
| [`spec/agentic_search.md`](agentic_search.md) | 6 | `tests/test_harness_verify_as.py` | [`harness/verify/agentic_search.py`](../harness/verify/agentic_search.py) |
| [`spec/cot_protocol.md`](cot_protocol.md) | 6 | `tests/test_harness_verify_agent.py` | [`harness/verify/cot_agent.py`](../harness/verify/cot_agent.py) |
| [`spec/agent.md`](agent.md) | 8 | `tests/test_harness_verify_agent.py` | `harness/verify/cot_agent.py` |
| [`spec/data_cleaning.md`](data_cleaning.md) | 6 | `tests/test_harness_verify_cleaning.py` | — |
| [`spec/数据.md`](数据.md) | 5 | `tests/test_harness_verify_cleaning.py` | — |

**优先级**：P0 约束（表白名单、只读 SQL、订单隔离、COT 不可外露等）必须在 Constrain 或 Verify 中有机械检查；P1/P2 以 pytest 行为断言为主。

### 2.3 lint_rule 与 Constrain 对照

| lint_rule ID | 检查位置 | 对应 C 约束 |
| --- | --- | --- |
| `scan_exclude_order_data` | Constrain + rag_qa 行为 | `rag_qa.C1`、`data_cleaning.C5`、`data_model.C5` |
| `business_table_whitelist` | config.toml + SQL 解析 | `sql_vanna.C1`、`data_model.C1` |
| `readonly_sql` | `assert_readonly_sql()` | `sql_vanna.C2` |
| `no_langchain_agent` | Constrain 扫描 sql_vanna.py | `sql_vanna.C4` |
| `no_direct_faiss_mysql` | Constrain AST 导入检查 | `agentic_search.C4` |

---

## 3. Constrain：项目结构 Lint

实现：[`harness/constrain.py`](../harness/constrain.py) → `ProjectStructureLinter`。

### 3.1 检查项

| 检查 | 说明 |
| --- | --- |
| 必需目录 | `agent/`、`data/`、`spec/`、`tests/`、`harness/`、`harness/verify/` |
| 必需文件 | `AGENTS.md`、`config.toml`、`prompt.yaml`、核心 agent/data 模块、`harness/registry.yaml`、`harness/run.py` |
| spec 完整性 | 须含 8 份核心规格（含本文件 `harness_system.md`） |
| AGENTS.md 路径 | 反引号内引用的 `.py/.md/.toml/.yaml` 路径须在磁盘存在 |
| prompt.yaml 键 | 须含 `operations_agent`、`rag_qa`、`table_documentation` |
| 模块边界 | `agentic_search.py` 不得直接 import `faiss` / `lancedb` / `pymysql` |
| SQL 路径 | `sql_vanna.py` 不得含 LangChain SQL Agent 双路径 |
| registry impl | `registry.yaml` 每条 C 的 `impl` 文件须存在 |

### 3.2 Constrain 流程

```mermaid
flowchart TB
    Start([python harness/constrain.py]) --> P1[check_required_paths]
    P1 --> P2[check_spec_files]
    P2 --> P3[check_agents_md_paths]
    P3 --> P4[check_prompt_yaml_keys]
    P4 --> P5[check_agentic_search_import_boundary]
    P5 --> P6[check_no_langchain_sql_agent]
    P6 --> P7[check_registry_constraints]
    P7 --> OK{errors 为空?}
    OK -->|是| Pass([Constrain 通过])
    OK -->|否| Fail([打印 ERROR 列表 exit 1])
```

单测：[`tests/test_harness_constrain.py`](../tests/test_harness_constrain.py)。

---

## 4. Verify：Validator + pytest TDD

### 4.1 Validator 基类

[`harness/verify/base.py`](../harness/verify/base.py)：

- `ConstraintValidator`：`add_error()` 自动前缀 `[constraint_id]`
- 子类实现 `validate()` → `bool`
- 错误信息须含 C 编号与修复建议（可执行 remediation）

### 4.2 领域 Validator

| 模块 | 职责 | 主要函数 |
| --- | --- | --- |
| [`sql_vanna.py`](../harness/verify/sql_vanna.py) | C1 表白名单、C2 只读 SQL | `assert_readonly_sql()`、`validate_sql_tables()` |
| [`agentic_search.py`](../harness/verify/agentic_search.py) | C1 双轨分离、C2 意图非空、C3 实体保留 | 结构化改写解析与规则校验 |
| [`cot_agent.py`](../harness/verify/cot_agent.py) | COT 禁词、温暖事务风 | `detect_cot_leaks()`、`sanitize_user_reply()`、`validate_warm_tone()` |
| [`rag_qa.py`](../harness/verify/rag_qa.py) | RAG 扫描排除等 | 辅助断言（测试侧为主） |
| [`data_cleaning.py`](../harness/verify/data_cleaning.py) | 清洗 TDD 门禁 | 辅助断言 |

**运行时 Constrain（轻量）**：`assert_readonly_sql` 在 `sql_vanna.run_sql` 前调用；`sanitize_user_reply` 在 Agent 出站前过滤 COT/工具名泄露。

### 4.3 Harness pytest 套件

| 测试文件 | 覆盖域 | 典型断言 |
| --- | --- | --- |
| `test_harness_constrain.py` | Constrain 自身 | 真实项目结构 PASS；空目录 FAIL |
| `test_harness_coverage.py` | registry 门禁 | 46 条 C 均有 test_class；impl 路径存在 |
| `test_harness_verify_rag.py` | rag_qa C1～C6 | 扫描排除订单目录、混合检索函数存在 |
| `test_harness_verify_sql.py` | sql_vanna C1～C6 | INSERT 拒绝、SELECT 通过、allow_llm_see_data 默认 false |
| `test_harness_verify_as.py` | agentic_search C1～C6 | mixed 双轨分离、实体保留、Trace 函数存在 |
| `test_harness_verify_agent.py` | cot_protocol + agent C1～C8 | COT 泄露检测、温暖事务风、120 条用例表门禁 |
| `test_harness_verify_cleaning.py` | data_cleaning + data_model | 原子写盘、订单隔离、表白名单 |

### 4.4 三层测试分工

```mermaid
flowchart TB
    subgraph L1 [Harness Verify ~69 项]
        H[test_harness_*.py<br/>C 约束机械合规]
    end

    subgraph L2 [单元 pytest ~230 项]
        U[test_rag_qa_* / test_langgraph_*<br/>test_meituan_assistant_tools 等]
    end

    subgraph L3 [Integration 标记]
        I[test_rag_qa_integration 24 条<br/>test_meituan_assistant_integration 120 条<br/>test_june_data_integration 等]
    end

    RunAll[harness/run.py --all] --> H
    RunAll --> U
    RunInt[harness/run.py --all --integration] --> I
    H -.->|不替代| I
    U -.->|不替代| I
```

| 层级 | 验证什么 | 是否需 LLM / MySQL / 索引 |
| --- | --- | --- |
| Harness Verify | 规格 C 约束、结构、禁词规则 | 否 |
| 单元 pytest | 模块函数、解析、路由逻辑 |  mostly 否 |
| integration | 端到端语义召回、Agent live 工具路由 | 是 |

---

## 5. 命令与场景

### 5.1 入口参数

| 命令 | 内容 |
| --- | --- |
| `python harness/run.py` | 等同 `--all` |
| `python harness/run.py --lint` | 仅 Constrain |
| `python harness/run.py --verify` | 仅 `test_harness_*.py` |
| `python harness/run.py --pytest-fast` | 仅 `pytest tests/ -m "not integration"` |
| `python harness/run.py --all` | lint + verify + pytest-fast（**日常建议**） |
| `python harness/run.py --all --integration` | 上述 + Agent 负向 + 全量 pytest（**PR / 发布前**） |

### 5.2 与数据流水线集成

[`spec/data_cleaning.md`](data_cleaning.md) 阶段 5 建议：

```bash
python data/run_data_cleaning.py          # 阶段 1～4 清洗 / 导入
python harness/run.py --all --integration # 阶段 5 Harness + 全链路回归
```

### 5.3 与各 spec Harness 小节的关系

各业务 spec 末尾 **§Harness 门禁** 列出 **本模块 C 约束** 与 **触发场景**；本文档为 **全局 Harness 系统规格**，二者互补：

- 改 `rag_qa.py` → 见 [`spec/rag_qa.md`](rag_qa.md) §Harness + 本文 §5.1
- 改 Agent / COT → 见 [`spec/agent.md`](agent.md) §Harness + [`spec/cot_protocol.md`](cot_protocol.md) §Harness
- Agent 集成 120 条 → 见 [`spec/agent_test.md`](agent_test.md)

---

## 6. 约束条件 (Constraints)

Harness 系统自身的 C 约束（meta）：

### H1: registry 全覆盖
- `harness/registry.yaml` 中每条 C 须有非空 `test_class`，且 [`harness/registry.py`](../harness/registry.py) `_TEST_MODULE_MAP` 可解析

### H2: Constrain 先于 Verify
- `harness/run.py --all` 固定顺序：**Constrain → Harness Verify → 单元 pytest**；任一步失败则 exit 1

### H3: 错误可定位
- Validator 与 pytest 失败信息须含 **`[模块.Cn]`** 前缀，便于回溯 spec 章节

### H4: 不替代 integration
- `--all`（无 `--integration`）**不得**依赖 LLM API、MySQL、RAG 索引；integration 用例须带 `@pytest.mark.integration`

### H5: Guides 同步
- 新增业务 C 约束时：**先**更新对应 `spec/*.md` 与 `registry.yaml`，**再**补 `test_harness_verify_*.py`；禁止仅改测试不改规格

### H6: 启动不强制
- 日常 `python agent/meituan_assistant.py --mode web|gateway|cli` **不强制**先跑 Harness（见 [`AGENTS.md`](../AGENTS.md)）

---

## 7. 相关文件索引

| 文件 | 说明 |
| --- | --- |
| [`harness/run.py`](../harness/run.py) | 统一门禁入口 |
| [`harness/constrain.py`](../harness/constrain.py) | Constrain Lint |
| [`harness/registry.yaml`](../harness/registry.yaml) | 46 条 C Inform 表 |
| [`harness/registry.py`](../harness/registry.py) | 注册表加载与覆盖率 |
| [`harness/verify/`](../harness/verify/) | 领域 Validator |
| [`tests/test_harness_*.py`](../tests/) | Harness TDD 测试 |
| [`spec/Harness改造方案.md`](Harness改造方案.md) | 方案背景（方案二已落地） |
| [`README.md`](../README.md#harness-质量门禁) | 用户向命令速查 |

---

## 8. 变更记录

| 日期 | 说明 |
| --- | --- |
| 2026-07-08 | 初版：Inform/Constrain/Verify 闭环；43 条 C registry；`harness/run.py --all` 门禁；流程图与三层测试分工 |
| 2026-07-08 | 方案二落地完成：5 域 verify + coverage 门禁；各业务 spec 已有 §Harness 小节 |

---

*文档版本：与 [`harness/run.py`](../harness/run.py)、[`harness/registry.yaml`](../harness/registry.yaml) 当前实现同步。*
