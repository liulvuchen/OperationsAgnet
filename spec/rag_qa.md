# rag_qa -- 规格文档 (Specification)

> 本文档是项目的「一等公民」。所有实现代码都是本规格的可执行表达。  
> 修改本文档时必须同步更新 [`data/rag/rag_qa.py`](../data/rag/rag_qa.py)、[`config.toml`](../config.toml) 与 TDD 测试。

## 功能目标

对 `美团/` 文件夹内运营报表（CSV / XLSX / MD）提供**自然语言 → 混合检索 → Rerank → LLM 生成答案**能力，作为 Agentic Search 的 RAG 子引擎。

| 项目 | 说明 |
| --- | --- |
| 源文件 | [`data/rag/rag_qa.py`](../data/rag/rag_qa.py) |
| 核心模式 | **扫描 + 层次切片 + bge-m3 + BM25/Faiss 混合检索 + bge-reranker + 父块召回** |
| 配置 | [`config.toml`](../config.toml) → `[rag_qa]`；提示词 [`prompt.yaml`](../prompt.yaml) |
| 交互形式 | CLI（build / search / ask / chat）及 Agent 工具 `search_native_rag` |

**模块边界**：仅从本地向量库召回已索引 chunk，不连接 MySQL、不生成 SQL。

## 系统架构

```
美团/ 报表文件（排除 订单数据/）
      |
      v
  扫描 + 切片（CSV行 / MD标题 / XLSX行）
      |
      v
  bge-m3 Embedding --> Faiss + LanceDB + BM25
      |
      v
用户提问 --> 混合检索 --> bge-reranker 重排 --> MD父块召回
      |
      v
  上下文组装 --> AGICTO LLM --> 答案
```

---

## 1. 数据源与扫描规则

### 2.1 扫描根目录

```
美团/
```

### 2.2 排除规则


| 规则   | 说明                             |
| ---- | ------------------------------ |
| 排除目录 | `美团/订单数据/**`（全部子目录与文件）         |
| 排除原因 | 订单明细原始文件不在本次知识库索引范围（扫描策略约定）    |
| 匹配方式 | 路径前缀匹配，大小写敏感（Windows 路径归一化后比较） |


### 2.3 纳入扫描的文件类型


| 扩展名     | 处理方式    |
| ------- | ------- |
| `.csv`  | 按行切片    |
| `.xlsx` | 按行切片    |
| `.md`   | 按标题层级切片 |


其他扩展名（`.txt`、`.json` 等）**暂不纳入**，后续可按需扩展。

### 2.4 纳入扫描的文件清单


| 目录                | 格式      | 文件数 | 说明                         |
| ----------------- | ------- | --- | -------------------------- |
| `美团/商品数据/商品分类销售/` | `.md`   | 5   | 层次化类目热销榜（已由 CSV 转换）        |
| `美团/商品数据/商品销售/`   | `.csv`  | 5   | 商品热销明细，约 3000 行/文件         |
| `美团/服务数据/评价数据/`   | `.csv`  | 5   | 评价分析明细                     |
| `美团/交易数据/门店成交明细/` | `.csv`  | 5   | 门店成交汇总                     |
| `美团/交易数据/门店财务明细/` | `.csv`  | 5   | 门店财务汇总                     |
| `美团/流量数据/门店流量明细/` | `.csv`  | 5   | 按日流量，约 30 行/文件             |
| `美团/流量数据/流量渠道明细/` | `.csv`  | 5   | 按日渠道流量                     |
| `美团/商品列表.xlsx`    | `.xlsx` | 0~1 | 商品 SKU 清单（若存在则纳入，约 8530 行） |


**合计**：约 35~36 个文件。

### 2.5 数据类别推断规则

从相对路径第一级子目录名推断 `data_category`：


| 路径前缀           | data_category |
| -------------- | ------------- |
| `美团/商品数据/`     | 商品            |
| `美团/服务数据/`     | 服务            |
| `美团/交易数据/`     | 交易            |
| `美团/流量数据/`     | 流量            |
| `美团/商品列表.xlsx` | 商品            |

**检索侧用法**：`search(..., data_category=…)` 可按该字段硬过滤候选（与意图层 `data_category_mixed` 双轨联动，见 [`spec/agentic_search.md`](agentic_search.md) §2.4）。未传或过滤后为空时，实现可回退全库召回并打 WARN。

**时间对齐（分类命中后以时间为硬维度）**：

| 配置键 | 默认 | 含义 |
| --- | --- | --- |
| `time_hard_filter_with_category` | true | 有 `data_category` **或** `data_domain` 且传入 `time_start`/`time_end` 时，先建 **分类∩领域∩时间** 允许集，再在子集内做向量/BM25 排序 |
| `time_overlap_lambda_with_category` | 0.45 | 分类/领域命中时 `final=(1-λ)*hybrid+λ*time_overlap`（子集内轻度加权） |
| `time_overlap_lambda_default` | 0.0 | 无分类且无领域时不加时间加权 |
| `time_fallback_relax_category` | false | 子集为空时是否回退「仅类别/领域」；**默认 false**，如实空召回，禁止错月顶替 |

`time_overlap`：正文 `日期: YYYY-MM-DD` 落在问句区间为 1.0；否则用文件级 `date_range` 与问句区间的交集比例。

检索顺序：`build_allowed_chunk_ids`（store ∩ category ∩ domain ∩ time）→ `search_faiss_in_allowed` / `search_bm25_in_allowed` → hybrid。不再采用「ANN 全库 top-K 后再滤时间、滤空则回退仅类别」的路径（避免 5 月切片进不了候选而被 6 月顶替）。

### 2.5b 数据领域推断规则

从相对路径二级目录（或文件名）推断 `data_domain`（细于 `data_category`）：

| 路径前缀 / 文件 | data_domain |
| --- | --- |
| `美团/商品数据/商品销售/` | 商品销售 |
| `美团/商品数据/商品分类销售/` | 商品分类销售 |
| `美团/商品列表.xlsx` | 商品列表 |
| `美团/交易数据/门店成交明细/` | 门店成交明细 |
| `美团/交易数据/门店财务明细/` | 门店财务明细 |
| `美团/服务数据/评价数据/` | 评价数据 |
| `美团/流量数据/门店流量明细/` | 门店流量明细 |
| `美团/流量数据/流量渠道明细/` | 流量渠道明细 |

**检索侧用法**：`search(..., data_domain=…)` 硬过滤；`metadata.data_domain` 缺失时按 `source_file` 即时推断（`resolve_chunk_data_domain`）。有领域时类别空召回**不**回退全库，避免门店流量/渠道明细串扰。意图层 `resolve_rag_data_domain`（类目汇总强制 `商品分类销售`）+ `data_domain_rag_hints` 写入 `rag_query` 路径提示，SubTask 传 `data_domain` 给检索；类目汇总时 `disable_bm25` 关闭 BM25，避免商品热销 CSV 在精排翻盘。

CLI：`python data/rag/rag_qa.py backfill-domain` 可从 `source_file` 回填现有 `metadata.pkl`（不重算向量）。

### 2.6 日期范围解析

从文件名中提取日期区间，常见模式：


| 模式                  | 示例                  | 解析结果                |
| ------------------- | ------------------- | ------------------- |
| `YYYYMMDD-YYYYMMDD` | `20260401-20260430` | `20260401-20260430` |
| `YYYYMMDD_YYYYMMDD` | `20260401_20260430` | `20260401-20260430` |
| 单段日期                | 无法解析时               | 空字符串                |


解析失败不阻断建库，仅 `date_range` 字段为空。

### 2.7 门店元数据

当前 `美团/` 知识库对应**单门店**，建库与检索时每个 chunk 均写入以下门店字段，为后续多门店扩展预留：


| 字段           | 值           | 说明               |
| ------------ | ----------- | ---------------- |
| `store_name` | 鲸条甄选超市（大居店） | 店铺名称             |
| `store_id`   | 29800447    | 店铺 ID（多门店检索过滤主键） |
| `store_city` | 上海          | 店铺所在城市           |


**来源**：`config.yaml → rag_qa.store` 配置节点；建库时注入每个 chunk 的 metadata 与 Embedding 文本前缀。

**多门店扩展约定**（后续）：

- 不同门店数据分目录存放或文件名/路径含 `store_id` 时，按文件映射到对应 `store` 配置。
- 检索时可按 `store_id` 过滤（LanceDB 谓词 / metadata 后过滤）。
- 索引级 `stores.pkl` 记录向量库内全部门店清单及 chunk 计数。

---

## 3. 切片策略

### 3.1 通用 Chunk 结构

每个切片在内存中统一为 `ChunkRecord` 结构（实现时使用 dataclass 或 dict）：


| 字段                | 类型    | 说明                                         |
| ----------------- | ----- | ------------------------------------------ |
| `chunk_id`        | str   | 全局唯一 ID，`sha256(source_file + 定位键)` 前 16 位 |
| `source_file`     | str   | 相对项目根的路径，如 `美团/商品数据/商品销售/xxx.csv`          |
| `file_type`       | str   | `csv` / `xlsx` / `md`                      |
| `row_number`      | int   | None                                       |
| `heading_path`    | str   | None                                       |
| `data_category`   | str   | 商品 / 服务 / 交易 / 流量                          |
| `data_domain`     | str   | 门店流量明细 / 流量渠道明细 / 门店成交明细 / …     |
| `date_range`      | str   | 从文件名解析                                     |
| `text`            | str   | 用于 Embedding 的完整文本                         |
| `file_mtime`      | float | 源文件 `st_mtime`，增量更新用                       |
| `char_offset`     | int   | None                                       |
| `heading_level`   | int   | None                                       |
| `parent_chunk_id` | str   | None                                       |
| `store_name`      | str   | 店铺名称，如 `鲸条甄选超市（大居店）`                       |
| `store_id`        | str   | 店铺 ID，如 `29800447`                         |
| `store_city`      | str   | 店铺所在城市，如 `上海`                              |


### 3.2 CSV — 按行切片

**算法**：

1. 以 UTF-8 读取（遇 BOM 则 `utf-8-sig`）。
2. 第一行作为列名 `headers`。
3. 从第二行起，每行生成一个 chunk：
  - 若该行所有单元格均为空，跳过。
  - 文本格式：

```
[门店] {store_name} | 店铺ID: {store_id} | 城市: {store_city}
[来源] {source_file} | 行号: {row_number}
{col1}: {val1} | {col2}: {val2} | ...
```

- `store_*` 来自 `config.yaml → rag_qa.store`，建库时统一注入。

1. 列值含换行符时替换为空格；含 `|` 时不转义（LLM 上下文内可识别）。

**导入前去重**（`美团/商品数据/商品销售/` 等 CSV 通用）：

- 切片前对 DataFrame 执行 `drop_duplicates(keep="first")`，**全部列值相同**的行视为完全重复，仅保留首次出现行。
- 保留行的 `row_number` 仍为源 CSV 中的原始行号（便于人工回溯）。
- 商品销售 5 个文件实测可去除约 888 行完全重复，其余按行切片规则不变。

