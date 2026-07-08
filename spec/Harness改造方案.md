# Harness 改造三方案（Guides + Sensors）

> **状态**：方案二已落地。运行时规格见 [`spec/harness_system.md`](harness_system.md)；本文保留选型背景与对比。

## 现状基线（扫描结论）



### Guides（引导器）— 已有，缺 Harness 入口说明


| 引导源 | 路径                                        | 作用               |
| --- | ----------------------------------------- | ---------------- |
| 路标  | `[AGENTS.md](AGENTS.md)`                  | 模块路径、启动命令        |
| 规格  | `[spec/*.md](spec/)` 共 7 文件、**41 条 C 约束** | 行为一等公民           |
| 提示词 | `[prompt.yaml](prompt.yaml)` → SOUL.md    | COT / 反幻觉 / 工具路由 |




### Sensors（传感器）— 分散，未统一


| 类型        | 现状                | 缺口                                                 |
| --------- | ----------------- | -------------------------------------------------- |
| 结构 Lint   | **无**             | 无项目级 `[at/Harness约束.py](at/Harness约束.py)` 等价物      |
| 约束 Verify | **无**             | 无 `[at/Harness验证.py](at/Harness验证.py)` 式 C1～Cn 验证器 |
| pytest    | 30 文件，RAG/AS/清洗较全 | agent/cot/sql 只读等 **~35% C 约束无对应用例**               |




### 约束覆盖估算（C → 测试）


| Spec                                               | C 数量  | 已有测试覆盖   | 主要缺口                                   |
| -------------------------------------------------- | ----- | -------- | -------------------------------------- |
| `[spec/rag_qa.md](spec/rag_qa.md)`                 | C1～C6 | **~85%** | C2 反幻觉行为无输出级断言                         |
| `[spec/agentic_search.md](spec/agentic_search.md)` | C1～C6 | **~80%** | C4 模块边界（禁止直读写 Faiss/MySQL）             |
| `[spec/data_cleaning.md](spec/data_cleaning.md)`   | C1～C6 | **~70%** | C1 编码、C2 原子写盘缺专项单测                     |
| `[spec/sql_vanna.md](spec/sql_vanna.md)`           | C1～C6 | **~40%** | **C2 只读 SELECT**、C6 allow_llm_see_data |
| `[spec/cot_protocol.md](spec/cot_protocol.md)`     | C1～C6 | **~30%** | C1 不可外露、C2 先工具后成文                      |
| `[spec/agent.md](spec/agent.md)`                   | C1～C7 | **~25%** | **C5 温暖事务风**、C4 COT 禁词                 |
| `[spec/数据.md](spec/数据.md)`                         | C1～C5 | **~50%** | 跨模块分工约束缺 registry                      |


**参考样板解读**（需适配，不可直接拷贝）：

- `[at/Harness约束.py](at/Harness约束.py)`：`ProjectStructureLinter` — 目录/导入/文档字符串/JSON 结构 **机械检查**
- `[at/Harness验证.py](at/Harness验证.py)`：`TestC1_*` … `TestC8_*` — **每条 C 约束对应 pytest 类**，调用 `StockReportValidator.validate()`

本项目应建立：`harness/constrain.py`（结构 Lint）+ `harness/verify/`（领域 Validator）+ `tests/test_harness_*.py`（C 编号 TDD）。

---



## 目标架构（三方案共用蓝图）

```mermaid
flowchart TB
    subgraph guides [Guides 引导器]
        AGENTS[AGENTS.md + Harness 章节]
        Spec[spec C1-Cn 约束]
        Prompt[prompt.yaml / SOUL.md]
    end

    subgraph inform [Inform 告知]
        Registry[harness/registry.yaml C映射表]
    end

    subgraph constrain [Constrain 约束传感器]
        StructLint[harness/constrain.py 项目结构]
        CodeLint[AST/导入边界/表白名单]
        RuntimeHook[可选: tools PreToolUse]
    end

    subgraph verify [Verify 验证传感器]
        Validators[harness/verify/*.py Validator]
        Pytest[tests/test_harness_*.py TDD]
        Gate[harness/run.py 统一门禁]
    end

    guides --> inform
    inform --> constrain
    constrain --> verify
    Gate --> StructLint
    Gate --> Validators
    Gate --> Pytest
```



**Inform → Constrain → Verify 落地**：

