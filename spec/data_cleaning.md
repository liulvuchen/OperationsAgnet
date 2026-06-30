# data_cleaning 模块行为规格说明

> 美团运营报表数据清洗方案设计文档，用于后续 `data/read_*.py` 实现与变更对照。  
> 涉及技术栈：pandas、openpyxl（商品列表 XLSX）、UTF-8/GBK 编码兼容、原子写盘。  
> **本文档仅描述方案，不包含代码实现。**

---

## 1. 模块定位

| 项目 | 说明 |
| --- | --- |
| 公共源文件 | `data/read_common.py` |
| 业务脚本 | `data/read_product_list.py`、`data/read_category_sales.py`、`data/read_review_data.py`、`data/read_store_finance_detail.py`、`data/read_store_transaction_detail.py`、`data/read_traffic_channel_detail.py`、`data/read_store_traffic_detail.py`、`data/read_order_product_data.py`、`data/read_after_sales_order_data.py` |
| 业务目标 | 对 `美团/` 文件夹内导出的 CSV / XLSX 原始报表进行**标准化清洗**，为 RAG 建库（`data/rag/rag_qa.py`）与 MySQL 导入（`data/import_order_data_to_mysql.py`）提供干净数据源 |
| 核心模式 | **公共工具复用 + 按目录批量扫描 + 幂等清洗 + 原地覆盖写回** |
| 数据来源 | 本地 `美团/` 目录下的原始导出文件 |
| 交互形式 | **命令行 CLI**（各脚本独立 `python data/read_xxx.py` 入口） |
| 配置外置 | 无独立 config；各脚本内常量定义扫描目录与日期列 |

### 1.1 核心数据流

```mermaid
flowchart LR
    Raw[美团原始 CSV/XLSX] --> Detect[编码检测]
    Detect --> Clean[清洗逻辑]
    Clean --> DropCol[删全空/全相同列]
    Clean --> DateFmt[日期格式化]
    Clean --> StrClean[字符串去空白/制表符]
    DropCol --> Save[原子写回 UTF-8]
    DateFmt --> Save
    StrClean --> Save
    Save --> Downstream[RAG 建库 / MySQL 导入]
```

**模块边界**：本模块**仅**清洗本地文件并原地覆盖，不连接数据库、不生成向量、不调用 LLM。订单 MySQL 导入由 `data/import_order_data_to_mysql.py` 单独负责，复用订单类清洗函数。

**下游消费者**：

| 下游模块 | 使用的清洗函数 / 工具 |
| --- | --- |
| `import_order_data_to_mysql.py` | `read_csv_file`、`detect_source_encoding`、`clean_order_product_data`、`clean_after_sales_order_data` |
| `rag_qa.py` | 消费清洗后的 CSV / MD / XLSX（`美团/订单数据/**` excluded） |

### 1.2 脚本类型划分

```mermaid
flowchart TB
    subgraph CSV清洗["CSV 就地清洗（7 个脚本）"]
        A1[扫描目录 *.csv] --> A2[detect_source_encoding]
        A2 --> A3[read_csv_file]
        A3 --> A4[clean_fn 业务清洗]
        A4 --> A5{needs_save?}
        A5 -->|是| A6[save_csv_file UTF-8]
        A5 -->|否| A7[跳过保存]
    end

    subgraph MD导出["CSV → MD（1 个脚本）"]
        B1[read_category_sales] --> B2[build_category_tree]
        B2 --> B3[export_category_sales_md]
    end

    subgraph Excel清洗["Excel 清洗（1 个脚本）"]
        C1[read_product_list] --> C2[detect_data_start_index]
        C2 --> C3[get_columns_to_drop]
        C3 --> C4[to_excel 覆盖]
    end
```

---

## 2. 数据源与扫描规则

### 2.1 脚本与目录映射

