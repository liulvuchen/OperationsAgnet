# Stock Deep Research -- 规格文档 (Specification)

> 本文档是项目的"一等公民"。所有实现代码都是本规格的可执行表达。
> 修改本文档时必须同步更新对应的测试和实现。

## 功能目标

输入一个股票代码(如 "600519")，自动从多个维度联网搜索信息，
通过 Qwen 大模型进行分析，生成结构化深度研究报告。

## 系统架构

```
用户输入(股票代码)
      |
      v
  QwenClient          -- API 客户端层：封装 Qwen 联网搜索能力
      |
      v
  Collector            -- 数据采集层：按维度并行采集
      |
      v
  Analyzer             -- 分析层：汇总评分 + 风险识别
      |
      v
  Reporter             -- 报告层：生成结构化报告 + 校验
      |
      v
  结构化 JSON 报告
```

## 数据采集维度

| 维度 | 英文标识 | 采集内容 |
|------|---------|---------|
| 基本面 | fundamental | 公司简介、主营业务、近期财报摘要 |
| 市场面 | market | 近期股价走势、成交量变化、技术指标信号 |
| 消息面 | news | 近期重大新闻、公告、行业动态 |
| 分析师观点 | analyst | 机构评级、目标价、投资建议汇总 |

## 输出格式

报告必须严格遵循以下 JSON 结构：

```json
{
  "stock_code": "600519",
  "stock_name": "贵州茅台",
  "report_date": "2026-04-12",
  "dimensions": {
    "fundamental": {
      "summary": "不少于100字的基本面分析...",
      "confidence": 0.85
    },
    "market": {
      "summary": "不少于100字的市场面分析...",
      "confidence": 0.78
    },
    "news": {
      "summary": "不少于100字的消息面分析...",
      "confidence": 0.72
    },
    "analyst": {
      "summary": "不少于100字的分析师观点...",
      "confidence": 0.80
    }
  },
  "overall_rating": "buy",
  "risk_factors": ["风险因素1", "风险因素2"],
  "sources": ["https://...", "https://...", "https://..."]
}
```

## 约束条件(Constraints)

以下约束条件将直接转化为测试用例和 linter 规则：

### C1: 维度完整性
- 报告必须包含全部 4 个维度：fundamental, market, news, analyst
- 缺少任何一个维度视为报告不合格

### C2: 摘要最小长度
- 每个维度的 summary 字段不少于 100 个字符
- 空摘要或过短摘要说明数据采集不充分

### C3: 置信度范围
- 每个维度的 confidence 必须在 [0.0, 1.0] 闭区间内
- 超出范围说明评分逻辑有误

### C4: 评级有效值
- overall_rating 只能取 "buy"、"hold"、"sell" 三个值之一
- 其他值(如 "strong_buy"、"outperform")不被接受

### C5: 来源数量
- sources 列表必须包含至少 3 个来源 URL
- 来源过少说明研究深度不够

### C6: 风险因素
- risk_factors 列表不能为空
- 任何投资都有风险，空列表说明分析不完整

### C7: 必填字段
- stock_code, stock_name, report_date 为必填字段
- 缺少任何一个视为报告结构不完整

## API 依赖

- 模型：通过 DashScope 调用 Qwen 系列模型
- 联网搜索：enable_search=True, search_strategy="agent"
- 认证：通过 DASHSCOPE_API_KEY 环境变量