- **Inform**：`registry.yaml` 列出每条 C 的 spec 来源、实现文件、测试 ID、Lint 规则 ID
- **Constrain**：Lint 在改代码前/CI 中 **阻断** 违规（如 SQL 非 SELECT、agent 层 import faiss）
- **Verify**：Validator + pytest **证明** 合规；失败信息带 C 编号与修复建议（对齐 Harness Engineering「可执行 remediation」）

---



## 方案一：轻量渐进 Harness（最小闭环）

**思路**：不大规模改业务代码，先补 **Harness 骨架 + P0 约束**，复用现有 30 个测试文件，只补最高风险缺口。

### 交付物


| 文件                                 | 职责                                                                                                                     |
| ---------------------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| `harness/constrain.py`             | 适配本项目的 `ProjectStructureLinter`（检查 agent/data/spec/tests/config.toml/prompt.yaml 存在性；禁止 agent 直接 import faiss/pymysql） |
| `harness/verify/base.py`           | 通用 `ConstraintValidator` 基类（`validate()` / `get_errors()`，错误含 `C编号`）                                                   |
| `harness/verify/sql_vanna.py`      | C1 表白名单、C2 只读 SQL（解析 AST 或正则拦截 INSERT/UPDATE/DELETE）                                                                   |
| `harness/verify/agentic_search.py` | C1 双轨分离、C2 意图非空（复用 `StructuredRewrite` 解析）                                                                             |
| `tests/test_harness_constrain.py`  | Lint 自身单测                                                                                                              |
| `tests/test_harness_verify_sql.py` | sql_vanna C1～C2 TDD                                                                                                    |
| `tests/test_harness_verify_as.py`  | agentic_search C1～C2 TDD                                                                                               |
| `harness/run.py`                   | `python harness/run.py` → constrain + verify 单测 + `pytest -m "not integration"`                                        |




### 实施步骤

1. 手工梳理 **P0 共 12 条 C**（sql C1～C2、as C1～C2、rag C1、agent C1～C3、cot C2）
2. 编写 Validator + 红阶段 pytest（先 FAIL）
3. **最小代码修补**：仅 `sql_vanna.py` 增加 SQL 只读拦截、`agentic_search.py` 模块边界 assert
4. 绿阶段 pytest PASS；`harness/run.py` 接入 `[data/run_data_cleaning.py](data/run_data_cleaning.py)` 可选 `--harness`  flag



### 优点 / 风险

- 改动面小，1～2 天可交付
- 不碰 Agent 运行时 stop gate
- **风险**：agent/cot 软约束仍靠 prompt，长期仍会漂移



### 置信度：**78%**

- 高：结构 Lint + sql/as 机械约束与现有代码契合
- 中：仅覆盖 12/41 条 C，agent 层 Verify 仍弱

---



## 方案二：规格驱动闭环 Harness（推荐）

**思路**：在你原方案上优化 — **先建 registry，再 TDD 补全覆盖，最后按需改代码**；Guides/Sensors 形成可重复门禁，对齐 `[at/spec模板.md](at/spec模板.md)`「C 直接转化为测试与 linter」。

### 对你原方案的优化点


| 你的步骤        | 优化                                                                                   |
| ----------- | ------------------------------------------------------------------------------------ |
| 扫描 spec 改代码 | **先** 建 `registry.yaml` + 覆盖率报告，**再** 按优先级改代码（避免 spec 与实现大面积冲突一次改完）                  |
| 参考 at/ 样板   | 迁入 `harness/` 正式目录；`at/` 保留为参考，不直接运行                                                 |
| 补 tests     | 新增 `tests/test_harness_coverage.py`：**自动检测** 每条 C 是否有对应 pytest 类 `Test{spec}_C{n}_`* |
| Verify 验证器  | 按领域拆分：`rag_qa` / `sql_vanna` / `agentic_search` / `agent_response` / `data_cleaning` |
| 结构检查器       | `constrain.py` 增加：spec↔实现路径对照（AGENTS.md 表格 vs 磁盘）、prompt.yaml 键存在性                   |




### 交付物（新增/修改）