| 脚本 | 扫描目录 | 文件类型 | 输出 |
| --- | --- | --- | --- |
| `read_product_list.py` | `美团/商品列表.xlsx` | XLSX | 原地覆盖 XLSX |
| `read_category_sales.py` | `美团/商品数据/商品分类销售/` | CSV | 同目录 `.md` |
| `read_review_data.py` | `美团/服务数据/评价数据/` | CSV | 原地覆盖 CSV |
| `read_store_finance_detail.py` | `美团/交易数据/门店财务明细/` | CSV | 原地覆盖 CSV |
| `read_store_transaction_detail.py` | `美团/交易数据/门店成交明细/` | CSV | 原地覆盖 CSV |
| `read_traffic_channel_detail.py` | `美团/流量数据/流量渠道明细/` | CSV | 原地覆盖 CSV |
| `read_store_traffic_detail.py` | `美团/流量数据/门店流量明细/` | CSV | 原地覆盖 CSV |
| `read_order_product_data.py` | `美团/订单数据/商品数据/` | CSV | 原地覆盖 CSV |
| `read_after_sales_order_data.py` | `美团/订单数据/售后订单数据/` | CSV | 原地覆盖 CSV |

### 2.2 批量扫描规则

| 规则 | 说明 |
| --- | --- |
| 匹配方式 | `Path.glob("*.csv")`，仅当前目录，不递归子目录 |
| 排序 | 按文件名升序 |
| 空目录 | 打印「未找到 CSV 文件」并退出 |
| XLSX | 仅 `read_product_list.py` 处理单文件 |
| 项目根 | `PROJECT_ROOT = Path(__file__).parent.parent`（即 `OperationsAgnet/`） |

### 2.3 门店元数据

当前数据均来自**单门店**：

| 字段 | 值 |
| --- | --- |
| 店铺名称 | 鲸条甄选超市（大居店） |
| 店铺ID | 29800447 |
| 店铺所在城市 | 上海 |

订单类 CSV 中上述三列即使全行相同也**保留**（见 §3.4）。

### 2.4 与 rag_qa 扫描范围的关系

| 路径 | data_cleaning | rag_qa |
| --- | --- | --- |
| `美团/订单数据/**` | **纳入**（订单类清洗 + MySQL 导入） | **排除**（不建向量库） |
| `美团/商品数据/商品分类销售/` | 读 CSV → 写 MD | 读 MD 切片 |
| 其余 `美团/商品数据/`、`流量/`、`交易/`、`服务/` | 就地清洗 CSV | 建库切片 |

---

## 3. 清洗策略

### 3.1 通用列删除规则（`get_columns_to_drop`）

对 DataFrame 逐列扫描，判定是否删除：

| 条件 | 判定逻辑 | 默认行为 |
| --- | --- | --- |
| 全空列 | 列内所有单元格经 `normalize_cell` 后为 `None` | 删除 |
| 全相同列 | 列内标准化后仅 1 个唯一值 | 删除 |
| 保留列 | 列名在 `keep_same_columns` 中 | 跳过全相同判定 |

**`normalize_cell` 规则**：

- `NaN`、空字符串、`--`、仅空白 → `None`
- 可选 `strip=True` 时去除首尾空白
- 去除制表符 `\t`

**扫描范围**：

- 默认扫描全表 `df`
- XLSX 商品列表使用 `scan_df=df.iloc[data_start_index:]`，跳过说明行后再判列

### 3.2 日期格式化

| 函数 | 适用场景 | 规则 |
| --- | --- | --- |
| `format_date_yyyymmdd` | 报表日期列（YYYYMMDD 或通用 datetime） | 优先 `%Y%m%d` 解析，失败则 `pd.to_datetime` 兜底，输出 `yyyy-mm-dd` |
| `format_date_from_datetime` | 订单「日期」列 | 从「下单时间」提取日期部分，输出 `yyyy-mm-dd` |

解析失败时**保留原字符串**，不抛异常。

### 3.3 字符串清洗