**示例**（商品销售 CSV 第 2 行）：

```
[门店] 鲸条甄选超市（大居店） | 店铺ID: 29800447 | 城市: 上海
[来源] 美团/商品数据/商品销售/20260401-20260430-鲸条甄选超市_大居店_-商品热销1781771399737.csv | 行号: 2
商品名称: FaSoLa玻璃胶防水防霉厨卫透明瓷白强力硅胶马桶封边胶门窗密封胶 90ml/支 | 原价销售额（元）: 53.60 | 实际销售额（元）: 39.79 | 销量: 2 | ...
```

### 3.3 XLSX — 按行切片

**算法**：

1. 使用 `openpyxl` 或 `pandas` 读取第一个 Sheet。
2. **跳过说明行**：从第 3 行起为数据（第 1 行表头、第 2 行字段说明，参考 `spec/数据.md` 中商品列表约定）。
3. 第 1 行（或配置指定的 header_row）作为列名。
4. 其余规则同 CSV 按行切片。

**适用文件**：`美团/商品列表.xlsx`（8530 行 × 34 列）。

### 3.4 MD — 按全部标题层级切片

**算法**：

1. 读取全文，提取文件顶部元信息块（连续以 `>` 开头的引用行，位于第一个 `#` 标题之前）作为 `global_prefix`。
2. 用正则匹配所有 Markdown 标题行：`^(#{1,6})\s+(.+)$`。
3. 构建标题树；**每个标题节点**生成一个 chunk：
  - **祖先标题链**：从根到当前节点的全部标题（保持 `#` 层级）。
  - **正文**：当前标题下内容，直到下一个**同级或更高级**标题（不含子标题下的内容——子标题各自独立成块）。
4. chunk 文本 = **门店前缀** + `global_prefix` + 祖先标题链 + 当前标题 + 正文。
  - 门店前缀格式同 CSV：`[门店] {store_name} | 店铺ID: {store_id} | 城市: {store_city}`。

**示例**（`美团/商品数据/商品分类销售/20260401-20260430-...md` 中 `## 二级类目：胶带胶水`）：

```markdown
> 门店：鲸条甄选超市（大居店） | 数据来源：二级类目-商品分类热销榜 | 共 207 条
> 层次切片说明：按 `# 一级类目` 切一级块，按 `## 二级类目` 切二级块。

# 一级类目：文具办公

## 二级类目：胶带胶水

| 指标 | 值 |
|------|-----|
| 原价销售额（元） | 459.46 |
| 原价销售额占比(%) | 0.26 |
| ...
```

对应 `heading_path`：`一级类目:文具办公 > 二级类目:胶带胶水`

**边界情况**：


| 情况          | 处理               |
| ----------- | ---------------- |
| 无标题的 MD     | 整文件作为一个 chunk    |
| 仅有 `#` 无正文  | 跳过空 chunk        |
| 标题下只有子标题无正文 | 当前标题 chunk 仅含标题行 |


**实现说明**：`chunk_md` 截取正文时，优先在**第一个子标题**（`level > 当前标题 level`）处截断，再 fallback 到同级/更高级标题；一级 `#` 块因此不会重复嵌入其下 `##` 二级类目的指标表，子块仍保留完整表格与祖先标题链。

### 3.5 MD 层次关系与父块召回

**建库阶段**：切片时维护 MD 标题树，为每个 chunk 写入：


| 字段                | 说明                                           |
| ----------------- | -------------------------------------------- |
| `heading_level`   | 当前标题 `#` 数量（1~6）                             |
| `parent_chunk_id` | 直接父标题对应 chunk 的 `chunk_id`；`#` 一级标题的父级为 None |


示例：`## 二级类目：胶带胶水` 的 `parent_chunk_id` 指向 `# 一级类目：文具办公` 的 chunk。

**检索阶段（父块召回）**：当召回结果中存在 MD 子块（`parent_chunk_id` 非空）时：

1. 收集所有命中子块的 `parent_chunk_id`（及可选的祖先链，向上至一级标题）。
2. 从 `metadata.pkl` 取出父块 text，**追加到上下文**（父块在前、子块在后，便于 LLM 理解层级）。
3. 父块仅作上下文补充，**不计入 top_k 配额**；若父块已在召回列表中则去重。
4. 父块在引用来源中标注为「父块上下文」，与子块区分。

**适用场景**：用户问「胶带胶水类目销售情况」时，召回二级类目块同时带上「文具办公」一级类目汇总上下文。

### 3.6 门店元数据注入规则

建库时，**所有** chunk（CSV / XLSX / MD）统一执行：

1. 从 `get_store_config()` 读取 `store_name`、`store_id`、`store_city`。
2. 写入 `ChunkRecord` 对应字段及 `metadata.pkl`。
3. 在 `text` 首行插入门店前缀（见 §3.2），再参与 bge-m3 Embedding 与 BM25 分词。
4. 建库结束后生成 `stores.pkl`，汇总索引内门店列表。

当前单门店默认值：


| 字段         | 值           |
| ---------- | ----------- |
| store_name | 鲸条甄选超市（大居店） |
| store_id   | 29800447    |
| store_city | 上海          |


增量建库（日常维护用）
首次全量仍慢，之后数据变更时用：

python data/rag/rag_qa.py build --incremental
只重新 embedding 有改动的文件，日常更新会快很多。

---

## 4. Embedding 规范

### 4.1 模型与路径


| 项目       | 值                                   |
| -------- | ----------------------------------- |
| 模型       | BAAI/bge-m3                         |
| 本地路径     | `D:/dev/models/BAAI/bge-m3`         |
| 加载方式     | `SentenceTransformer(model_path)`   |
| 向量维度     | 1024                                |
| 归一化      | `normalize_embeddings=True`（L2 归一化） |
| 输出 dtype | `float32`                           |


Embedding 输出为 L2 归一化的 1024 维 float32 向量，检索时使用内积度量。

### 4.2 编码规则

```
vector = model.encode(text, normalize_embeddings=True)
```

- 空文本不编码，建库时跳过。
- 批量编码：`batch_size` 默认 128（`config.yaml` 可配；OOM 时可降至 64）。
- 检索度量：向量已 L2 归一化，使用**内积（Inner Product）**等价于余弦相似度。

### 4.3 文本长度

bge-m3 最大输入约 8192 token。单行 CSV 通常远小于此限；若超长（如商品列表宽表），截断策略：

- 优先保留 `[来源]` 行与前列字段；
- 截断后追加 `...(已截断)` 标记；
- 记录 `truncated=True` 到 metadata。

---

## 4.4 Rerank 规范（bge-reranker）


| 项目   | 值                                                 |
| ---- | ------------------------------------------------- |
| 模型   | BAAI/bge-reranker-v2-m3（或 bge-reranker-base）      |
| 本地路径 | `D:/dev/models/BAAI/bge-reranker-v2-m3`           |
| 加载方式 | `CrossEncoder(model_path)`（sentence-transformers） |
| 输入   | `(query, chunk_text)` 对                           |
| 输出   | 相关性分数（越高越相关）                                      |


**调用时机**：混合检索得到候选集后，对候选逐对打分并重排序，取最终 top_k 进入上下文组装。

**候选集规模**：默认 `retrieve_k = 20`（混合检索阶段召回数），Rerank 后截断为 `top_k = 5`。

---

## 5. 向量存储与检索索引架构

### 5.1 总体设计：双写、混合检索、Rerank、LanceDB 管理

```mermaid
flowchart LR
    Chunks[切片列表] --> Embed[bge-m3]
    Chunks --> BM25Build[BM25语料构建]
    Embed --> LDB[(LanceDB knowledge)]
    Embed --> FAISS[Faiss IndexFlatIP]
    BM25Build --> BM25Idx[bm25_index.pkl]
    LDB --> Sync[索引同步]
    FAISS --> Sync
    BM25Idx --> Sync
    Sync --> Persist[持久化文件]
```




| 组件                 | 职责                                                                          |
| ------------------ | --------------------------------------------------------------------------- |
| **LanceDB**        | 主数据仓库：存 `id / text / vector / metadata`；支持按 `source_file` 删除后重建；便于增量 upsert |
| **Faiss**          | 向量检索引擎：`IndexFlatIP`；支持 **faiss-gpu** 加速 build/search                       |
| **BM25**           | 关键词检索：`rank_bm25.BM25Okapi`，语料为全部 chunk 的 jieba 分词结果；持久化 `bm25_index.pkl`   |
| **index.faiss**    | Faiss 二进制索引文件                                                               |
| **metadata.pkl**   | `dict[chunk_id → metadata]`，含 text、parent_chunk_id 等                        |
| **page_info.pkl**  | `list[dict]`，Faiss 行号 → 源文件定位信息                                             |
| **bm25_index.pkl** | BM25 索引对象 + 分词语料 + chunk_id 顺序映射                                            |


**page_info.pkl 说明**：名称沿用通用 RAG 惯例，**非 PDF 页码**，而是 **Faiss 向量序号 → 源文件定位** 的映射表，用于 CLI 输出引用来源。

### 5.2 持久化目录结构

```
data/rag/
├── lancedb_data/
│   └── knowledge.lance/          # LanceDB 原生表
└── faiss_index/
    ├── index.faiss               # Faiss 索引（CPU 或 GPU 构建后落盘为 CPU 格式）
    ├── metadata.pkl              # chunk 元数据
    ├── page_info.pkl             # 向量序号 → 源定位
    ├── bm25_index.pkl            # BM25 索引与语料映射
    └── stores.pkl                # 索引内门店清单（store_id / name / city / chunk_count）
```

### 5.3 LanceDB 表结构

表名：`knowledge`


| 列名                | 类型            | 说明                |
| ----------------- | ------------- | ----------------- |
| `id`              | string        | 等于 `chunk_id`     |
| `text`            | string        | 切片原文              |
| `vector`          | float32[1024] | Embedding 向量      |
| `source_file`     | string        | 源文件相对路径           |
| `file_type`       | string        | csv / xlsx / md   |
| `data_category`   | string        | 商品 / 服务 / 交易 / 流量 |
| `data_domain`     | string        | 门店流量明细 / 流量渠道明细 / … |
| `date_range`      | string        | 日期区间              |
| `row_number`      | int32         | 可空，默认 -1          |
| `heading_path`    | string        | 可空                |
| `parent_chunk_id` | string        | 可空，MD 父块 ID       |
| `store_name`      | string        | 店铺名称              |
| `store_id`        | string        | 店铺 ID             |
| `store_city`      | string        | 店铺所在城市            |
| `file_mtime`      | float64       | 源文件修改时间           |


向量检索：`table.search(query_vector).limit(top_k)`。

### 5.4 Faiss 索引与 GPU 加速