```
harness/
├── registry.yaml          # 41 条 C：spec_file, rule, impl_file, test_class, lint_rule
├── constrain.py           # 项目结构 + 导入边界 + spec 路径对照
├── run.py                 # --lint | --verify | --pytest | --all
└── verify/
    ├── base.py
    ├── rag_qa.py          # C1 扫描排除、C5 门店元数据
    ├── sql_vanna.py       # C1～C2、C6
    ├── agentic_search.py  # C1～C6（含 SQS 委托 langgraph_search_quality）
    ├── cot_agent.py       # C1～C4 输出禁词、工具路由表
    └── data_cleaning.py   # C1～C6

tests/
├── test_harness_constrain.py
├── test_harness_coverage.py    # registry 覆盖率门禁
├── test_harness_verify_rag.py
├── test_harness_verify_sql.py
├── test_harness_verify_as.py
├── test_harness_verify_agent.py
└── test_harness_verify_cleaning.py

AGENTS.md                  # 新增 Harness 章节：Inform/Constrain/Verify 命令
```



### 分阶段 TDD（红-绿-重构）

**阶段 A — 红（1 天）**

- 生成 `registry.yaml`（手工从 7 份 spec 提取 C1～Cn）
- 写 `test_harness_coverage.py`：断言 registry 中每条 C 有 `test_class`
- 写各 `test_harness_verify_*.py` 负向用例（故意违规输入 → `validate() is False` 且 error 含 C 编号）

**阶段 B — 绿（2～3 天）**

- 实现 Validator 使 verify 测试通过
- **代码修补（按 registry 优先级）**：
  - `[data/sql/sql_vanna.py](data/sql/sql_vanna.py)`：`run_sql` 前 `assert_readonly_sql()`
  - `[agent/agentic_search.py](agent/agentic_search.py)`：`normalize_structured_rewrite` 强化 C1/C2
  - `[data/rag/rag_qa.py](data/rag/rag_qa.py)`：`scan_files` 硬排除 `订单数据`
  - `[agent/tools.py](agent/tools.py)`：`format_agent_reply()` 过滤 COT/Step/SQL 禁词（cot C1、agent C4）
- 复跑现有 30 测试 + 新 harness 测试，确保无回归

**阶段 C — 重构（0.5 天）**

- 合并重复断言到 `harness/verify/base.py`
- `harness/run.py --all` 作为 PR/导入前统一门禁
- 在 `[spec/data_cleaning.md](spec/data_cleaning.md)` §14 追加「阶段 5: Harness 门禁」



### 与现有流水线集成

```bash
# 开发日常
python harness/run.py --lint --verify --pytest-fast

# 数据导入（扩展 run_data_cleaning）
python data/run_data_cleaning.py          # 现有 4 阶段
python harness/run.py --all               # 第 5 阶段 Harness

# 全量（含 integration，CI 夜间）
python harness/run.py --all --integration
```



### 优点 / 风险

- **完整闭环**：Inform（registry）→ Constrain（lint）→ Verify（validator+pytest）
- 与现有 SQS/TDD 互补，不重复造轮子
- **风险**：agent C5「温暖事务风」需规则化（关键词/禁词表），语义验证有限，可先用启发式 + 少量 golden case



### 置信度：**85%（推荐）**

- 高：rag/as/cleaning 已有测试基础，registry 模式可维护
- 中：41 条 C 全量化 3～4 天；agent 输出类约束需迭代调规则

---



## 方案三：全栈 Harness Engineering（运行时 + CI）

**思路**：在方案二基础上，增加 **运行时 stop gate、spec 自动解析、CI/pre-commit**，逼近 Harness Engineering 完整形态。

### 额外交付


| 能力               | 实现                                                                                                      |
| ---------------- | ------------------------------------------------------------------------------------------------------- |
| Spec 自动扫描        | `harness/spec_parser.py` 解析 `### C{n}:` 块 → 生成/校验 `registry.yaml`                                       |
| AST 导入图          | `constrain.py` 检查分层：`agent/` 不得 import `data.rag` 内部 faiss/lancedb；`agentic_search` 仅通过 tools 调 RAG/SQL |
| 运行时 Constrain    | `[agent/tools.py](agent/tools.py)` PreToolUse：运营类 query 未调用 `agentic_search` 则 block 最终回复               |
| 运行时 Verify       | `agent/meituan_assistant.py` 回复前调用 `AgentResponseValidator`（COT 禁词、必须先有 tool trace）                     |
| Creator-Verifier | 可选第二 pass：仅输入 user Q + final answer + registry C 列表做 pass/fail（不共享 COT 上下文）                             |
| CI               | `.github/workflows/harness.yml`：`harness/run.py --all` + `pytest -m "not integration"`                  |
| pre-commit       | `.pre-commit-config.yaml`：`harness/constrain.py`                                                        |