| 场景 | 函数 | 行为 |
| --- | --- | --- |
| 通用报表 CSV | `clean_string_columns(strip=True)` | object 列去 `\t` 与首尾空白 |
| 售后订单 | `clean_string_columns(strip=False)` | 仅去 `\t`，保留 intentional 首尾空白 |
| 订单商品 | `clean_string_columns(strip=True)` | 去 `\t` 与首尾空白 |

### 3.4 订单类特殊规则

| 项目 | 说明 |
| --- | --- |
| `KEEP_SAME_COLUMNS` | `{"店铺名称", "店铺ID", "店铺所在城市"}` |
| 全相同列删除 | `check_empty=False`，不删全空列，仅删全相同列（保留列除外） |
| 日期来源 | 商品数据：`日期` ← `下单时间` |
| 编码 | 输出统一 UTF-8 |

### 3.5 商品列表 XLSX 特殊规则

| 步骤 | 说明 |
| --- | --- |
| 数据起始行检测 | `detect_data_start_index`（见下表） |
| 列删除 | 基于 `scan_df`（跳过说明行）执行全空/全相同列删除 |
| 删说明行 | `data_start_index > 0` 时丢弃第 1 行说明 |
| 写回 | `df.to_excel` 原地覆盖（无临时文件原子保护） |

**`detect_data_start_index` 判定**：

| 条件 | 返回 index |
| --- | --- |
| 第 1 行 `sku_id` 为 NaN | `0` |
| 第 1 行 `sku_id` 为纯数字 | `0`（第 1 行即数据） |
| 否则 | `1`（第 1 行表头，第 2 行字段说明，第 3 行起数据） |

参考字段说明见 `spec/数据.md` §商品列表。

### 3.6 商品分类销售 CSV → MD 转换

**目的**：生成层次化 Markdown，供 `rag_qa` MD 切片（§3.4 rag_qa spec）使用。

**输入列**（必需）：

- `类目名称`：格式 `{一级类目}>{二级类目}`
- 指标列（9 列）：`原价销售额（元）`、`原价销售额占比(%)`、`实际销售额（元）`、`实际销售额占比(%)`、`总销量`、`总销量占比`、`商品曝光率(%)`、`商品动销率(%)`、`商品售罄率(%)`

**MD 结构**：

```markdown
# 商品分类热销榜（{date_range}）

> 门店：鲸条甄选超市（大居店） | 数据来源：二级类目-商品分类热销榜 | 共 N 条
> 层次切片说明：按 `# 一级类目` 切一级块，按 `## 二级类目` 切二级块。

# 一级类目：{level1}

## 二级类目：{level2}

