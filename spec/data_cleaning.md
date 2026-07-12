# data_cleaning -- 规格文档 (Specification)

> 本文档是项目的「一等公民」。所有实现代码都是本规格的可执行表达。  
> 修改本文档时必须同步更新 [`data/read_*.py`](../data/read_common.py)、[`data/run_data_cleaning.py`](../data/run_data_cleaning.py) 与 TDD 测试。

## 功能目标

对 `美团/` 目录内导出的 CSV / XLSX 原始报表进行**标准化清洗**，为 RAG 建库（[`data/rag/rag_qa.py`](../data/rag/rag_qa.py)）与 MySQL 导入（[`data/import_order_data_to_mysql.py`](../data/import_order_data_to_mysql.py)）提供干净数据源。

| 项目 | 说明 |
| --- | --- |
| 公共模块 | [`data/read_common.py`](../data/read_common.py) |
| 统一入口 | [`data/run_data_cleaning.py`](../data/run_data_cleaning.py) |
| 核心模式 | **公共工具复用 + 批量扫描 + 幂等清洗 + 原子写盘** |
| 交互形式 | 命令行 CLI（各脚本独立或统一入口） |

**模块边界**：本模块仅清洗本地文件并原地覆盖，不连接数据库、不生成向量、不调用 LLM。

## 系统架构

```
美团/ 原始 CSV/XLSX
      |
      v
  编码检测（GBK/UTF-8）
      |
      v
  业务清洗（删列 / 日期 / 字符串）
      |
      v
  原子写回 UTF-8（或 CSV-->MD + 删源 CSV）
      |
      v
  +------------------+------------------+
  |                  |                  |
  v                  v                  v
RAG 建库        MySQL 导入         TDD 回归
(rag_qa)    (import_order_data)
```

---

## 1. 数据源与扫描规则

### 2.1 脚本与目录映射

| 脚本 | 扫描目录 | 文件类型 | 输出 |
| --- | --- | --- | --- |
| [`read_product_list.py`](../data/read_product_list.py) | `美团/商品列表.xlsx` | XLSX | 原地覆盖 XLSX |
| [`read_category_sales.py`](../data/read_category_sales.py) | `美团/商品数据/商品分类销售/` | CSV | 同目录 `.md`，成功后删除源 CSV |
| [`read_review_data.py`](../data/read_review_data.py) | `美团/服务数据/评价数据/` | CSV | 原地覆盖 CSV |
| [`read_store_finance_detail.py`](../data/read_store_finance_detail.py) | `美团/交易数据/门店财务明细/` | CSV | 原地覆盖 CSV |
| [`read_store_transaction_detail.py`](../data/read_store_transaction_detail.py) | `美团/交易数据/门店成交明细/` | CSV | 原地覆盖 CSV |
| [`read_traffic_channel_detail.py`](../data/read_traffic_channel_detail.py) | `美团/流量数据/流量渠道明细/` | CSV | 原地覆盖 CSV |
| [`read_store_traffic_detail.py`](../data/read_store_traffic_detail.py) | `美团/流量数据/门店流量明细/` | CSV | 原地覆盖 CSV |
| [`read_order_product_data.py`](../data/read_order_product_data.py) | `美团/订单数据/商品数据/` | CSV | 原地覆盖 CSV |
| [`read_after_sales_order_data.py`](../data/read_after_sales_order_data.py) | `美团/订单数据/售后订单数据/` | CSV | 原地覆盖 CSV |

### 2.2 批量扫描规则

| 规则 | 说明 |
| --- | --- |
| 匹配方式 | `Path.glob("*.csv")`，仅当前目录，不递归子目录 |
| 排序 | 按文件名升序 |
| 空目录 | 打印「未找到 CSV 文件」并退出 |
| XLSX | 仅 [`read_product_list.py`](../data/read_product_list.py) 处理单文件 |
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

脚本：[`read_product_list.py`](../data/read_product_list.py)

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

脚本：[`read_category_sales.py`](../data/read_category_sales.py)

**目的**：生成层次化 Markdown，供 [`rag_qa.py`](../data/rag/rag_qa.py) MD 切片（§3.4 [`rag_qa.md`](rag_qa.md) spec）使用。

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

**说明**：商品分类**写 MD 不洗 CSV**；MD 导出成功后**删除源 CSV**，避免 rag_qa 重复索引；rag_qa 切片仅读 MD。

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