### 分 Sprint 交付

- Sprint 1：方案二全部
- Sprint 2：spec_parser + AST 导入 + CI
- Sprint 3：运行时 gate + Agent eval 集成测试（5～10 条 seed）



### 优点 / 风险

- Agent 运行时真正「做得对不对」有机械证据
- spec 变更可半自动同步 registry
- **风险**：运行时 gate 可能影响钉钉/Gradio 体验；PreToolUse 与 nanobot 耦合需读 `[agent/nanobot_config.py](agent/nanobot_config.py)`；工期 1～2 周



### 置信度

- **一次性全交付：62%**（运行时 + 自动解析 + CI 联调复杂）
- **分 3 Sprint 渐进：88%**（与方案二衔接，风险可控）

---



## 三方案对比


| 维度        | 方案一 轻量            | **方案二 推荐**                          | 方案三 全栈                    |
| --------- | ----------------- | ----------------------------------- | ------------------------- |
| 工期        | 1～2 天             | 3～4 天                               | 1～2 周（或 3 Sprint）         |
| C 约束覆盖    | 12/41 (~29%)      | **41/41 有 registry，~90% 有 pytest**  | 41/41 + 运行时               |
| 改业务代码量    | 极小                | 中等（P0 机械约束）                         | 较大                        |
| Guides 增强 | AGENTS 加 5 行      | **AGENTS + registry 文档**            | + spec_parser 自动同步        |
| Sensors   | lint + 2 域 verify | **lint + 5 域 verify + coverage 门禁** | + runtime + CI            |
| 与现有测试关系   | 叠加                | **整合 SQS/TDD，补缺口**                  | 同左 + agent eval           |
| **置信度**   | **78%**           | **85%**                             | **62% 一次 / 88% 分 Sprint** |


---



## 推荐执行路径

**首选方案二**；若时间紧，先 **方案一（2 天）→ 方案二（+2 天）** 递进；长期 Agent 可靠性再升 **方案三 Sprint 2～3**。

### 方案二核心实施顺序

```mermaid
flowchart LR
    S1[1.registry.yaml 41条C] --> S2[2.test_harness_coverage 红]
    S2 --> S3[3.harness/constrain.py]
    S3 --> S4[4.harness/verify 各领域]
    S4 --> S5[5.test_harness_verify 红]
    S5 --> S6[6.补代码 sql/rag/agent]
    S6 --> S7[7.绿: pytest全过]
    S7 --> S8[8.harness/run.py 门禁]
    S8 --> S9[9.AGENTS.md 更新]
```





### registry.yaml 条目示例

```yaml
- id: sql_vanna.C2
  spec: spec/sql_vanna.md
  title: 只读查询
  lint_rule: readonly_sql
  impl: data/sql/sql_vanna.py
  test_class: tests/test_harness_verify_sql.py::TestSqlVanna_C2_Readonly
  priority: P0
```



### 需新增的 P0 测试类（示例）

- `TestSqlVanna_C2_Readonly`：`SELECT` 通过；`INSERT`/`UPDATE`/`DELETE`/`DROP` 拒绝
- `TestAgenticSearch_C1_DualTrack`：mixed 时 `rag_query != sql_query`
- `TestAgent_C4_NoCotLeak`：回复含 `Step 1`/`cot_summary` 则 FAIL
- `TestRagQa_C1_ScanExclude`：`scan_files` 结果不含 `订单数据/`
- `TestDataCleaning_C6_TddGate`：`run_data_cleaning --tdd-only` exit code 0

---



## 不在本次范围（三方案均不做）

- 自动从 spec diff **批量改**业务逻辑（风险高，改为 registry 驱动 + 人工 review 补丁）
- Docker / sandbox（用户规则禁止 docker 包）
- 新增独立 `.md` 说明文档（仅更新 AGENTS.md 与 spec §Harness 小节）

---



## 待你确认后执行

确认采用 **方案一 / 二 / 三（或 一→二递进）** 后，按 TDD 顺序落地：registry → 红测试 → constrain/verify → 代码修补 → 绿测试 → `harness/run.py` 门禁。