| 指标 | 值 |
|------|-----|
| ... | ... |
```

**文件名映射**：

- 日期：文件名前缀 `YYYYMMDD-YYYYMMDD`
- MD 名：去除 `-二级类目-商品分类热销榜{数字后缀}`，改为 `-商品分类热销榜.md`
- 去除 Windows 重名后缀 `(1)` 等

**异常行**：`类目名称` 不含 `>` 时打印警告并跳过，不中断批处理。

**数值格式**：float 去科学计数法；整数 float 输出整数字符串。

**写文件**：`write_text(..., encoding="utf-8")` 直接覆盖（无 tmp 原子写）。

**说明**：商品分类**写 MD 不洗 CSV**；rag_qa 切片读 MD，保留 CSV 原始导出备查。

### 3.7 脏数据检测（needs_save 辅助）

| 函数 | 检测内容 |
| --- | --- |
| `has_tab_characters` | 字符串列是否仍含 `\t` |
| `has_whitespace_issues` | 字符串列是否仍有首尾空白 |
| `has_unformatted_date_columns` | 日期列是否尚未按 formatter 格式化 |

---

## 4. 编码与持久化规范

### 4.1 编码检测（`detect_source_encoding`）

| 步骤 | 行为 |
| --- | --- |
| 1 | 尝试 UTF-8 读取前 4096 字节 |
| 2 | `UnicodeDecodeError` → 判定为 GBK |
| 3 | 读取时使用检测到的编码 |

### 4.2 原子写盘（`save_csv_file`）

```
1. 写入 {原文件名}.csv.tmp
2. tmp.replace(原文件)  # 原子替换
3. 异常时删除 .tmp
```

| 项目 | 值 |
| --- | --- |
| 输出编码 | UTF-8（无 BOM） |
| index | 不写入 |

**权限冲突**：捕获 `PermissionError`，提示关闭 Excel 后重试，该文件计为失败。

### 4.3 幂等保存判定

各脚本通过 `needs_save_fn` 判断是否需要写盘；已清洗文件再次运行应**跳过保存**。

**通用报表类**（`make_date_clean_needs_save`）需保存条件（任一满足）：

1. 源编码非 UTF-8
2. 存在待删全空列或全相同列
3. 含制表符 `\t`
4. 字符串列含首尾空白
5. 日期列尚未按 formatter 格式化

**订单商品类**额外逻辑：不删全空列；日期列用 `format_date_from_datetime` 判定。

**售后订单类**：不格式化日期；`strip=False` 扫描全相同列。

### 4.4 批量处理时序（run_csv_batch / process_csv_file）

```mermaid
sequenceDiagram
    participant Main as main()
    participant Batch as run_csv_batch
    participant Proc as process_csv_file
    participant FS as 文件系统

    Main->>Batch: csv_dir, clean_fn, needs_save_fn
    Batch->>Proc: 逐个 csv_path
    Proc->>FS: detect_source_encoding + read
    Proc->>Proc: clean_fn(df_before)
    Proc->>Proc: needs_save_fn(...)
    alt needs_save
        Proc->>FS: save_csv_file (tmp → replace)
    else 已干净
        Proc->>Proc: 跳过保存
    end
    Batch->>Main: 统计成功/失败文件
```

---

## 5. 各脚本清洗流水线

### 5.1 报表 CSV 通用流水线

适用：`read_review_data.py`、`read_store_finance_detail.py`、`read_store_transaction_detail.py`、`read_traffic_channel_detail.py`、`read_store_traffic_detail.py`

```mermaid
flowchart TB
    A[run_csv_batch] --> B[detect_source_encoding]
    B --> C[read_csv_file]
    C --> D[clean_date_column_report]
    D --> E[格式化日期列]
    E --> F[get_columns_to_drop]
    F --> G[删除全空/全相同列]
    G --> H[clean_string_columns]
    H --> I{needs_save?}
    I -->|是| J[save_csv_file UTF-8]
    I -->|否| K[跳过保存]
```

| 脚本 | 日期列 |
| --- | --- |
| `read_review_data.py` | `评价提交日期` |
| `read_store_finance_detail.py` | `开始时间`, `结束时间` |
| `read_store_transaction_detail.py` | `开始日期`, `结束日期` |
| `read_traffic_channel_detail.py` | `日期` |
| `read_store_traffic_detail.py` | `日期` |

### 5.2 订单商品数据流水线

```mermaid
flowchart TB
    A[run_csv_batch] --> B[read_csv_file]
    B --> C[clean_string_columns strip=True]
    C --> D[日期列 ← 下单时间]
    D --> E[get_columns_to_drop keep店铺列]
    E --> F[删除全相同列]
    F --> G{needs_save?}
    G -->|是| H[save_csv_file UTF-8]
```

### 5.3 售后订单数据流水线

```mermaid
flowchart TB
    A[run_csv_batch] --> B[read_csv_file]
    B --> C[clean_string_columns strip=False]
    C --> D[get_columns_to_drop keep店铺列 strip=False]
    D --> E[删除全相同列]
    E --> F{needs_save?}
    F -->|是| G[save_csv_file UTF-8]
```

### 5.4 商品分类销售 MD 导出流水线

```mermaid
flowchart TB
    A[扫描 CSV_DIR] --> B[read_csv_file]
    B --> C[build_category_tree]
    C --> D[parse_category_name]
    D --> E[export_category_sales_md]
    E --> F[write_text UTF-8]