适用：[`read_review_data.py`](../data/read_review_data.py)、[`read_store_finance_detail.py`](../data/read_store_finance_detail.py)、[`read_store_transaction_detail.py`](../data/read_store_transaction_detail.py)、[`read_traffic_channel_detail.py`](../data/read_traffic_channel_detail.py)、[`read_store_traffic_detail.py`](../data/read_store_traffic_detail.py)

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
| [`read_review_data.py`](../data/read_review_data.py) | `评价提交日期` |
| [`read_store_finance_detail.py`](../data/read_store_finance_detail.py) | `开始时间`, `结束时间` |
| [`read_store_transaction_detail.py`](../data/read_store_transaction_detail.py) | `开始日期`, `结束日期` |
| [`read_traffic_channel_detail.py`](../data/read_traffic_channel_detail.py) | `日期` |
| [`read_store_traffic_detail.py`](../data/read_store_traffic_detail.py) | `日期` |

### 5.2 订单商品数据流水线

脚本：[`read_order_product_data.py`](../data/read_order_product_data.py)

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

脚本：[`read_after_sales_order_data.py`](../data/read_after_sales_order_data.py)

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

脚本：[`read_category_sales.py`](../data/read_category_sales.py)

```mermaid
flowchart TB
    A[扫描 CSV_DIR] --> B[read_csv_file]
    B --> C[build_category_tree]
    C --> D[parse_category_name]
    D --> E[export_category_sales_md]
    E --> F[write_text UTF-8]
    F --> G[unlink 删除源 CSV]
```

### 5.5 商品列表 XLSX 流水线

脚本：[`read_product_list.py`](../data/read_product_list.py)

```mermaid
flowchart TB
    A[read_excel] --> B[detect_data_start_index]
    B --> C[get_columns_to_drop scan_df]
    C --> D[drop 列 + 删说明行]
    D --> E[to_excel 原地覆盖]
    E --> F[head 20 打印预览]
```

### 5.6 各脚本算法明细

#### 5.6.1 售后订单 — [`read_after_sales_order_data.py`](../data/read_after_sales_order_data.py)

| 项目 | 值 |
| --- | --- |
| 目录 | `美团/订单数据/售后订单数据/` |
| 清洗函数 | `clean_after_sales_order_data` |

**算法**：

1. `clean_string_columns(strip=False)` — 仅去 `\t`
2. `get_columns_to_drop(keep_same_columns=KEEP_SAME_COLUMNS, check_empty=False, strip=False)`
3. 删除全相同列（店铺三列保留）

**needs_save**：源编码非 UTF-8 / 存在待删相同列 / 仍含 `\t`

#### 5.6.2 订单商品 — [`read_order_product_data.py`](../data/read_order_product_data.py)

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

| 命令 | 脚本 | 功能 |
| --- | --- | --- |
| `python data/read_product_list.py` | [`read_product_list.py`](../data/read_product_list.py) | 清洗商品列表 XLSX 并打印前 20 行 |
| `python data/read_category_sales.py` | [`read_category_sales.py`](../data/read_category_sales.py) | 批量 CSV → MD 导出，成功后删除源 CSV |
| `python data/read_review_data.py` | [`read_review_data.py`](../data/read_review_data.py) | 批量清洗评价数据 CSV |
| `python data/read_store_finance_detail.py` | [`read_store_finance_detail.py`](../data/read_store_finance_detail.py) | 批量清洗门店财务明细 CSV |
| `python data/read_store_transaction_detail.py` | [`read_store_transaction_detail.py`](../data/read_store_transaction_detail.py) | 批量清洗门店成交明细 CSV |
| `python data/read_traffic_channel_detail.py` | [`read_traffic_channel_detail.py`](../data/read_traffic_channel_detail.py) | 批量清洗流量渠道明细 CSV |
| `python data/read_store_traffic_detail.py` | [`read_store_traffic_detail.py`](../data/read_store_traffic_detail.py) | 批量清洗门店流量明细 CSV |
| `python data/read_order_product_data.py` | [`read_order_product_data.py`](../data/read_order_product_data.py) | 批量清洗订单商品数据 CSV |
| `python data/read_after_sales_order_data.py` | [`read_after_sales_order_data.py`](../data/read_after_sales_order_data.py) | 批量清洗售后订单数据 CSV |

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
CSV: {csv名}（已删除）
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

### 7.1 公共工具域（[`read_common.py`](../data/read_common.py)）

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

### 7.2 商品列表域（[`read_product_list.py`](../data/read_product_list.py)）