| 项目     | 选择                                                      |
| ------ | ------------------------------------------------------- |
| 索引类型   | `IndexFlatIP`（精确内积；万级向量 CPU 毫秒级，GPU 更快）                 |
| 维度     | 1024                                                    |
| ID 映射  | Faiss 内部 ID = 插入顺序（0, 1, 2, ...），与 `page_info.pkl` 下标对齐 |
| CPU 模式 | `faiss-cpu`，`IndexFlatIP` 直接在 CPU 上 build/search        |
| GPU 模式 | `faiss-gpu`，见下方                                         |


**faiss-gpu 启用条件**（`config.yaml → rag_qa.use_faiss_gpu: true`）：

1. 已安装 `faiss-gpu` 且 CUDA 可用。
2. 构建：`resources = faiss.StandardGpuResources()` → `gpu_index = faiss.index_cpu_to_gpu(resources, 0, cpu_index)` → GPU 上 `add` → 可选 `faiss.index_gpu_to_cpu` 落盘。
3. 检索：加载 CPU 索引后按需 `index_cpu_to_gpu` 至 GPU 执行 `search`；或进程内常驻 GPU 索引。
4. **降级**：GPU 不可用或初始化失败时，自动回退 CPU 模式并打印 WARN 日志。

**规模策略**：


| chunk 规模   | 推荐                         |
| ---------- | -------------------------- |
| < 5 万      | `IndexFlatIP` + 可选 GPU     |
| 5 万 ~ 50 万 | `IndexIVFFlat` + GPU 训练/检索 |
| > 50 万     | `IndexIVFPQ` 或 HNSW，需调参    |


当前预估 ~2 万 chunk，`IndexFlatIP` + faiss-gpu 足够。

### 5.5 BM25 索引


| 项目  | 说明                                                       |
| --- | -------------------------------------------------------- |
| 库   | `rank_bm25.BM25Okapi`                                    |
| 分词  | `jieba.lcut(text)`，过滤空白与单字符                              |
| 语料  | 建库时按 chunk 顺序构建，与 `page_info` / `metadata` 的 chunk_id 对齐 |
| 持久化 | `bm25_index.pkl`：`{bm25, tokenized_corpus, chunk_ids}`   |
| 更新  | 全量/增量 build 时与 Faiss 同步重建                                |


**混合检索融合**（见 §7.1）：

```
hybrid_score = alpha * norm_vector_score + (1 - alpha) * norm_bm25_score
```

- `alpha` 默认 `0.5`，可配置。
- 两路分数分别 min-max 归一化到 [0, 1] 后融合。
- 向量路与 BM25 路各取 `retrieve_k` 候选，**并集去重**后按 hybrid_score 排序，再送 Rerank。

### 5.6 metadata.pkl 格式

```python
{
    "a1b2c3d4e5f6g7h8": {
        "chunk_id": "a1b2c3d4e5f6g7h8",
        "source_file": "美团/商品数据/商品销售/xxx.csv",
        "file_type": "csv",
        "chunk_index": 42,           # Faiss 行号
        "row_number": 43,
        "heading_path": null,
        "parent_chunk_id": null,
        "store_name": "鲸条甄选超市（大居店）",
        "store_id": "29800447",
        "store_city": "上海",
        "data_category": "商品",
        "date_range": "20260401-20260430",
        "text": "[门店] 鲸条甄选超市（大居店） | 店铺ID: 29800447 | 城市: 上海\n[来源] ...",
        "file_mtime": 1718000000.0,
        "truncated": false
    },
    ...
}
```

键为 `chunk_id`；同时维护 `chunk_index → chunk_id` 反向索引（可在 `page_info.pkl` 中体现）。

### 5.7 stores.pkl 格式

索引内门店汇总，建库时自动生成：

```python
[
    {
        "store_id": "29800447",
        "store_name": "鲸条甄选超市（大居店）",
        "store_city": "上海",
        "chunk_count": 18432
    }
]
```

多门店扩展后，该列表包含多个元素；`stats` 命令与检索过滤均读取此文件。

### 5.8 page_info.pkl 格式

按 Faiss 行号排序的列表，**下标即 faiss_id**：

```python
[
    {
        "faiss_id": 0,
        "chunk_id": "a1b2c3d4e5f6g7h8",
        "source_file": "美团/商品数据/商品销售/xxx.csv",
        "row_number": 2,
        "heading_path": null,
        "char_offset": null,
        "store_id": "29800447"
    },
    {
        "faiss_id": 1,
        "chunk_id": "...",
        "source_file": "美团/商品数据/商品分类销售/xxx.md",
        "row_number": null,
        "heading_path": "一级类目:文具办公 > 二级类目:胶带胶水",
        "char_offset": 128,
        "store_id": "29800447"
    },
    ...
]
```

---

## 6. 索引构建流程

### 6.1 全量构建

```mermaid
flowchart TB
    A[scan_files] --> B{文件类型}
    B -->|csv| C[chunk_csv]
    B -->|xlsx| D[chunk_xlsx]
    B -->|md| E[chunk_md]
    C & D & E --> F[合并 ChunkRecord 列表]
    F --> G[batch embed bge-m3]
    G --> H[写入 LanceDB knowledge 表]
    G --> I[构建 Faiss IndexFlatIP]
    F --> BM25[构建 BM25 索引]
    H --> J[生成 metadata.pkl]
    I --> J
    BM25 --> J
    J --> K[生成 page_info.pkl + bm25_index.pkl]
    K --> L[faiss.write_index index.faiss]
```



**步骤说明**：

1. `scan_files(root="美团", exclude=["美团/订单数据"])` 返回文件路径列表。
2. 逐文件切片，汇总为 `List[ChunkRecord]`。
3. 按 `batch_size` 批量调用 `generate_embedding`。
4. **清空重建**：删除 LanceDB `knowledge` 表后全量写入；Faiss 新建索引。
5. 同步写入 `metadata.pkl`、`page_info.pkl`、`bm25_index.pkl`、`stores.pkl`、`index.faiss`（GPU 构建时落盘为 CPU 兼容格式）。
6. 打印统计：文件数、chunk 数、耗时、索引体积。

### 6.2 增量构建

触发：`build --incremental`

1. 读取已有 `metadata.pkl`，建立 `source_file → [chunk_ids]` 映射。
2. 扫描文件，对比 `file_mtime`：
  - 新文件 → 切片 + embed + 追加。
  - 修改过的文件 → 删除该文件旧 chunk（LanceDB 按 `source_file` 过滤删除 + Faiss 重建或标记删除）。
  - 未变化文件 → 跳过。
3. **Faiss 增量策略（简化）**：增量模式下仍**全量重建 Faiss 索引**（万级向量重建耗时 < 1s），保证 `faiss_id` 与 `page_info` 一致。

### 6.3 失败与日志


| 场景           | 处理                            |
| ------------ | ----------------------------- |
| 单文件读取失败      | 记录 ERROR 日志，跳过该文件，继续处理        |
| Embedding 失败 | 重试 1 次；仍失败则跳过该 chunk          |
| 建库中途崩溃       | 不写入部分索引；下次全量 build 覆盖         |
| 日志输出         | 控制台 + 可选 `data/rag/build.log` |


---

## 7. 检索与问答流程

### 7.1 混合检索 + Rerank + 父块召回

```mermaid
sequenceDiagram
    participant Q as 用户问题
    participant E as bge-m3
    participant F as Faiss
    participant B as BM25
    participant R as bge-reranker
    participant P as 父块召回
    participant M as metadata.pkl

    Q->>E: encode question
    E->>F: vector search retrieve_k
    Q->>B: BM25 search retrieve_k
    F->>M: 向量候选 chunk_ids
    B->>M: 关键词候选 chunk_ids
    M->>M: 并集去重 + hybrid_score 融合排序
    M->>R: query-chunk pairs
    R->>M: rerank 分数 + 取 top_k
    M->>P: MD 子块命中
    P->>M: 追加 parent_chunk 上下文
    M->>Q: 最终 RetrievalResult 列表
```



**步骤**：

1. 加载 `index.faiss`、`metadata.pkl`、`page_info.pkl`、`bm25_index.pkl`、`stores.pkl`（进程内缓存）。
2. **门店过滤**（可选）：若指定 `store_id`（CLI `--store-id` 或 `default_store_id`），候选 chunk 仅限该门店；单门店默认 `29800447`。
3. **向量路**：`query_vector = embed(question)` → Faiss.search（有 `data_category`/`data_domain` 时多取候选）→ `_filter_search_results`（门店 + 类别 + 领域）。
4. **向量召回日志**：控制台以表格打印 Query、来源、位置、日期范围、切片预览与 **similarity（内积/余弦）**。
5. **BM25 路**：`jieba.lcut(question)` → BM25.get_scores → 取 top `retrieve_k` → 同样可按门店 / `data_category` / `data_domain` 过滤。
6. **融合**：两路候选并集去重；各分数 min-max 归一化；`hybrid_score = alpha * vec + (1-alpha) * bm25`；按 hybrid_score 降序。
7. **Rerank**：对融合后的候选（最多 `retrieve_k` 条）逐对 `(question, chunk.text)` 调用 bge-reranker 打分；按 rerank 分数取至多 `top_k`。
8. **Rerank 绝对门槛**：丢弃 `rerank_score < score_threshold` 的切片（默认 `0.35`，与 `[agentic_search].rerank_threshold` 对齐）。`top_k` 为**上限**而非凑满配额；源数据不足时宁缺毋滥，禁止用低分噪声补位。
9. **父块召回**：仅对门槛过滤后的 hit 取 `parent_chunk_id` 非空的 MD 块，从 metadata 取父块（及祖先链）追加上下文，去重。
10. 返回 `List[RetrievalResult]`。

**`data_category` 过滤**：`filter_by_data_category(chunk_ids, metadata, cat)` 要求 `metadata[cid].data_category` 与入参完全相等（商品/服务/交易/流量）。**仅类别**过滤后向量路为空时可回退全库召回（日志 WARN）。

**`data_domain` 过滤**：`filter_by_data_domain` 要求领域相等；缺省字段时从 `source_file` 推断。有领域时不因空结果回退全库。

**RetrievalResult 结构**：


| 字段                  | 说明                |
| ------------------- | ----------------- |
| `score`             | Rerank 分数（最终排序依据） |
| `vector_score`      | 向量内积相似度           |
| `bm25_score`        | BM25 原始分          |
| `hybrid_score`      | 融合分（Rerank 前）     |
| `is_parent_context` | 是否为父块上下文（非直接命中）   |
| `text`              | chunk 原文          |
| `source_file`       | 源文件               |
| `row_number`        | 行号（如有）            |
| `heading_path`      | 标题路径（如有）          |
| `parent_chunk_id`   | 父块 ID（如有）         |
| `store_name`        | 店铺名称              |
| `store_id`          | 店铺 ID             |
| `store_city`        | 店铺所在城市            |
| `date_range`        | 日期区间              |