```

### 5.5 商品列表 XLSX 流水线

```mermaid
flowchart TB
    A[read_excel] --> B[detect_data_start_index]
    B --> C[get_columns_to_drop scan_df]
    C --> D[drop 列 + 删说明行]
    D --> E[to_excel 原地覆盖]
    E --> F[head 20 打印预览]
```

### 5.6 各脚本算法明细

#### 5.6.1 售后订单 — `read_after_sales_order_data.py`

| 项目 | 值 |
| --- | --- |
| 目录 | `美团/订单数据/售后订单数据/` |
| 清洗函数 | `clean_after_sales_order_data` |

**算法**：

1. `clean_string_columns(strip=False)` — 仅去 `\t`
2. `get_columns_to_drop(keep_same_columns=KEEP_SAME_COLUMNS, check_empty=False, strip=False)`
3. 删除全相同列（店铺三列保留）

**needs_save**：源编码非 UTF-8 / 存在待删相同列 / 仍含 `\t`

#### 5.6.2 订单商品 — `read_order_product_data.py`

| 项目 | 值 |
| --- | --- |
| 目录 | `美团/订单数据/商品数据/` |
| 清洗函数 | `clean_order_product_data` |

**算法**：

1. `clean_string_columns(strip=True)`
2. 若存在「下单时间」「日期」列：`日期 = format_date_from_datetime(下单时间)`
3. `get_columns_to_drop(keep_same_columns=KEEP_SAME_COLUMNS, check_empty=False)`
4. 删除全相同列

**needs_save**：编码 / 相同列 / `\t` / 首尾空白 / 日期列未格式化

**返回值约定**：`(df, [], same_columns)` 三元组，供 `import_order_data_to_mysql.apply_clean` 取 `result[0]`。

#### 5.6.3 报表类（5 脚本）

结构相同，仅 `CSV_DIR` 与 `DATE_COLUMNS` 不同；`main()` 等价于：

```python
run_csv_batch(
    CSV_DIR,
    lambda df: clean_date_column_report(df, DATE_COLUMNS),
    make_date_clean_needs_save(DATE_COLUMNS),
)
```

---

## 6. CLI 接口设计

各脚本入口：`python data/<script>.py`

### 6.1 命令一览

| 命令 | 功能 |
| --- | --- |
| `python data/read_product_list.py` | 清洗商品列表 XLSX 并打印前 20 行 |
| `python data/read_category_sales.py` | 批量 CSV → MD 导出 |
| `python data/read_review_data.py` | 批量清洗评价数据 CSV |
| `python data/read_store_finance_detail.py` | 批量清洗门店财务明细 CSV |
| `python data/read_store_transaction_detail.py` | 批量清洗门店成交明细 CSV |
| `python data/read_traffic_channel_detail.py` | 批量清洗流量渠道明细 CSV |
| `python data/read_store_traffic_detail.py` | 批量清洗门店流量明细 CSV |
| `python data/read_order_product_data.py` | 批量清洗订单商品数据 CSV |
| `python data/read_after_sales_order_data.py` | 批量清洗售后订单数据 CSV |

### 6.2 控制台输出约定

**单文件处理**（`process_csv_file`）：

```
CSV: {文件名}
清洗前: {行数} 行, {列数} 列
删除列数: {N}
  全空列 ({n}): [...]
  全相同列 ({n}): [...]
清洗后: {行数} 行, {列数} 列
  已是清洗后数据，跳过保存   # 或「保存成功」/「保存失败: 文件被占用...」
```

**批量汇总**：

```
扫描目录: {路径}
共 {N} 个 CSV 文件
...
全部处理完成: 成功 {success}/{total} 个文件
保存失败 ({n}): [失败文件名列表]
```

**商品分类销售**：

```
CSV: {csv名}
MD:  {md名}
数据行: {n} | 一级类目: {n1} | 二级类目: {n2}
...
全部导出完成，共生成 {N} 个 MD 文件
```

### 6.3 输出示例

**CSV 批量**：

```
扫描目录: D:\...\美团\流量数据\门店流量明细
共 5 个 CSV 文件