| 方法 | 职责 |
| --- | --- |
| `detect_data_start_index(df)` | 识别 XLSX 数据起始行 |
| `clean_product_list()` | 完整清洗并写回 |
| `main()` | CLI 入口 + 前 20 行预览 |

### 7.3 商品分类销售域（[`read_category_sales.py`](../data/read_category_sales.py)）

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
| [`read_review_data.py`](../data/read_review_data.py) | `clean_date_column_report(DATE_COLUMNS)` | `make_date_clean_needs_save(DATE_COLUMNS)` |
| [`read_store_finance_detail.py`](../data/read_store_finance_detail.py) | 同上 | 同上 |
| [`read_store_transaction_detail.py`](../data/read_store_transaction_detail.py) | 同上 | 同上 |
| [`read_traffic_channel_detail.py`](../data/read_traffic_channel_detail.py) | 同上 | 同上 |
| [`read_store_traffic_detail.py`](../data/read_store_traffic_detail.py) | 同上 | 同上 |
| [`read_order_product_data.py`](../data/read_order_product_data.py) | `clean_order_product_data` | 自定义 `needs_save` |
| [`read_after_sales_order_data.py`](../data/read_after_sales_order_data.py) | `clean_after_sales_order_data` | 自定义 `needs_save` |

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
| [`data/rag/rag_qa.py`](../data/rag/rag_qa.py) | 清洗后 CSV/XLSX/MD（排除 `美团/订单数据`） | RAG 建库直接扫描 `美团/` |
| [`data/import_order_data_to_mysql.py`](../data/import_order_data_to_mysql.py) | 订单商品/售后 CSV | **导入时调用** `clean_order_product_data`、`clean_after_sales_order_data`，与清洗脚本逻辑一致 |
| [`spec/数据.md`](数据.md) | 商品列表字段说明 | 商品列表清洗后的字段文档 |

**推荐执行顺序**（首次或原始文件更新后）：

**方式 A — 一键全流程（推荐）**：见 §13 [`run_data_cleaning.py`](../data/run_data_cleaning.py)，清洗 → 建库 → MySQL 导入 → TDD 验证一次完成。

**方式 B — 分步手动**：

1. 运行各 [`read_*.py`](../data/read_common.py)（见 §6.1）完成清洗 / MD 导出
2. `python data/rag/rag_qa.py build` 建库（[`rag_qa.py`](../data/rag/rag_qa.py)）
3. `python data/import_order_data_to_mysql.py` 导入订单（[`import_order_data_to_mysql.py`](../data/import_order_data_to_mysql.py)）
4. 执行 TDD 验证套件（见 §14）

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
| Excel 无原子写 | [`read_product_list.py`](../data/read_product_list.py) 直接 `to_excel` | 关闭 Excel 后执行 |
| MD 无原子写 | `write_text` 直接覆盖 | 同上 |
| 全相同列误删 | 报表类会删恒定列（如单店店铺名） | 若需保留，扩展 `keep_same_columns` |
| 运行路径依赖 | `from read_common import` 需 `data/` 在 sys.path | 从项目根执行 `python data/read_xxx.py` |
| 问题订单未独立脚本 | `clean_problem_order_data` 仍在 [`import_order_data_to_mysql.py`](../data/import_order_data_to_mysql.py) | 后续可迁入 common |

---

## 10. 关键设计决策

| 决策 | 理由 |
| --- | --- |
| 公共逻辑集中到 [`read_common.py`](../data/read_common.py) | 9 个脚本共享列扫描、编码、写盘逻辑，避免重复 |
| 原子写盘（.tmp → replace） | 防止中途失败导致原文件损坏 |
| 幂等 needs_save 判定 | 重复运行不反复写盘，降低 IO 与文件锁冲突 |
| 订单店铺列强制保留 | 多门店扩展预留；MySQL 导入需要门店维度 |
| 商品分类销售转 MD | 配合 RAG 层次切片与父块召回 |
| XLSX 自动识别说明行 | 兼容「有/无第 2 行字段说明」两种导出格式 |
| 售后订单 strip=False | 部分字段可能含 intentional 空白，仅去 `\t` |
| 薄封装脚本模式 | 报表类仅差日期列名，lambda + 工厂函数即可 |
| 输出统一 UTF-8 | 与 rag_qa 建库、现代工具链一致；GBK 源文件自动转码 |
| 订单类不删全空列 | 与历史清洗行为一致，避免误删稀疏列 |
| 商品分类写 MD 后删 CSV | rag_qa 切片读 MD；删除源 CSV 避免重复索引 |
| clean 函数返回三元组 | 兼容 `import_order_data_to_mysql.apply_clean` 取 `result[0]` |
| 5 个报表脚本极简 main | 差异仅在 `DATE_COLUMNS`，逻辑全委托 common |
| 统一入口 + TDD 门禁 | 新数据导入必须跑通新用例且老用例不退化，避免 silent regression |
| TDD 用例按月份分文件 | `{month}_data_cases.py` 模板化，与 6 月样板一致，便于复制扩展 |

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