**BM25 适用场景**：SKU 码（如 `49387977967`）、商品条码、订单号片段、店内码等**精确字符匹配**，弥补纯向量语义检索的不足。

### 7.1.1 检索过程追踪（RetrievalTrace）

`search()` 在执行各阶段时同步写入 `RetrievalTrace` 结构，并通过 `logging` 输出过程日志（控制台 + `data/rag/build.log`）。CLI 在 `ask` / `chat` / `search` 子命令中调用 `print_retrieval_output()` 将追踪信息格式化打印。

**Langfuse 埋点**（`[langfuse] enabled` 且凭证完整时）：

| Span | 父级 | 内容 |
| --- | --- | --- |
| `rag_search` | `execute_worker`（Agentic Search RAG 轨）或独立调用 | input：question / top_k / retrieve_k / store_id / data_category；output：`step_ms`、`total_ms`、direct/parent 命中数、`top_hits`（最多 5） |
| `rag_load_index` / `rag_embedding` / `rag_faiss` / `rag_bm25` / `rag_hybrid_merge` / `rag_rerank` / `rag_parent_recall` | `rag_search` | 与 `RetrievalTrace.step_ms` 各阶段一一对应 |

未启用 Langfuse 时上述 span 为空操作，不影响检索行为。控制台向量召回表仍独立输出（`_log_vector_recall_slices`）。


| 字段                        | 说明                                                                                                    |
| ------------------------- | ----------------------------------------------------------------------------------------------------- |
| `query`                   | 用户输入问题                                                                                                |
| `store_id`                | 门店过滤 ID                                                                                               |
| `retrieve_k` / `top_k`    | 检索参数                                                                                                  |
| `use_bm25` / `use_rerank` | 是否启用 BM25 / Rerank                                                                                    |
| `alpha`                   | 混合融合权重                                                                                                |
| `vec_results`             | Faiss 向量路候选 `(chunk_id, score)[]`                                                                     |
| `bm25_results`            | BM25 路候选 `(chunk_id, score)[]`                                                                        |
| `merged`                  | 融合后候选 `(chunk_id, hybrid, vec, bm25)[]`                                                               |
| `reranked`                | Rerank 后 `(chunk_id, score)[]`                                                                        |
| `parent_ids`              | 父块召回追加的 chunk_id 列表                                                                                   |
| `step_ms`                 | 各阶段耗时（ms）：`load_index` / `embedding` / `faiss` / `bm25` / `hybrid_merge` / `rerank` / `parent_recall` |
| `metadata`                | 索引 metadata 引用，用于格式化候选摘要                                                                              |


**过程日志阶段**（对应 `search()` 内 logger.info）：

1. 加载索引
2. Query Embedding
3. Faiss 向量检索（含 store_id / data_category 过滤后候选数；随后表格打印相似度）
4. BM25 关键词检索（`--no-bm25` 时跳过）
5. 混合融合（alpha 加权、去重排序）
6. Rerank 重排（`--no-rerank` 时跳过，取 hybrid top_k）
7. MD 父块召回

### 7.1.2 控制台检索输出

用户输入 query 后，CLI 默认打印以下块（`ask` / `chat` / `search` 均启用；`search` 不调用 LLM）：

**【向量召回】**（Faiss 后立即输出）：表格列含 Query、来源文件、位置（行号/标题）、日期范围、切片预览、`similarity`（向量内积，等价余弦）。实现：`_format_vector_recall_table` / `_log_vector_recall_slices`。

**【检索过程】**：Query、检索参数、7 步阶段耗时与候选摘要（各路 top 5 预览）。

**【检索切片】**：最终返回的全部切片全文，含来源、定位、门店、chunk_id、各分数（父块无分数）。

**【回答】** / **【引用来源】**：仅 `ask` / `chat` 在检索输出之后展示 LLM 答案与引用列表。

`search` 子命令示例输出：

```
【检索过程】
Query: 4月流量转化情况
参数: retrieve_k=20, top_k=5, alpha=0.50, store_id=29800447, bm25=开, rerank=开
  1. 加载索引        12.3 ms
  2. Query Embedding 45.6 ms
  3. Faiss 向量检索  8.2 ms -> 20 条候选
  1. vec=0.7234 | 美团/流量数据/门店流量明细/...csv | 行号: 15 | id=a1b2c3d4
  ...
  4. BM25 关键词检索 32.1 ms -> 18 条候选
  ...
  5. 混合融合        0.5 ms -> 20 条去重候选
  ...
  6. Rerank 重排     98.7 ms -> 5 条
  ...
  7. MD 父块召回     0.2 ms -> 追加 1 个父块
  总耗时: 197.6 ms

【检索切片】
共 6 条 (直接命中 5, 父块上下文 1)

--- 切片 1 [父块] ---
来源:     美团/商品数据/商品分类销售/20260401-...md
定位:     一级类目:坚果蜜饯
...
内容:
[门店] 鲸条甄选超市（大居店） | ...
```

`ask` / `chat` 在【检索过程】【检索切片】之后继续输出【回答】与【引用来源】。

### 7.2 上下文组装

将 top_k 个直接命中 chunk + 父块上下文拼接为 LLM 上下文：

```
===参考片段 1（门店: {store_name}, 来源: {source_file}, 行号/标题: {loc}, Rerank: {score:.3f}）===
{text}

===父块上下文（来源: {parent_source}, 标题: {parent_heading}）===
{parent_text}

===参考片段 2 ...===
...
```

- 默认 `top_k = 5`（Rerank 后**最多**保留数，经 `score_threshold` 过滤后可少于 top_k），`retrieve_k = 20`（混合检索候选数）。
- `score_threshold` 默认 `0.35`（与 `[agentic_search].rerank_threshold` 对齐）：低于门槛的切片不入证据，不为凑满配额补低分片。
- 父块上下文不计入 top_k，但占用 token 预算。
- 总上下文 token 上限建议 6000（预留 generation 空间），超出时从低分 chunk 开始截断（父块上下文优先保留）。

### 7.3 LLM 问答

**约束**：LLM 输入上下文**仅**来自混合检索 + Rerank + 父块召回后的片段，禁止调用其他数据源。

```mermaid
sequenceDiagram
    participant User
    participant CLI
    participant RAG as 检索模块
    participant LLM as AGICTO/qwen3.7-plus

    User->>CLI: 输入问题
    CLI->>RAG: search(question)
    RAG->>CLI: top_k chunks
    CLI->>LLM: system + context + question
    LLM->>CLI: 生成答案
    CLI->>User: 答案 + 引用来源列表
```



**LLM 调用**（对齐 `at/DEV_AGI进行LLM请求.py`）：

- 客户端：`OpenAI(api_key, base_url)` 兼容 AGICTO。
- 模型：`qwen3.7-plus`。
- 消息结构：
  - `system`：`build_rag_system_prompt()`（来自 prompt.yaml，运行时注入 `{current_date}` / `{current_year}`）
  - `user`：上下文 + 用户问题

**System Prompt 组装顺序**（`build_rag_system_prompt()`）：

1. `system_prompt`：角色、业务背景、基础回答规则
2. `anti_hallucination_rules`：反幻觉约束（禁止编造数值/名称、禁止跨片段混用、时间范围不匹配须说明等）
3. `date_time_rules`：日期时间解析规则（注入 `current_date`、`current_year` 后追加）
4. `response_guidelines`：输出格式要求

**日期时间规则要点**：


| 用户表述                     | 处理方式                     |
| ------------------------ | ------------------------ |
| 未写年份（如「5月19日」「5-19」）     | 默认当前年份 `{current_year}`  |
| 相对时间（「今天」「昨天」「本月」「上周」）   | 以运行日 `{current_date}` 推算 |
| 明确年份（如「2025年5月19日」）      | 严格使用用户指定年份               |
| 片段 `date_range` 与问题时间不一致 | 须说明数据实际覆盖范围，不得强行作答       |


**反幻觉约束要点**：仅引用【参考片段】内已有字段；检索为空或无关时不得作答；汇总计算不得补全缺失项。

**输出格式**（CLI 展示）：

```
【检索过程】
Query: ...
参数: retrieve_k=20, top_k=5, ...
  1. 加载索引        ...
  2. Query Embedding ...
  ...（7 步阶段日志）

【检索切片】
--- 切片 1 [命中] ---
来源: ...
内容:
...

【回答】
{LLM 生成的自然语言答案}

【引用来源】
1. [鲸条甄选超市（大居店）] 美团/商品数据/商品分类销售/20260401-...md | 一级类目:坚果蜜饯 > 二级类目:花生 (Rerank: 0.92)
2. [鲸条甄选超市（大居店）] 美团/流量数据/门店流量明细/...csv | 行号: 15 (Rerank: 0.85)
3. [父块][鲸条甄选超市（大居店）] 美团/商品数据/商品分类销售/20260401-...md | 一级类目:坚果蜜饯
```

`search` 子命令仅输出【检索过程】与【检索切片】，不调用 LLM。

---

## 8. CLI 接口设计

计划入口：`python data/rag/rag_qa.py <subcommand> [options]`

### 8.1 子命令


| 子命令                     | 功能                  | 示例                                                  |
| ----------------------- | ------------------- | --------------------------------------------------- |
| `build`                 | 全量扫描建库              | `python data/rag/rag_qa.py build`                   |
| `build --incremental`   | 增量更新                | `python data/rag/rag_qa.py build --incremental`     |
| `build --stages`        | 按 config `build_stages` 分阶段全量建库 | `python data/rag/rag_qa.py build --stages`          |
| `build --stage <前缀>`  | 仅建库指定阶段路径前缀         | `python data/rag/rag_qa.py build --stage "美团/商品数据/商品销售" --force-stage` |
| `delete-stage --stage`  | 删除指定阶段索引数据（不重建）     | `python data/rag/rag_qa.py delete-stage --stage "美团/商品数据/商品销售"` |
| `ask`                   | 单次问答                | `python data/rag/rag_qa.py ask "4月胶带胶水类目的销售额是多少？"`  |
| `chat`                  | 交互式多轮               | `python data/rag/rag_qa.py chat`                    |
| `stats`                 | 索引统计                | `python data/rag/rag_qa.py stats`                   |
| `search`                | 仅检索不调用 LLM（调试）      | `python data/rag/rag_qa.py search "流量转化" --top-k 3` |
| `eval`                  | 检索 Hit Rate / MRR 评测 | `python data/rag/rag_qa.py eval --verbose`          |
| `backfill-registry`     | 从 metadata 回填 chunk_registry | `python data/rag/rag_qa.py backfill-registry` |
| `build --filter 202604` | 仅建库路径含子串的文件（集成测试加速） | `python data/rag/rag_qa.py build --filter 202604`   |


### 8.2 通用参数