CSV: 20260401-20260430-....csv
清洗前: 30 行, 18 列
删除列数: 2
  全相同列 (2): ['店铺名称', '店铺ID']
清洗后: 30 行, 16 列
  保存成功

全部处理完成: 成功 5/5 个文件
```

**商品列表**：

```
文件路径: D:\...\美团\商品列表.xlsx
数据扫描起始行: Excel 第 3 行
清洗前: 8531 行, 34 列
...
清洗后前 20 行数据:
...
```

**运行路径**：`from read_common import` 需 `data/` 在 Python 路径中；从项目根执行 `python data/read_xxx.py`。

---

## 7. 业务逻辑域与核心方法清单

模块按职责划分为 4 个业务域。

### 7.1 公共工具域（`read_common.py`）

| 方法 | 职责 |
| --- | --- |
| `configure_pandas_display()` | 设置 pandas 控制台全列展示 |
| `detect_source_encoding(csv_path)` | UTF-8 / GBK 编码检测 |
| `read_csv_file(csv_path, encoding)` | 兼容编码读取 CSV |
| `save_csv_file(df, csv_path, encoding)` | 临时文件原子写回 |
| `normalize_cell(value, strip)` | 单元格标准化为空值判定 |
| `format_date_yyyymmdd(value)` | YYYYMMDD → yyyy-mm-dd |
| `format_date_from_datetime(value)` | datetime 字符串 → yyyy-mm-dd |
| `clean_string_columns(df, strip)` | object 列去 `\t` 与空白 |
| `get_columns_to_drop(df, ...)` | 返回全空列名、全相同列名 |
| `has_tab_characters(df)` | 检测是否仍含 `\t` |
| `has_whitespace_issues(df)` | 检测首尾空白 |
| `has_unformatted_date_columns(df, cols, formatter)` | 日期列是否未格式化 |
| `process_csv_file(path, clean_fn, needs_save_fn)` | 单文件读-洗-存 |
| `clean_date_column_report(df, date_columns, formatter)` | 通用报表清洗 |
| `make_date_clean_needs_save(date_columns, formatter)` | 生成 needs_save 闭包 |
| `run_csv_batch(csv_dir, clean_fn, needs_save_fn)` | 目录批量清洗 |

**常量**：`PROJECT_ROOT`、`KEEP_SAME_COLUMNS`

### 7.2 商品列表域（`read_product_list.py`）

| 方法 | 职责 |
| --- | --- |
| `detect_data_start_index(df)` | 识别 XLSX 数据起始行 |
| `clean_product_list()` | 完整清洗并写回 |
| `main()` | CLI 入口 + 前 20 行预览 |

### 7.3 商品分类销售域（`read_category_sales.py`）

| 方法 | 职责 |
| --- | --- |
| `csv_to_md_path(csv_path)` | CSV → MD 路径映射 |
| `extract_date_range(csv_path)` | 文件名日期区间 |
| `parse_category_name(name)` | 拆分一级/二级类目 |
| `format_metric_value(value)` | 指标值格式化（避免科学计数法） |
| `build_category_tree(df)` | 按一级类目分组 |
| `export_category_sales_md(df, output_path, date_range)` | 生成 MD 文件 |
| `process_csv_file(csv_path)` | 单 CSV 导出 |
| `main()` | 批量扫描入口 |

### 7.4 薄封装脚本域

以下脚本仅定义 `CSV_DIR`、`DATE_COLUMNS`（或自定义 `clean_fn` / `needs_save_fn`），调用 `run_csv_batch`：

| 脚本 | clean_fn | needs_save_fn |
| --- | --- | --- |
| `read_review_data.py` | `clean_date_column_report(DATE_COLUMNS)` | `make_date_clean_needs_save(DATE_COLUMNS)` |
| `read_store_finance_detail.py` | 同上 | 同上 |
| `read_store_transaction_detail.py` | 同上 | 同上 |
| `read_traffic_channel_detail.py` | 同上 | 同上 |
| `read_store_traffic_detail.py` | 同上 | 同上 |
| `read_order_product_data.py` | `clean_order_product_data` | 自定义 `needs_save` |
| `read_after_sales_order_data.py` | `clean_after_sales_order_data` | 自定义 `needs_save` |

### 7.5 方法调用关系

```mermaid
flowchart TB
    subgraph thin [薄封装脚本]
        R1[read_review_data]
        R2[read_store_finance_detail]
        R3[read_order_product_data]
        R4[read_after_sales_order_data]
    end

    subgraph common [read_common]
        Batch[run_csv_batch]
        Proc[process_csv_file]
        DateReport[clean_date_column_report]
        MakeNeeds[make_date_clean_needs_save]
        Drop[get_columns_to_drop]
        Save[save_csv_file]
    end

    subgraph special [专用脚本]
        PL[read_product_list]
        CS[read_category_sales]
    end

    R1 & R2 --> Batch
    R3 & R4 --> Batch
    Batch --> Proc
    Proc --> DateReport
    DateReport --> Drop
    Proc --> Save

    PL --> Drop
    CS --> read_csv_file

    subgraph Downstream [下游]
        IMP[import_order_data_to_mysql] --> common
        IMP --> R3
        IMP --> R4
        RAG[rag_qa] --> Files[清洗后 美团/ 文件]
    end