| 文件 | 说明 |
| --- | --- |
| [`data/read_common.py`](../data/read_common.py) | 公共工具（本规格 §3、§4） |
| [`data/read_after_sales_order_data.py`](../data/read_after_sales_order_data.py) | 售后订单 CSV 清洗 |
| [`data/read_order_product_data.py`](../data/read_order_product_data.py) | 订单商品 CSV 清洗 |
| [`data/read_store_traffic_detail.py`](../data/read_store_traffic_detail.py) | 门店流量明细 CSV 清洗 |
| [`data/read_traffic_channel_detail.py`](../data/read_traffic_channel_detail.py) | 流量渠道明细 CSV 清洗 |
| [`data/read_store_transaction_detail.py`](../data/read_store_transaction_detail.py) | 门店成交明细 CSV 清洗 |
| [`data/read_store_finance_detail.py`](../data/read_store_finance_detail.py) | 门店财务明细 CSV 清洗 |
| [`data/read_review_data.py`](../data/read_review_data.py) | 评价数据 CSV 清洗 |
| [`data/read_category_sales.py`](../data/read_category_sales.py) | 商品分类销售 CSV → MD |
| [`data/read_product_list.py`](../data/read_product_list.py) | 商品列表 Excel 清洗 |
| [`data/import_order_data_to_mysql.py`](../data/import_order_data_to_mysql.py) | 下游：MySQL 导入 |
| [`data/rag/rag_qa.py`](../data/rag/rag_qa.py) | 下游：RAG 建库 |
| `美团/` | 原始与清洗后数据 |
| [`spec/data_cleaning.md`](data_cleaning.md) | 本文件 |
| [`spec/数据.md`](数据.md) | 商品列表字段说明 |
| [`spec/rag_qa.md`](rag_qa.md) | RAG 建库规格 |
| [`data/run_data_cleaning.py`](../data/run_data_cleaning.py) | 统一入口：清洗 + 建库 + 导入 + TDD（§13） |
| [`tests/june_data_cases.py`](../tests/june_data_cases.py) | 6 月 TDD 用例常量（§14 参考模板） |
| [`tests/data_import_tdd_registry.py`](../tests/data_import_tdd_registry.py) | TDD 月份用例注册表（§14） |
| [`tests/test_data_import_tdd.py`](../tests/test_data_import_tdd.py) | TDD 统一验证入口（§14） |
| [`tests/rag_integration_helpers.py`](../tests/rag_integration_helpers.py) | RAG/MySQL 断言公共工具 |

---

## 13. 统一入口脚本（`run_data_cleaning.py`）

> **状态**：已实现。从项目根执行 `python data/run_data_cleaning.py`。

### 13.1 定位

| 项目 | 说明 |
| --- | --- |
| 脚本 | [`data/run_data_cleaning.py`](../data/run_data_cleaning.py) |
| 目标 | 新增/更新 `美团/` 数据后，**一条命令**完成清洗、下游导入与 TDD 验证 |
| 边界 | 仍只处理 §2.1 已登记的 9 类数据源；未知目录需先新增 `read_*.py` 并注册 |

### 13.2 编排流程

```mermaid
flowchart TB
    Start[run_data_cleaning.py] --> Clean[阶段1: 9 个 read_*.py 清洗/MD]
    Clean --> RAG[阶段2: rag_qa.py build]
    RAG --> MySQL[阶段3: import_order_data_to_mysql.py]
    MySQL --> TDD[阶段4: pytest TDD 套件 §14]
    TDD -->|全绿| Done[完成]
    TDD -->|失败| Fail[中止并输出失败用例]
```

**阶段 1 — 数据清洗**（顺序固定，与 §2.1 一致）：