| 参数             | 默认值               | 说明                   |
| -------------- | ----------------- | -------------------- |
| `--config`     | 项目根 `config.yaml` | 配置文件路径               |
| `--top-k`      | 5                 | Rerank 后保留数量         |
| `--retrieve-k` | 20                | 混合检索候选数量             |
| `--no-rerank`  | false             | 跳过重排（调试用）            |
| `--no-bm25`    | false             | 仅用向量检索（调试用）          |
| `--root`       | `美团`              | 扫描根目录                |
| `--exclude`    | `美团/订单数据`         | 排除目录（可多次指定）          |
| `--store-id`   | `29800447`        | 检索时按店铺 ID 过滤（多门店扩展用） |
| `--force-stage` | false             | 与 `--stage` 联用，强制重做该阶段（覆盖已有 chunk） |

`eval` 子命令额外参数：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--top-k` | （按用例） | 统一 top_k；省略时与 §16.4 集成用例各自 `top_k` 一致 |
| `--verbose` / `-v` | false | 打印逐条 Hit / RR 明细 |
| `--json` | false | JSON 输出（含 `hit_rate`、`mrr`、`cases`） |
| `--no-rerank` | false | 跳过重排（对比实验用） |
| `--no-bm25` | false | 跳过 BM25（对比实验用） |


### 8.3 chat 交互约定

```
美团知识库问答 CLI（输入 exit 退出）
> 4月门店曝光人数趋势如何？

【检索过程】
Query: 4月门店曝光人数趋势如何？
...

【检索切片】
--- 切片 1 [命中] ---
...

【回答】...
【引用来源】...

> exit
再见。
```

- 多轮对话：每轮独立检索（不维护对话历史向量），可将上一轮 Q/A 作为 LLM 上下文（可选，默认仅当前轮）。
- 输入 `exit` / `quit` / `q` 退出。

### 8.4 stats 输出示例

```
=== RAG 索引统计 ===
门店:         鲸条甄选超市（大居店） (ID: 29800447, 上海)
源文件数:     35
Chunk 总数:   18,432
  - csv:      15,102
  - md:       2,830
  - xlsx:     500
Faiss 索引:   data/rag/faiss_index/index.faiss (72.1 MB, GPU: enabled)
BM25 索引:    data/rag/faiss_index/bm25_index.pkl
Rerank 模型:  D:/dev/models/BAAI/bge-reranker-v2-m3
LanceDB:      data/rag/lancedb_data/knowledge.lance
最后构建时间: 2026-06-25 14:30:00
```

---

## 9. 配置项

### 9.1 config.yaml 新增节点

```yaml
# rag_qa 模块（data/rag/rag_qa.py）配置项
rag_qa:
  # 门店元数据（建库时写入每个 chunk，为多门店扩展预留）
  store:
    store_name: "鲸条甄选超市（大居店）"
    store_id: "29800447"
    store_city: "上海"
  default_store_id: "29800447"    # 检索默认过滤；单门店与 store_id 相同

  # Embedding 模型路径
  embedding_model: "D:/dev/models/BAAI/bge-m3"
  embedding_dim: 1024
  normalize_embeddings: true
  batch_size: 128

  # Rerank 模型路径
  rerank_model: "D:/dev/models/BAAI/bge-reranker-v2-m3"
  rerank_batch_size: 16

  # Faiss GPU
  use_faiss_gpu: true             # GPU 不可用时自动降级 CPU

  # BM25 混合检索
  hybrid_alpha: 0.5               # 向量权重，BM25 权重 = 1 - alpha
  retrieve_k: 20                  # 混合检索候选数
  top_k: 5                        # Rerank 后保留数

  # 向量库路径
  lancedb_path: "data/rag/lancedb_data"
  faiss_index_path: "data/rag/faiss_index"

  # 扫描配置
  scan_root: "美团"
  scan_exclude:
    - "美团/订单数据"

  # 分阶段建库顺序（build --stages）；每阶段完成后落盘，支持断点续建
  build_stages:
    - "美团/交易数据"
    - "美团/商品数据/商品分类销售"
    - "美团/商品数据/商品销售"
    - "美团/服务数据"
    - "美团/流量数据"
    - "美团/商品列表.xlsx"

  # 检索与问答
  # Rerank 证据绝对门槛（与 [agentic_search].rerank_threshold 对齐）；低于此分不入证据
  score_threshold: 0.35
  max_context_tokens: 6000
  parent_recall_enabled: true     # MD 父块召回开关

  # LLM（AGICTO）；凭证从环境变量读取，与 at/DEV_AGI进行LLM请求.py 一致
  # DEV_AGI_API_KEY、DEV_AGI_URL
  llm_model: "qwen3.7-plus"

  # XLSX 特殊行号（商品列表等）
  xlsx_header_row: 1              # 列名所在行（1-based）
  xlsx_data_start_row: 3          # 数据起始行（1-based）
```

### 9.2 prompt.yaml 新增节点

```yaml
# rag_qa 知识库问答提示词
rag_qa:
  system_prompt: |
    ===角色
    你是美团运营数据分析助手，专为鲸条甄选超市（大居店）的运营报表数据回答问题。

    ===业务背景
    - 数据来源：美团平台导出的商品、流量、交易、服务类报表文件
    - 门店：鲸条甄选超市（大居店）（店铺ID：29800447，城市：上海）
    - 数据类型：商品销售、类目热销、流量明细、财务汇总、评价分析等

    ===回答规则
    1. 仅基于【参考片段】中的数据回答，不得臆造数字、日期或商品名称
    2. 若参考片段不足以回答，明确说明「现有资料中未找到相关信息」
    3. 不得假设存在未召回的数据；未召回即视为无资料
    4. 回答中涉及的具体数值须与参考片段一致
    5. 适当归纳趋势，但不可超出片段支撑范围
    6. 使用中文回答，数字保留与原文一致的小数位

  anti_hallucination_rules: |
    ===反幻觉约束
    1. 仅使用【参考片段】中已出现的数字、日期、商品名称、类目名称与指标，禁止编造或推测未出现的数值
    2. 禁止引用参考片段中不存在的文件、行号、标题路径或门店信息
    3. 不得将不同片段的数据张冠李戴（如把 A 类目的销售额说成 B 类目）
    4. 不得因「常识」或「经验」补充片段未记载的趋势、原因或对比结论
    5. 若用户问题涉及的时间范围在参考片段的 date_range 之外，明确说明「现有资料未覆盖该时段」
    6. 若检索结果为空或片段与问题无关，仅回复「现有资料中未找到相关信息」，不得尝试作答
    7. 汇总、排名、占比等计算只能基于片段内已有字段，不得自行假设缺失项为 0 或补全

  date_time_rules: |
    ===日期时间规则
    - 当前日期：{current_date}，当前年份：{current_year}
    - 用户提问涉及日期但未明确年份时（如「5月19日」「5-19」），默认使用当前年份 {current_year}，理解为 {current_year}-MM-DD
    - 用户说「今天」「昨天」「本月」「上周」「本季度」等相对时间时，以当前日期 {current_date} 为基准推算具体日期或区间
    - 用户明确写出年份时（如「2025年5月19日」「20260401-20260430」），严格使用用户指定的年份或日期，不得替换为当前年份
    - 参考片段文件名或 date_range 字段中的日期区间（如 20260401-20260430）表示该片段数据的统计范围，回答时须与问题所指时间对齐；若片段区间与问题时间不一致，须说明数据实际覆盖范围

  response_guidelines: |
    ===输出格式
    1. 先给出简洁直接的答案
    2. 如需列举数据，使用 Markdown 表格或列表
    3. 不要输出「根据参考片段」等冗余前缀
    4. 不要重复粘贴完整参考片段

  user_prompt_template: |
    以下是与问题相关的参考片段：

    {context}

    ===用户问题
    {question}

    请根据参考片段回答用户问题。

  # CLI chat 欢迎语
  chat_welcome: |
    美团知识库问答 CLI
    输入问题开始查询，输入 exit 退出。