```

---

## 8. 下游依赖关系

| 下游模块 | 使用的清洗产出 | 关系 |
| --- | --- | --- |
| `data/rag/rag_qa.py` | 清洗后 CSV/XLSX/MD（排除 `美团/订单数据`） | RAG 建库直接扫描 `美团/` |
| `data/import_order_data_to_mysql.py` | 订单商品/售后 CSV | **导入时调用** `clean_order_product_data`、`clean_after_sales_order_data`，与清洗脚本逻辑一致 |
| `spec/数据.md` | 商品列表字段说明 | 商品列表清洗后的字段文档 |

**推荐执行顺序**（首次或原始文件更新后）：

1. 运行各 `read_*.py` 完成清洗 / MD 导出
2. `python data/rag/rag_qa.py build` 建库
3. `python data/import_order_data_to_mysql.py` 导入订单（若需要 SQL 查询）

---

## 9. 失败与边界处理

| 场景 | 处理 |
| --- | --- |
| 目录无 CSV | 打印提示，正常退出 |
| 文件被 Excel 占用 | `PermissionError`，跳过该文件，继续批处理 |
| 编码非 UTF-8 | 读取后转 UTF-8 写回 |
| 类目名称格式异常 | 打印警告，跳过该行 |
| 日期解析失败 | 保留原字符串 |
| 重复运行已清洗文件 | `needs_save=False`，跳过写盘 |
| 订单店铺列全相同 | 保留不删 |
| tmp 写入失败 | 删除 `.tmp`，抛出原异常 |
| Excel 被占用 | `to_excel` 抛异常，脚本中断（无逐文件容错） |
| 已是 UTF-8 且数据干净 | `needs_save=False`，跳过写盘 |

### 9.2 已知限制与风险

| 风险 | 说明 | 建议 |
| --- | --- | --- |
| 就地覆盖无备份 | 清洗直接写回原文件 | 首次全量跑前备份 `美团/` |
| Excel 无原子写 | `read_product_list` 直接 `to_excel` | 关闭 Excel 后执行 |
| MD 无原子写 | `write_text` 直接覆盖 | 同上 |
| 全相同列误删 | 报表类会删恒定列（如单店店铺名） | 若需保留，扩展 `keep_same_columns` |
| 运行路径依赖 | `from read_common import` 需 `data/` 在 sys.path | 从项目根执行 `python data/read_xxx.py` |
| 问题订单未独立脚本 | `clean_problem_order_data` 仍在 `import_order_data_to_mysql.py` | 后续可迁入 common |

---

## 10. 关键设计决策

| 决策 | 理由 |
| --- | --- |
| 公共逻辑集中到 `read_common.py` | 9 个脚本共享列扫描、编码、写盘逻辑，避免重复 |
| 原子写盘（.tmp → replace） | 防止中途失败导致原文件损坏 |
| 幂等 needs_save 判定 | 重复运行不反复写盘，降低 IO 与文件锁冲突 |
| 订单店铺列强制保留 | 多门店扩展预留；MySQL 导入需要门店维度 |
| 商品分类销售转 MD | 配合 RAG 层次切片与父块召回 |
| XLSX 自动识别说明行 | 兼容「有/无第 2 行字段说明」两种导出格式 |
| 售后订单 strip=False | 部分字段可能含 intentional 空白，仅去 `\t` |
| 薄封装脚本模式 | 报表类仅差日期列名，lambda + 工厂函数即可 |
| 输出统一 UTF-8 | 与 rag_qa 建库、现代工具链一致；GBK 源文件自动转码 |
| 订单类不删全空列 | 与历史清洗行为一致，避免误删稀疏列 |
| 商品分类写 MD 不洗 CSV | rag_qa 切片读 MD；保留 CSV 原始导出备查 |
| clean 函数返回三元组 | 兼容 `import_order_data_to_mysql.apply_clean` 取 `result[0]` |
| 5 个报表脚本极简 main | 差异仅在 `DATE_COLUMNS`，逻辑全委托 common |

---

## 11. 依赖与环境

| 依赖 | 用途 |
| --- | --- |
| `pandas` | CSV/XLSX 读写、日期解析 |
| `openpyxl` | XLSX 读写（商品列表） |

**运行环境**：Windows / Linux，Python 3.10+（使用 `str \| None` 等类型注解）。

**无额外配置文件**；路径均为相对 `PROJECT_ROOT` 的常量。

---

## 12. 相关文件索引

```text
OperationsAgnet/
├── data/
│   ├── read_common.py                 # 公共工具（本规格 §3、§4）
│   ├── read_after_sales_order_data.py # 售后订单
│   ├── read_order_product_data.py     # 订单商品
│   ├── read_store_traffic_detail.py   # 门店流量
│   ├── read_traffic_channel_detail.py # 流量渠道
│   ├── read_store_transaction_detail.py
│   ├── read_store_finance_detail.py
│   ├── read_review_data.py            # 评价数据
│   ├── read_category_sales.py         # CSV → MD
│   ├── read_product_list.py           # 商品列表 Excel
│   └── import_order_data_to_mysql.py  # 下游：MySQL 导入
├── 美团/                              # 原始与清洗后数据
└── spec/
    ├── data_cleaning.md               # 本文件
    ├── 数据.md                        # 商品列表字段说明
    └── rag_qa.md                      # RAG 建库（消费清洗后文件）
```

---

## 13. 变更记录

| 日期 | 说明 |
| --- | --- |
| 2026-06-29 | 初版：抽取 `read_common.py` 公共工具；9 个 `read_*.py` 脚本统一批处理与幂等保存；商品分类销售 CSV→MD 层次导出规格 |
| 2026-06-29 | 报表类 5 脚本统一 `clean_date_column_report` + `make_date_clean_needs_save` |
| 2026-06-29 | CSV 写出统一 UTF-8 + 临时文件原子替换 + needs_save 跳过 |
| 2026-06-29 | `import_order_data_to_mysql` 改为从 `read_common` 导入编码/读取工具 |
| 2026-06-29 | 合并原 `data_clean.md` 独有章节（rag_qa 对照、算法明细、风险、文件索引） |

---

*文档版本：与 `data/read_common.py` 及 9 个 `data/read_*.py` 当前实现同步。*