| 序号 | 脚本 | 说明 |
| --- | --- | --- |
| 1 | [`read_product_list.py`](../data/read_product_list.py) | 商品列表 XLSX |
| 2 | [`read_category_sales.py`](../data/read_category_sales.py) | 商品分类 CSV → MD |
| 3 | [`read_review_data.py`](../data/read_review_data.py) | 评价数据 |
| 4 | [`read_store_finance_detail.py`](../data/read_store_finance_detail.py) | 门店财务明细 |
| 5 | [`read_store_transaction_detail.py`](../data/read_store_transaction_detail.py) | 门店成交明细 |
| 6 | [`read_traffic_channel_detail.py`](../data/read_traffic_channel_detail.py) | 流量渠道明细 |
| 7 | [`read_store_traffic_detail.py`](../data/read_store_traffic_detail.py) | 门店流量明细 |
| 8 | [`read_order_product_data.py`](../data/read_order_product_data.py) | 订单商品 |
| 9 | [`read_after_sales_order_data.py`](../data/read_after_sales_order_data.py) | 售后订单 |

任一子脚本抛异常时：**中止后续阶段**，不执行建库/导入/TDD（避免脏数据写入下游）。

**阶段 2 — RAG 建库**：调用 [`rag_qa.py`](../data/rag/rag_qa.py) `build`（全量或按 `--stages` 增量，与现有 CLI 一致）。

**阶段 3 — MySQL 导入**：调用 [`import_order_data_to_mysql.py`](../data/import_order_data_to_mysql.py) 批量导入订单类 CSV。

**阶段 4 — TDD 验证**：自动执行 §14 定义的 pytest 套件；**全部通过**方视为本次导入成功。

**阶段 5 — Harness 门禁（建议）**：流水线完成后手动或通过 CI 执行 `python harness/run.py --all --integration`，校验 [`harness/registry.yaml`](../harness/registry.yaml) 中 data_cleaning / data_model / rag_qa 相关 C 约束。日常启动 Web/Gateway **不强制**此步骤。

### 13.3 CLI 设计

```bash
# 全流程（默认）
python data/run_data_cleaning.py

# 仅清洗，不建库/不导入/不跑测试
python data/run_data_cleaning.py --clean-only

# 跳过清洗，仅建库 + 导入 + TDD（清洗已完成时）
python data/run_data_cleaning.py --skip-clean

# 指定 TDD 月份 token（如 202607）；默认跑全部已登记月份套件
python data/run_data_cleaning.py --tdd-month 202607

# 仅跑 TDD（清洗/建库/导入均已完成时）
python data/run_data_cleaning.py --tdd-only --tdd-month 202607

# 变更扫描（仅报告，并更新 sync_state）
python data/run_data_cleaning.py --sync

# 预览将更新的 stage 与 SQL 文件（不写盘）
python data/run_data_cleaning.py --dry-run

# 选择性更新：扫描 diff → 仅 force-stage 受影响 RAG + 仅 import 变更 CSV
python data/run_data_cleaning.py --apply

# 一次性回填 chunk_registry + order_row_registry + sync_state 基线
python data/run_data_cleaning.py --backfill

# 从现有索引/registry 反查生成 data_manifest.json
python data/run_data_cleaning.py --manifest-only
```

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--clean-only` | false | 只执行阶段 1 |
| `--skip-clean` | false | 跳过阶段 1 |
| `--skip-rag` | false | 跳过 RAG build |
| `--skip-mysql` | false | 跳过 MySQL 导入 |
| `--skip-tdd` | false | 跳过 TDD（调试用，**生产导入不建议**） |
| `--tdd-month` | 全部 | 文件名日期 token，如 `202607` |
| `--tdd-only` | false | 仅执行阶段 4 |
| `--sync` | false | 扫描变更并更新 `data/sync_state.json` |
| `--apply` | false | 选择性 RAG/SQL 更新 + manifest |
| `--dry-run` | false | 预览变更，不执行更新 |
| `--backfill` | false | Phase0 回填 registry 与 sync_state |
| `--init-sync-state` | false | 仅写入 sync_state 基线 |
| `--manifest-only` | false | 反查生成 `data/data_manifest.json` |
| `--force` | false | `--apply` 时无变更也跑全流程 |

**Harness 建议**（阶段 4 通过后）：

```bash
python harness/run.py --all              # 快速门禁（~1 分钟）
python harness/run.py --all --integration  # 含 RAG search + MySQL 全链路
```

### 13.4 控制台输出约定

```
========== 阶段 1/4: 数据清洗 ==========
[1/9] read_product_list.py ... OK
[2/9] read_category_sales.py ... OK
...
========== 阶段 2/4: RAG 建库 ==========
...
========== 阶段 3/4: MySQL 导入 ==========
...
========== 阶段 4/4: TDD 验证 ==========
pytest tests/test_data_import_tdd.py -k 202607 ... PASSED (12/12)
全部完成。
```

任一阶段失败时打印 `阶段 N 失败，已中止`，并以非零 exit code 退出。

---

## 14. TDD 验证方案（红 → 绿 → 重构）

> 新增月份或新批次 `美团/` 数据时，**先写测试、再跑流水线、再修代码**，确保新数据导入成功且历史数据未被破坏。  
> **参考实现**：[`tests/test_june_data_integration.py`](../tests/test_june_data_integration.py) + [`tests/june_data_cases.py`](../tests/june_data_cases.py)（6 月 202606 样板）。

### 14.1 TDD 循环

```mermaid
flowchart LR
    Red[红: 写新月份用例\npytest 预期 FAIL] --> Green[绿: run_data_cleaning\n新用例 PASS]
    Green --> Refactor[重构: 修复清洗/切片/SQL\n老用例仍 PASS]
    Refactor --> Red