```

---

## 10. 业务逻辑域与核心方法清单

模块按职责划分为 6 个业务域。

### 10.1 配置加载域


| 方法                          | 职责                                                                                                       |
| --------------------------- | -------------------------------------------------------------------------------------------------------- |
| `load_config()`             | 读取 `config.yaml`，按 mtime 缓存                                                                              |
| `load_prompts()`            | 读取 `prompt.yaml` 中 `rag_qa` 节点                                                                           |
| `get_rag_qa_config()`       | 返回 `config.yaml → rag_qa`                                                                                |
| `get_store_config()`        | 返回当前门店 `store_name / store_id / store_city`                                                              |
| `get_agicto_credentials()`  | 从 `config.yaml → rag_qa` 获取 LLM API 凭证                                                                   |
| `build_rag_system_prompt()` | 组装 system prompt（system_prompt + anti_hallucination_rules + 注入日期的 date_time_rules + response_guidelines） |


### 10.2 文件扫描与切片域


| 方法                                                 | 职责                              |
| -------------------------------------------------- | ------------------------------- |
| `scan_files(root, exclude, extensions)`            | 递归扫描，返回文件路径列表                   |
| `parse_date_range(filename)`                       | 从文件名解析日期区间                      |
| `infer_data_category(filepath)`                    | 推断数据类别                          |
| `infer_data_domain(filepath)`                      | 推断数据领域（细于类别）                  |
| `resolve_chunk_data_domain(meta)`                  | 读 data_domain，缺省则从 source_file 推断 |
| `chunk_csv(filepath)`                              | CSV 按行切片 → `List[ChunkRecord]`  |
| `chunk_xlsx(filepath, header_row, data_start_row)` | XLSX 按行切片                       |
| `chunk_md(filepath)`                               | MD 按全部标题层级切片，写入 parent_chunk_id |
| `chunk_file(filepath)`                             | 按扩展名分发到上述切片方法                   |
| `inject_store_metadata(chunk, store)`              | 为 chunk 写入 store 字段与文本前缀        |
| `build_stores_summary(chunks)`                     | 汇总门店列表，生成 stores.pkl            |
| `resolve_parent_chunks(chunk_ids, metadata)`       | MD 父块召回，返回需追加的父块列表              |


### 10.3 Embedding 与 Rerank 域


| 方法                                             | 职责                         |
| ---------------------------------------------- | -------------------------- |
| `get_embedding_model()`                        | 懒加载 SentenceTransformer 单例 |
| `generate_embedding(text)`                     | 单条文本 → float32[1024]（持 `local_model_lock`） |
| `generate_embeddings_batch(texts, batch_size)` | 批量编码（持锁）                   |
| `get_rerank_model()`                           | 懒加载 CrossEncoder 单例        |
| `rerank(query, chunks, top_k)`                 | bge-reranker 对候选重排（持锁）     |
| `local_model_lock()`                           | 本地 ST/CE 推理互斥（mixed 并行时串行化） |
| `warmup_models(include_rerank, include_index)` | 预热模型 + Faiss/BM25 + 空推理   |


### 10.4 向量存储域


| 方法                                                                        | 职责                        |
| ------------------------------------------------------------------------- | ------------------------- |
| `init_lancedb(path)`                                                      | 连接 LanceDB                |
| `write_chunks_to_lancedb(chunks, vectors)`                                | 全量或 upsert 写入 knowledge 表 |
| `delete_chunks_by_source_file(source_file)`                               | 按源文件删除 LanceDB 记录         |
| `build_faiss_index(vectors, use_gpu)`                                     | 构建 IndexFlatIP，可选 GPU     |
| `build_bm25_index(chunks)`                                                | 构建 BM25Okapi 语料并持久化       |
| `save_persistence(faiss_index, metadata, page_info, bm25, stores, paths)` | 保存全套索引文件                  |
| `load_persistence(paths)`                                                 | 加载索引到内存                   |
| `filter_by_store_id(candidates, store_id)`                                | 按 store_id 过滤检索候选         |
| `filter_by_data_category(chunk_ids, metadata, data_category)`             | 按 metadata.data_category 过滤候选 |
| `filter_by_data_domain(chunk_ids, metadata, data_domain)`                 | 按 metadata.data_domain 过滤候选 |
| `_filter_search_results(results, metadata, store_id, data_category, data_domain)` | 得分列表上门店 + 类别 + 领域联合过滤 |
| `search_faiss(query_vector, retrieve_k)`                                  | Faiss 向量检索                |
| `search_bm25(query, retrieve_k)`                                          | BM25 关键词检索                |
| `hybrid_merge(vec_results, bm25_results, alpha)`                          | 融合两路候选并去重                 |
| `_format_vector_recall_table` / `_log_vector_recall_slices`                | 向量召回 Query+切片+similarity 表格 |


### 10.5 问答域


| 方法                                 | 职责                                                                |
| ---------------------------------- | ----------------------------------------------------------------- |
| `build_index(full=True)`           | 建库入口（扫描 → 切片 → embed → BM25 → 双写 → 持久化）                           |
| `search(question, top_k, …, data_category=None, data_domain=None)` | 混合检索 + Rerank + 父块召回；可选按类别/领域过滤；`return_trace=True` 返回 `RetrievalTrace` |
| `backfill_data_domain(dry_run=False)` | 从 source_file 回填 metadata.data_domain（不重算向量） |
| `build_context(retrieval_results)` | 组装 LLM 上下文（含父块段落）                                                 |
| `ask_llm(question, context)`       | 调用 AGICTO LLM                                                     |
| `ask(question)`                    | 纯 RAG 链路：向量库检索 + LLM 完整问答；`print_retrieval=True` 时打印过程与切片         |
| `format_citations(results)`        | 格式化引用来源                                                           |
| `print_retrieval_trace(trace)`     | 控制台打印检索 7 步过程日志                                                   |
| `print_retrieval_chunks(results)`  | 控制台打印检索切片全文                                                       |
| `print_retrieval_output(...)`      | 过程日志 + 切片统一入口                                                     |
| `run_cli()`                        | argparse 入口，分发子命令                                                 |


### 10.6 方法调用关系

```mermaid
flowchart TB
    CLI[run_cli] --> Build[build_index]
    CLI --> Ask[ask]
    CLI --> Chat[chat loop]
    CLI --> Stats[stats]

    Build --> Scan[scan_files]
    Scan --> Chunk[chunk_file]
    Chunk --> Embed[generate_embeddings_batch]
    Embed --> LDB[write_chunks_to_lancedb]
    Embed --> FAISS[build_faiss_index]
    Chunk --> BM25[build_bm25_index]
    FAISS --> Save[save_persistence]
    BM25 --> Save

    Ask --> Search[search]
    Search --> Load[load_persistence]
    Search --> FE[generate_embedding]
    FE --> SF[search_faiss]
    Search --> SB[search_bm25]
    SF --> HM[hybrid_merge]
    SB --> HM
    HM --> RR[rerank]
    RR --> PR[resolve_parent_chunks]
    PR --> Ctx[build_context]
    Ctx --> LLM[ask_llm]