```

| 阶段 | 动作 | 通过标准 |
| --- | --- | --- |
| **红（Red）** | 在 `tests/{month}_data_cases.py` 新增 token、路径 pattern、search 问题；扩展 `test_data_import_tdd.py` | 未导入前运行 pytest，**新数据相关用例 FAIL**（证明测试有效） |
| **绿（Green）** | 将新 CSV/XLSX 放入 `美团/` 对应目录，执行 `run_data_cleaning.py` | **新数据用例全部 PASS** |
| **重构（Refactor）** | 若绿阶段仍有失败，定位 `read_*.py` / `rag_qa` / `import_order` 并修复后重跑 | 新用例 PASS，且 **PRIOR 老数据回归用例仍 PASS** |

**原则**：老数据回归用例（`PRIOR_MONTH_TOKENS`）与新版块完整性用例，**每次导入都必须跑**；仅新月份块可增量追加。

### 14.2 测试分层

| 层级 | ID | pytest 标记 | 验证目标 | 参考用例 |
| --- | --- | --- | --- | --- |
| A | 索引完整性 | 无 / 快速 | Faiss / metadata / LanceDB 计数一致；chunk_id 无重复 | `test_rag_storage_counts_consistent` |
| B | **新数据导入** | `@pytest.mark.integration`（MySQL 部分） | 新月份源文件已 indexed；chunk 数 > 0；MySQL 行数 > 0；`data_import_log` 有 success | `test_rag_june_*`、`test_mysql_june_*` |
| C | **老数据回归** | `@pytest.mark.integration` | 历史月份 token 源文件仍在索引中；MySQL 历史 `order_date` / `source_file` 行数 > 0 | `test_rag_prior_month_*`、`test_mysql_prior_month_*` |
| D | 检索回归 | `@pytest.mark.integration` | 新月份 search 命中预期源；**历史种子问题**仍能命中旧源文件 | `test_june_search_cases`、`test_april_seed_still_works` |

**执行策略**：

```bash
# 快速层（无需 LLM rerank，秒级）— 每次导入必跑
pytest tests/test_data_import_tdd.py -m "not integration" -k "202607 or storage"

# 全链路层（需已 build 索引、MySQL、bge 模型）— 导入后必跑
pytest tests/test_data_import_tdd.py -m integration -k "202607"
```

TDD 失败时 `run_data_cleaning.py` **整体视为失败**，即使清洗/建库/导入步骤本身未抛异常。

### 14.3 新月份用例模板（`{month}_data_cases.py`）

以 6 月样板抽象，新增月份（如 7 月 `202607`）需定义：

| 常量 | 示例（6 月） | 说明 |
| --- | --- | --- |
| `{MONTH}_FILE_TOKEN` | `"202606"` | 文件名日期前缀 `YYYYMM` |
| `{MONTH}_DATE_RANGE` | `"20260601-20260630"` | 完整日期区间 |
| `{MONTH}_ORDER_DATE_START/END` | `2026-06-01` ~ `2026-06-30` | MySQL `order_date` 范围 |
| `{MONTH}_RAG_SOURCE_PATTERNS` | `[["商品销售","202606"], ...]` | 七类 RAG 源路径 AND 匹配 |
| `{MONTH}_SEARCH_CASES` | 见 [`june_data_cases.py`](../tests/june_data_cases.py) | 至少 1 条全链路 search |
| `PRIOR_MONTH_TOKENS` | `["202604","202605"]` | **老数据**文件名 token 列表 |
| `PRIOR_MYSQL_DATE_RANGES` | 4 月、5 月日期区间 | MySQL 历史行数断言 |
| `{PRIOR}_SEED_REGRESSION_CASE` | 4 月胶带胶水 | 历史检索不被新数据破坏 |

**新数据导入成功 — 最低断言清单**（层级 B）：

1. RAG：`{MONTH}_RAG_SOURCE_PATTERNS` 每类路径至少 1 个 chunk
2. RAG：含 `{MONTH}_FILE_TOKEN` 的 metadata 非空
3. MySQL（若有订单 CSV）：`order_product_item` 在 `{MONTH}_ORDER_DATE_*` 内行数 > 0
4. MySQL：`data_import_log` 存在含 `{MONTH}_FILE_TOKEN` 的 `status='success'` 记录
5. MySQL：新文件 `source_file` 的 `order_date` 不越界到其它月份

**老数据不受影响 — 最低断言清单**（层级 C + D）：

1. RAG：每个 `PRIOR_MONTH_TOKENS` 在 metadata 中仍有源文件且 chunk > 0
2. RAG：同文件内无异常 text 重复（[`assert_no_duplicate_text_in_files`](../tests/rag_integration_helpers.py)）
3. MySQL：每个 `PRIOR_MYSQL_DATE_RANGES` 区间行数 > 0
4. MySQL：每个 `PRIOR_MONTH_TOKENS` 的 `source_file` 记录数 > 0
5. Search：至少 1 条 `PRIOR_SEED_REGRESSION_CASE` 仍命中历史源文件（如 4 月类目问题）

### 14.4 测试文件规划

| 文件 | 职责 |
| --- | --- |
| [`tests/rag_integration_helpers.py`](../tests/rag_integration_helpers.py) | 公共断言：`assert_search_case`、`filter_metadata_by_token` 等 |
| [`tests/june_data_cases.py`](../tests/june_data_cases.py) | 6 月常量（**模板**） |
| `tests/{month}_data_cases.py` | 各月份常量（新增月份时复制模板） |
| [`tests/test_june_data_integration.py`](../tests/test_june_data_integration.py) | 6 月集成测试（**模板**） |
| `tests/test_data_import_tdd.py` | **统一入口**：参数化加载各 `{month}_data_cases`，供 `run_data_cleaning.py` 调用 |

`test_data_import_tdd.py` 实现后，`run_data_cleaning.py` 阶段 4 等价于：

```bash
pytest tests/test_data_import_tdd.py -m "not integration" --tb=short -q
pytest tests/test_data_import_tdd.py -m integration --tb=short -q
```

可按 `--tdd-month` 过滤 `-k 202607`。

### 14.5 新增月份操作清单（TDD 工作流）

以导入 **202607** 为例：

1. **红**：复制 `june_data_cases.py` → `july_data_cases.py`，改 token / 日期 / pattern / search 问题；在 `test_data_import_tdd.py` 注册 7 月模块
2. 运行 `pytest tests/test_data_import_tdd.py -k 202607` → 新用例 **FAIL**（预期）
3. 将 7 月原始文件放入 `美团/` 对应子目录
4. **绿**：`python data/run_data_cleaning.py --tdd-month 202607`
5. 确认：7 月用例 **PASS**，4–6 月 PRIOR 用例 **PASS**
6. **重构**（若失败）：按失败层级回溯 — 清洗脚本 → MD 结构 → `rag_qa build` → MySQL 导入 → 重跑直至全绿

### 14.6 与 pytest 标记的关系

| 标记 | 定义位置 | TDD 中的用途 |
| --- | --- | --- |
| （无） | — | 层级 A：索引结构、计数一致性，**不依赖 LLM** |
| `integration` | [`pytest.ini`](../pytest.ini) | 层级 B/C/D：MySQL 连接、RAG search 全链路 |
| `langgraph` | [`pytest.ini`](../pytest.ini) | 不在 data_cleaning TDD 范围内 |

日常 CI 可先跑 `pytest -m "not integration"` 做快速回归；完整导入验收必须包含 `-m integration`。

### 14.7 失败诊断指引

| 失败用例类型 | 优先排查 |
| --- | --- |
| 新月份 RAG 源文件不存在 | 清洗是否成功；`rag_qa build` 是否扫描到路径；商品分类 CSV 是否已转 MD |
| 新月份 chunk 为 0 | MD/CSV 内容是否为空；切片规则是否匹配 heading |
| MySQL 新月份行数为 0 | 订单 CSV 是否在 `美团/订单数据/`；`import_order_data_to_mysql` 日志 |
| 老月份 chunk / 行数为 0 | **严重**：是否误删/覆盖历史文件；build 是否全量重建丢数据 |
| 老月份 search 失败 | 新 chunk 是否挤占 rerank；父块/heading 是否被新 MD 破坏 |
| 同文件 text 重复 | 重复 build 或 CSV+MD 双索引（商品分类应只留 MD） |

---

---

## 14. 约束条件 (Constraints)

### C1: 编码统一
- 清洗后 CSV 必须 UTF-8 写盘；读入须 `detect_source_encoding` 兼容 GBK

### C2: 原子写盘
- 保存须经临时文件再 rename，避免半写 corrupt

### C3: 幂等
- `needs_save=false` 时不得无意义覆盖；重复运行结果一致

### C4: 类目 CSV 转 MD
- `read_category_sales` 成功导出 MD 后须删除源 CSV，避免 RAG 重复索引

### C5: 订单数据隔离
- `美团/订单数据/**` 仅走 MySQL 导入，不进入 RAG 扫描（与 `rag_qa` 排除规则一致）

### C6: TDD 门禁
- 新月份数据导入后须跑 `test_data_import_tdd.py` 快速层；全链路层需索引与 MySQL 就绪

---

## Harness 门禁（Guides + Sensors）

> 全局 Harness 规格：[`spec/harness_system.md`](harness_system.md)。全局注册表：[`harness/registry.yaml`](../harness/registry.yaml)。

### 本模块约束（Inform）

| 约束 ID | 标题 | Harness 测试类 |
| --- | --- | --- |
| `data_cleaning.C1`～`C6` | 编码、原子写盘、幂等、CSV 转 MD、订单隔离、TDD 门禁 | `tests/test_harness_verify_cleaning.py`（`TestDataCleaning_*`） |
| `data_model.C1`～`C5` | 表白名单、订单 JOIN、RAG/SQL 分工、导入幂等、订单不进 RAG | 同上（`TestDataModel_*`） |

### 何时跑 Harness

| 场景 | 命令 |
| --- | --- |
| 修改任意 `read_*.py` / `run_data_cleaning.py` 后 | `python harness/run.py --all` |
| **`run_data_cleaning.py` 全流程完成后** | `python harness/run.py --all --integration` |
| 仅 TDD 快速层（§14） | `python data/run_data_cleaning.py --tdd-only` |
| 日常启动 Web / Gateway | **不强制**跑 Harness |

§14 TDD 与 Harness 分工：TDD（`test_data_import_tdd.py`）验证**数据导入正确性**；Harness Verify 验证 **C 约束机械合规**（编码、原子写盘、订单隔离等）。

---

## 15. 变更记录

| 日期 | 说明 |
| --- | --- |
| 2026-06-29 | 初版：抽取 `read_common.py` 公共工具；9 个 `read_*.py` 脚本统一批处理与幂等保存；商品分类销售 CSV→MD 层次导出规格 |
| 2026-06-29 | 报表类 5 脚本统一 `clean_date_column_report` + `make_date_clean_needs_save` |
| 2026-06-29 | CSV 写出统一 UTF-8 + 临时文件原子替换 + needs_save 跳过 |
| 2026-06-29 | `import_order_data_to_mysql` 改为从 `read_common` 导入编码/读取工具 |
| 2026-06-29 | 合并原 `data_clean.md` 独有章节（rag_qa 对照、算法明细、风险、文件索引） |
| 2026-07-07 | 各脚本名增加可点击跳转链接；商品分类销售 MD 导出后删除源 CSV |
| 2026-07-07 | §13 统一入口 `run_data_cleaning.py` 规格；§14 TDD 红-绿-重构验证方案（新数据导入 + 老数据回归） |
| 2026-07-07 | 实现 `run_data_cleaning.py`、`test_data_import_tdd.py`、`data_import_tdd_registry.py` |
| 2026-07-08 | §Harness 门禁；§13 阶段 5 建议跑 `python harness/run.py --all --integration` |

---

*文档版本：与 [`data/read_common.py`](../data/read_common.py) 及 §12 所列 9 个 `read_*.py`、`run_data_cleaning.py` 当前实现同步。*