```



---

## 11. 预估规模


| 指标           | 实测（2026-06-27 全量 build）              |
| ------------ | ------------------------------------ |
| 源文件数         | 36                                   |
| CSV 总行数      | ~15,000（商品销售 5×3000，导入前去重 −888 行）   |
| MD chunk 数   | ~1,307（商品分类销售 5 文件，一级块子标题截断后）    |
| 商品销售 chunk  | ~13,691（去重后按行切片）                    |
| XLSX chunk 数 | ~8,529（商品列表）                         |
| **Chunk 总数** | **25,143**                           |
| 向量存储         | 1024 dim × 4 byte × 25,143 ≈ 98 MB（纯向量） |
| index.faiss  | ~98 MB                               |
| metadata.pkl | ~50 MB（含 text 副本）                   |
| LanceDB      | ~150 MB                              |


单次检索（IndexFlatIP + BM25 + Rerank, 2 万向量）：向量 < 10ms、BM25 < 50ms、Rerank ~100ms（取决于候选数与 GPU）。

---

## 12. 关键设计决策


| 决策                    | 理由                                                                        |
| --------------------- | ------------------------------------------------------------------------- |
| LanceDB + Faiss 双存储   | LanceDB 便于增量管理与 metadata 过滤查询；Faiss 提供高效向量检索与 `.faiss` 文件持久化              |
| BM25 + 向量混合检索         | 向量擅长语义匹配；BM25 擅长 SKU 码、条码、订单号片段等精确字符匹配；融合后召回更全                            |
| bge-reranker 重排       | 混合检索候选数较多（retrieve_k=20），CrossEncoder 精排提升 top_k 质量                       |
| MD 父块召回               | 子块（二级类目）命中时自动带上父块（一级类目）上下文，避免层级信息丢失                                       |
| faiss-gpu             | 数据量增长时 GPU 加速 build/search；不可用时自动降级 CPU                                   |
| Faiss 检索、LanceDB 管理   | 检索走 Faiss（快）；增删改查 metadata 走 LanceDB（灵活）；两者向量保持一致                         |
| 排除订单数据                | 订单明细原始文件不在本次知识库索引范围，按扫描策略约定排除                                             |
| MD 全层级切片              | 二级类目块粒度适合「某类目销售额」类问题；一级类目块保留汇总上下文；每个标题节点独立可检索                             |
| CSV 按行切片              | 每行即一条业务记录，与美团导出格式一致；列名作为上下文保证语义完整                                         |
| IndexFlatIP           | 当前万级向量足够；超 5 万可升级 IVF                                                     |
| CLI 交互                | 轻量部署，无需 Web 服务                                                            |
| 门店元数据写入每个 chunk       | 单门店阶段统一配置；metadata / text / LanceDB 均含 store 字段，为多门店按 store_id 过滤与分库扩展打基础 |
| Prompt 外置 prompt.yaml | 提示词统一外置，便于管理与迭代                                                           |


---

## 13. 后续扩展点（本次不实现）


| 扩展     | 说明                                                       |
| ------ | -------------------------------------------------------- |
| Web UI | Gradio / Streamlit 界面                                    |
| 多门店分库  | 按门店分目录扫描、多 store 配置映射；检索 `--store-id` 切换（metadata 字段已预留） |


---

## 14. 依赖与环境


| 依赖                        | 用途                                               |
| ------------------------- | ------------------------------------------------ |
| `sentence-transformers`   | 加载 bge-m3（Embedding）与 bge-reranker（CrossEncoder） |
| `faiss-gpu` 或 `faiss-cpu` | 向量索引；优先 faiss-gpu，不可用则 faiss-cpu                 |
| `rank-bm25`               | BM25 关键词检索                                       |
| `jieba`                   | 中文分词（BM25 语料与查询）                                 |
| `lancedb`                 | 向量表管理                                            |
| `pandas`                  | CSV/XLSX 读取                                      |
| `openpyxl`                | XLSX 支持                                          |
| `pyyaml`                  | 配置加载                                             |
| `openai`                  | AGICTO 兼容 LLM 客户端                                |
| `numpy`                   | 向量运算                                             |


**模型文件**：


| 模型           | 路径                                      |
| ------------ | --------------------------------------- |
| bge-m3       | `D:/dev/models/BAAI/bge-m3`             |
| bge-reranker | `D:/dev/models/BAAI/bge-reranker-v2-m3` |


**内存占用**：Embedding + Rerank 模型首次加载合计约 3~4 GB 内存，建议进程内单例或按需加载。

---

## 14. 约束条件 (Constraints)

### C1: 扫描排除
- `美团/订单数据/**` 必须排除，不得索引订单 CSV 原始文件

### C2: 检索仅本地
- 问答答案必须基于已索引 chunk，禁止编造未召回的数值

### C3: 混合检索
- search 路径须 BM25 + Faiss 混合，经 bge-reranker 重排后组装上下文

### C4: MD 父块召回
- MD 切片命中子块时须召回父块上下文，避免类目层级信息丢失

### C5: 门店元数据
- 每个 chunk 须写入门店元数据（鲸条甄选超市 / 29800447 / 上海）

### C6: 集成测试
- 24 条 search 用例 + 索引完整性须通过 `@pytest.mark.integration` 门禁

---

## Harness 门禁（Guides + Sensors）

> 全局 Harness 规格：[`spec/harness_system.md`](harness_system.md)。全局注册表：[`harness/registry.yaml`](../harness/registry.yaml)。

### 本模块约束（Inform）

| 约束 ID | 标题 | Harness 测试类 |
| --- | --- | --- |
| `rag_qa.C1`～`C6` | 扫描排除、检索仅本地、混合检索、父块召回、门店元数据、集成测试 | `tests/test_harness_verify_rag.py` |

Constrain：`scan_files` 硬排除 `美团/订单数据`（C1，与 [`spec/data_cleaning.md`](data_cleaning.md) C5 一致）。

### 何时跑 Harness

| 场景 | 命令 |
| --- | --- |
| 修改 `rag_qa.py` / 切片策略 / `[rag_qa]` 配置后 | `python harness/run.py --all` |
| **建库或增量索引后** | `python harness/run.py --all --integration`（含 24 条 search + 6 月回归） |
| 仅 RAG 单元 + Harness 约束 | `python -m pytest tests/test_harness_verify_rag.py tests/test_rag_qa_*.py -m "not integration" -q` |
| 切片准确性全链路（需已 build） | `python -m pytest tests/test_rag_qa_integration.py -m integration` |
| 检索 Hit Rate / MRR 报告 | `python data/rag/rag_qa.py eval --verbose`（§16.7） |
| 日常启动 Web / Gateway | **不强制**跑 Harness |

### 命令速查

```bash
python harness/run.py --all
python data/rag/rag_qa.py build --stages          # 集成测试前置
python harness/run.py --all --integration
python data/rag/rag_qa.py eval --verbose       # 检索指标报告（§16.7）
```

---

## 15. 变更记录


| 日期         | 说明                                                                                        |
| ---------- | ----------------------------------------------------------------------------------------- |
| 2026-06-25 | 初版方案：扫描规则、切片策略、Faiss + LanceDB 双存储、CLI 问答流程                                               |
| 2026-06-25 | 移除 sql_vanna 对比与 SQL 路径描述，收敛为纯向量库检索方案                                                     |
| 2026-06-25 | 纳入 BM25 混合检索、bge-reranker 重排、MD 父块召回、faiss-gpu                                            |
| 2026-06-25 | 每个 chunk 写入门店元数据（鲸条甄选超市·29800447·上海），新增 stores.pkl                                        |
| 2026-06-25 | 新增 RetrievalTrace 与控制台检索输出：ask/chat/search 打印过程日志与切片全文                                    |
| 2026-06-25 | prompt.yaml rag_qa 新增反幻觉约束与日期时间规则，build_rag_system_prompt 运行时注入 current_date/current_year |
| 2026-06-25 | 新增 tests/ TDD 测试套件与 §16 测试方案                                                              |
| 2026-06-25 | §16.4 扩展 24 条切片验证问题；新增 @pytest.mark.integration 全链路 search 测试                             |
| 2026-06-27 | MD 一级块子标题截断（§3.4）；CSV 全行去重（§3.2）；`build_stages` 拆分商品分类/商品销售；`delete-stage` CLI |
| 2026-06-27 | 全量 6 阶段 build 完成：25,143 chunks；集成用例对齐 202604 路径约束与 top_k 调参；§11 规模更新实测值        |
| 2026-07-05 | §16.6 6 月数据导入 TDD（`test_june_data_integration.py`）；共享 `rag_integration_helpers.py`；`conftest` 增加 MySQL fixture |
| 2026-07-08 | §Harness 门禁；§16.4 流量类用例对齐 6 月索引（`seed_02`/`ext_05`/`ext_07` 使用 `source_file_contains_any`） |
| 2026-07-09 | 新增 §16.7 检索评测（`data/rag/rag_eval.py`、`eval` CLI）；`rag_integration_helpers` 抽取 `check_search_case` / `run_retrieval_eval` |
| 2026-07-09 | 双轨 NoAdd：`data/data_sync.py` `content_hash` + `chunk_registry.pkl`；建库前 `filter_chunks_noadd`；`backfill-registry` CLI |
| 2026-07-23 | 检索支持 `data_category` 硬过滤（空结果可回退全库）；Faiss 后控制台表格打印 Query/切片/similarity |
| 2026-07-23 | `search()` Langfuse：`rag_search` + 阶段子 span（embedding/faiss/rerank 等），output 含 step_ms 与 top_hits |
| 2026-07-23 | 分类命中后时间硬过滤 + `time_overlap` 加权（`time_start`/`time_end`）；配置 `time_hard_filter_with_category` / `time_overlap_lambda_*` |
| 2026-07-23 | **分类∩时间子集内检索**：`build_allowed_chunk_ids` + `search_*_in_allowed`；默认 `time_fallback_relax_category=false` 禁止错月回退 |
| 2026-07-24 | **data_domain 领域硬过滤**：路径推断 8 类领域；检索 `category∩domain∩time`；意图层 `infer_data_domain` + SubTask 传递；`backfill-domain` CLI |
| 2026-07-27 | **类目汇总方案一**：意图强制 `商品分类销售`；SubTask `disable_bm25` 防 CSV 翻盘 |
| 2026-07-27 | **Rerank 绝对门槛**：`score_threshold=0.35`（对齐 `rerank_threshold`）；低于门槛不入证据、不凑满 top_k；父块仅基于过滤后 hit |
| 2026-08-06 | **首问加速**：`warmup_models` 预热 ST/CE + `load_persistence` + 空推理；`local_model_lock` 串行 encode/rerank；供 SQL/意图漏斗共享单例 |


---

## 16. TDD 测试方案（红-绿-重构）

测试代码统一放在 `tests/` 目录，使用 **pytest**，遵循 **红 → 绿 → 重构** 循环：先写失败用例（红），实现或修正 `data/rag/rag_qa.py` 使通过（绿），再在不改行为前提下整理代码（重构）。

### 16.1 目录结构

```
tests/
├── conftest.py                   # rag_qa / MySQL fixture、mini 索引
├── rag_integration_helpers.py    # search 断言、Hit Rate/MRR 评测（RAG 集成共享）
├── rag_qa_integration_cases.py   # §16.4 共 24 条切片验证用例（4 种子 + 20 扩展）
├── test_rag_qa_eval.py           # §16.7 检索指标单元测试（mock，不加载 bge）
├── june_data_cases.py            # §16.6 6 月导入用例常量
├── test_june_data_integration.py # §16.6 6 月 MySQL + RAG 导入与历史回归
├── test_rag_qa_scan_parse.py     # §2 扫描、日期解析、类别推断、门店配置
├── test_rag_qa_chunking.py       # §3 CSV/MD/XLSX 切片、父块、stores 汇总
├── test_rag_qa_retrieval.py      # §5/§7 混合融合、Faiss/BM25、持久化、search mock
├── test_rag_qa_prompt_qa.py      # §7.3/§9.2 prompt 组装、检索输出、ask/CLI mock
└── test_rag_qa_integration.py    # §16.4 @pytest.mark.integration 全链路 search
├── test_harness_verify_rag.py    # Harness C1～C6 约束 Verify
pytest.ini                        # 注册 integration marker
```

**Harness 与 TDD**：`test_harness_verify_rag.py` 校验 §14 约束机械规则（`python harness/run.py --verify`）；`test_rag_qa_integration.py` 校验 24 条切片语义召回（`-m integration`）。建库/导入后建议 `python harness/run.py --all --integration`。

### 16.2 运行方式

```bash
# 安装测试依赖
pip install pytest -i https://pypi.tuna.tsinghua.edu.cn/simple

# 运行单元测试（不加载 bge 模型，默认）
python -m pytest tests/ -v -m "not integration"

# 运行切片准确性集成测试（需先 build 索引，建议 6 阶段全量）
python data/rag/rag_qa.py build --stages

# 单阶段重建示例
python data/rag/rag_qa.py delete-stage --stage "美团/商品数据/商品销售"
python data/rag/rag_qa.py build --stage "美团/商品数据/商品销售" --force-stage

python -m pytest tests/test_rag_qa_integration.py -v -m integration

# 检索 Hit Rate / MRR 报告（§16.7，需已 build）
python data/rag/rag_qa.py eval --verbose

# 6 月数据导入回归（MySQL + RAG 索引 + 4–5 月历史）
python -m pytest tests/test_june_data_integration.py -v

# Harness 门禁（改 rag_qa 代码/建库后建议）
python harness/run.py --all
python harness/run.py --all --integration

# 运行全部测试
python -m pytest tests/ -v
```

**说明**：

- **单元测试**（默认）：**不加载** bge-m3 / bge-reranker；`search()` / `ask()` 通过 `unittest.mock.patch` 与 `conftest.mini_persistence` 完成。
- **集成测试**（`@pytest.mark.integration`）：调用真实 `search()` 全链路（Embedding → Faiss → BM25 → Rerank → 父块召回）；索引不存在时自动 `pytest.skip`。运行前须完成 `build --stages` 全量建库。
- **6 月导入回归**（`test_june_data_integration.py`）：15 条用例覆盖 Faiss/LanceDB 一致性、6 月七类报表索引、MySQL 6 月订单与 import_log、4–5 月历史未破坏；其中 6 条快速测试不加载 bge 模型。

### 16.3 用例矩阵（与 spec 章节对照）


| 测试类                                            | spec 章节     | 红阶段验证点            | 绿阶段通过条件                             |
| ---------------------------------------------- | ----------- | ----------------- | ----------------------------------- |
| `TestParseDateRange`                           | §2.6        | 文件名日期模式           | `-` / `_` 区间解析正确，无日期返回空串            |
| `TestInferDataCategory`                        | §2.5        | 路径前缀映射            | 商品/流量/服务/交易/未知                      |
| `TestScanFiles`                                | §2.2-2.3    | 排除订单、扩展名过滤        | 含 csv/md，不含订单目录与 txt                |
| `TestStoreConfig`                              | §2.7        | config.yaml store | store_id=29800447                   |
| `TestChunkCsv`                                 | §3.2        | 行切片格式、全行去重       | 行号、门店前缀、drop_duplicates、chunk_id 稳定 |
| `TestChunkMd`                                  | §3.4-3.5    | 标题层级与 parent      | 一级块不含子块指标表；heading_path、parent_chunk_id |
| `TestChunkXlsx`                                | §3.3        | 跳过说明行             | data_start_row=3 起切片                |
| `TestResolveParentChunks`                      | §3.5        | 父块链               | 子块召回父块，已命中不重复                       |
| `TestHybridMerge`                              | §5.5 / §7.1 | alpha 融合          | 并集去重、降序                             |
| `TestFilterByStoreId`                          | §7.1        | store_id 过滤       | 仅保留指定门店                             |
| `TestFaissBm25Search`                          | §5.4-5.5    | 双路检索              | 返回 chunk_id 列表                      |
| `TestPersistenceRoundtrip`                     | §5.2        | 持久化               | save/load metadata 一致               |
| `TestBuildContext`                             | §7.2        | 上下文顺序             | 父块在前、含参考片段标记                        |
| `TestFormatCitations`                          | §7.3        | 引用格式              | 父块带 `[父块]` 标签                       |
| `TestSearchPipelineMocked`                     | §7.1        | 完整检索链             | RetrievalTrace 各阶段、门店过滤             |
| `TestBuildRagSystemPrompt`                     | §9.2        | prompt 组装         | 反幻觉、日期注入、无占位符残留                     |
| `TestPrintRetrievalOutput`                     | §7.1.2      | 控制台输出             | 【检索过程】【检索切片】                        |
| `TestAskMocked`                                | §7.3        | ask 分支            | 无结果不调 LLM；有结果组装 context             |
| `TestRunCliStats`                              | §8.4        | stats             | 无索引时提示 build                        |
| `TestSearchSliceAccuracy`                      | §16.4       | 全链路 search        | 24 条用例 source/heading/text 命中       |
| `test_search_seed_tape_glue_may_recall_parent` | §16.4       | MD 父块             | 胶带胶水 + 可选文具办公父块                     |
| `test_index_product_sales_no_duplicate_chunk_text` | §3.2    | CSV 去重索引完整性      | 同文件无重复 text chunk                    |
| `test_index_md_level1_block_excludes_child_metrics` | §3.4 | MD 一级块截断         | 一级 heading_path 块不含「原价销售额（元）」     |
| `test_search_level1_category_no_child_metrics_table` | §3.4 | 检索 + MD 截断     | 文具办公一级命中块不含子块指标表                   |


### 16.4 切片准确性验证（24 条 search + 3 条索引完整性）

以 4 条**种子问题**为起点，扩展 20 条覆盖商品 MD 类目、商品 CSV、流量、交易、财务、评价等数据源。用例定义于 `tests/rag_qa_integration_cases.py`，由 `@pytest.mark.integration` 自动化执行；另 3 条索引/检索完整性断言见 `test_rag_qa_integration.py`（CSV 去重、MD 一级块截断）。

**运行前须先建库**：`python data/rag/rag_qa.py build --stages`（六阶段全量，当前约 25,143 chunks）

#### 16.4.1 种子问题（4 条）


| ID      | 验证问题                   | 期望召回切片特征                                                           |
| ------- | ---------------------- | ------------------------------------------------------------------ |
| seed_01 | 4月胶带胶水类目的销售额是多少？       | `source_file` 含「商品分类销售」；`heading_path`/text 含「胶带胶水」；text 含「459.46」 |
| seed_02 | 门店曝光人数趋势               | `source_file` 含「门店流量明细」或「流量渠道明细」；text 含「曝光人数」                               |
| seed_03 | SKU TJ13204 的销量        | `source_file` 含「商品销售」；text 含「TJ13204」（BM25 精确匹配）                   |
| seed_04 | 4月评价分析明细中商品质量评分1.0的用户评价 | `source_file` 含「评价数据」；`date_range` 含 `202604`；text 含「商品质量评分: 1.0」 |


> 种子 03 使用索引内真实 SKU `TJ13204`（诺贝奇收边胶）；BM25 路验证精确字符匹配能力。

#### 16.4.2 扩展问题（20 条）


| ID     | 验证问题                  | 期望召回切片特征                             |
| ------ | --------------------- | ------------------------------------ |
| ext_01 | 4月文具办公一级类目的销售汇总情况     | 商品分类销售 MD；heading/text 含「文具办公」       |
| ext_02 | 花生二级类目4月销量和实际销售额      | 商品分类销售；heading 含「花生」；text 含「总销量」     |
| ext_03 | 4月乐事二级类目实际销售额是多少        | 商品分类销售 MD 且 `202604`；heading 含「乐事」                 |
| ext_04 | 袋装泡面类目总销量占比           | 商品分类销售；heading 含「袋装泡面」；text 含「总销量占比」 |
| ext_05 | 6月1日门店曝光人数是多少         | 流量明细 CSV 且 `202606`；text 含「曝光人数」  |
| ext_06 | 4月搜索渠道下单人数            | 流量渠道明细且 `202604`；text 同时含「搜索」「下单人数」              |
| ext_07 | 6月曝光入店转化率           | 流量/门店流量明细且 `202606`；text 含「曝光-入店率」                    |
| ext_08 | 4月1日推单数和有效订单数         | 门店成交明细且 `202604`；text 含「推单数」                       |
| ext_09 | 4月2日推单数和原价交易额         | 门店成交明细且 `202604`；text 含「推单数」                       |
| ext_10 | 4月商家补贴金额情况            | 门店成交明细或门店财务明细；text 含「商家补贴」           |
| ext_11 | 4月差评订单数统计             | 门店成交明细；text 含「差评订单数」                 |
| ext_12 | 4月平均配送评分              | 门店成交明细；text 含「平均配送评分」                |
| ext_13 | 4月评价分析明细中商品质量评分1.0的差评记录 | 评价数据；`date_range` 含 `202604`；text 含「商品质量评分: 1.0」             |
| ext_14 | 用户评价提到收纳盒与图片不符        | 评价数据；text 含「收纳盒」「图片不符」               |
| ext_15 | FaSoLa玻璃胶4月实际销售额      | 商品销售 CSV；text 含「FaSoLa」「玻璃胶」         |
| ext_16 | 商品条码6931481223296的销售额 | 商品销售 CSV；text 含「6931481223296」       |
| ext_17 | 4月1日门店财务佣金是多少         | 门店财务明细且 `202604`；text 含「佣金」                        |
| ext_18 | 4月推荐活动渠道曝光人数          | 流量渠道明细；text 含「推荐」「曝光人数」              |
| ext_19 | 自热火锅类目原价销售额           | 商品分类销售；heading 含「自热火锅」；text 含「原价销售额」 |
| ext_20 | 家居收纳二级类目4月销售指标        | 商品分类销售；heading 含「家居收纳」               |


#### 16.4.3 集成测试断言规则

`test_rag_qa_integration.py` 对每条用例执行 `search(question, return_trace=True)`，并校验：

1. 至少 1 条**直接命中**切片（非父块）
2. `source_file_contains`：任一命中切片路径须**同时**包含列表中全部子串（AND）
3. `source_file_contains_any`（可选）：路径须匹配列表中**任一**关键词（OR，如成交明细/财务明细）
4. `date_range_contains`（可选）：`date_range` 字段须同时包含全部子串（AND，如 `202604` 锁定 4 月）
5. `heading_contains`（可选）：`heading_path` 或 text 匹配任一关键词（OR）
6. `text_contains`（可选）：至少一条切片 text **同时**包含全部关键词（AND）
7. `top_k` / `retrieve_k`（可选）：细粒度 CSV 行、评价 1 分记录等场景可设为 `20` / `50`，减轻 Rerank 截断导致的误报
8. 附加用例：胶带胶水父块、商品销售 text 去重、MD 一级块不含子块指标表

**说明**：按「具体日期 + 指标」双关键词断言 CSV 行切片时，Rerank 后 top 5 可能只命中同文件其他日期行；现改为 `source_file` 锁定月份文件 + 断言指标字段，必要时加大 `top_k`。

自动化层已覆盖切片**结构**（§16.3 单元测试）；本节集成测试验证**语义 + 关键词**召回是否对齐真实报表数据。

### 16.5 后续扩展


| 类型                  | 说明                                                               |
| ------------------- | ---------------------------------------------------------------- |
| `@pytest.mark.slow` | 加载真实 bge-m3 的 embed 冒烟测试                                         |
| CI                  | 单元测试：`pytest tests/ -m "not integration"`；集成测试在 build 后单独 job 执行 |

### 16.6 6 月数据导入回归（MySQL + RAG）

验证新增月份（`202606`）报表与订单是否正确进入向量库与 MySQL，且 4–5 月数据未被覆盖或重复索引。

| 文件 | 说明 |
| --- | --- |
| `tests/june_data_cases.py` | `JUNE_RAG_SOURCE_PATTERNS`、`JUNE_SEARCH_CASES`、历史月份 token |
| `tests/test_june_data_integration.py` | 15 条：索引完整性 6 + MySQL 5 + search 4 |
| `tests/rag_integration_helpers.py` | `assert_search_case`、`filter_metadata_by_token` 等 |

**运行**：

```bash
python -m pytest tests/test_june_data_integration.py -v
python -m pytest tests/test_june_data_integration.py -v -m "not integration"  # 仅索引完整性
```

**断言要点**：Faiss/LanceDB/metadata/BM25 计数一致；七类 6 月源路径均有 chunk；`order_product_item` 含 2026-06 行；`data_import_log` 含 success；202604/202605 的 MySQL 行与 RAG 源文件仍存在；4 月种子 search 仍通过。

### 16.7 检索评测（Hit Rate / MRR）

在 §16.4 的 24 条用例上量化检索质量，判定规则与 `assert_search_case` **完全一致**（见 §16.4.3）。实现位于：

| 组件 | 路径 | 说明 |
| --- | --- | --- |
| 评测逻辑 | `tests/rag_integration_helpers.py` | `check_search_case`、`reciprocal_rank_for_case`、`run_retrieval_eval` |
| CLI | `data/rag/rag_eval.py` | 独立入口；亦可通过 `rag_qa.py eval` 调用 |
| 用例集 | `tests/rag_qa_integration_cases.py` | 与集成测试共用 24 条 |
| 单元测试 | `tests/test_rag_qa_eval.py` | mock 检索，不加载 bge |

#### 16.7.1 指标定义

| 指标 | 符号 | 定义 |
| --- | --- | --- |
| **Hit Rate @K** | — | 在 top-K 结果中，满足 §16.4.3 全部断言的 query 占比 |
| **MRR** | Mean Reciprocal Rank | 对每个 query，取**最早**使全部断言满足的累积前缀排名 `r`，贡献 `1/r`；未命中记 0；对所有 query 取算术平均 |

> **累积前缀 MRR**：composite 断言（如 `source_file` + `heading` + `text` 分散在不同 chunk）时，以「扩展到 rank `r` 的结果列表首次满足全部断言」作为相关文档出现位置。这与集成测试「top-K 内是否存在满足条件的命中组合」口径一致。

#### 16.7.2 两种评测模式

| 模式 | 触发方式 | 说明 |
| --- | --- | --- |
| **per_case_top_k**（默认） | `python data/rag/rag_qa.py eval` | 每条用例使用 §16.4 定义的 `top_k`（5 / 10 / 20）；与 `@pytest.mark.integration` 门禁一致 |
| **uniform_top_k** | `python data/rag/rag_qa.py eval --top-k 5` | 全部用例统一 K，便于横向对比与论文式报告 |

#### 16.7.3 运行方式

```bash
# 前置：六阶段全量建库
python data/rag/rag_qa.py build --stages

# 集成测试口径（per_case top_k）
python data/rag/rag_qa.py eval --verbose

# 统一 top_k=5 对比
python data/rag/rag_qa.py eval --top-k 5 --verbose

# JSON 输出（CI / 看板）
python data/rag/rag_qa.py eval --json

# 独立脚本（等价）
python data/rag/rag_eval.py --verbose
```

**退出码**：全部命中 → `0`；存在未命中 → `1`；索引未 build → `2`。

#### 16.7.4 输出示例

```
=== RAG 检索评测 ===
模式:         per_case_top_k
用例数:       24
Hit Rate:     24/24 = 1.0000 (100.0%)
MRR:          0.5933

逐条明细:
  seed_01  [seed]  top_k= 5  HIT   RR=0.1000  4月胶带胶水类目的销售额是多少？
  ...
```

#### 16.7.5 基准参考（2026-07-09，全量 25,143 chunks）

| 模式 | Hit Rate | MRR | 备注 |
| --- | --- | --- | --- |
| per_case_top_k | **100%** (24/24) | **0.5933** | 集成测试全绿口径 |
| uniform_top_k=5 | **95.8%** (23/24) | **0.5910** | 未命中：`ext_06`（该用例集成配置 `top_k=20`） |

MD 类目汇总类 query MRR 偏低（相关证据常在 rank 6～10 才凑齐 composite 断言）；CSV 精确行检索 MRR 接近 1.0。

#### 16.7.6 与集成测试的关系

- `pytest tests/test_rag_qa_integration.py -m integration`：逐条 **assert** 门禁（CI 红绿）
- `rag_qa.py eval`：同一用例集输出 **量化指标**（回归对比、调参报告）
- 指标逻辑变更须同步修改 `check_search_case` 与 §16.4.3 文档

