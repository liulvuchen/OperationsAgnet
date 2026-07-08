# -*- coding: utf-8 -*-
"""
报告生成与结构校验模块

将分析结果组装为符合 Spec 的结构化 JSON 报告，
并提供 validate_report() 作为报告的唯一校验入口。

架构定位：最顶层模块，调用 collector + analyzer，输出最终报告。

关于 validate_report() 的设计：
错误信息中嵌入修复指令（Harness Engineering 核心理念），
让 AI Agent 看到错误后可以自我纠正，形成闭环。
"""

import os
from datetime import date

from src.analyzer import compute_confidence, determine_rating, extract_risk_factors
from src.client import QwenResearchClient
from src.collector import CollectionResult, StockDataCollector

# ---- Spec 中定义的约束常量 ----
REQUIRED_DIMENSIONS = ["fundamental", "market", "news", "analyst"]
VALID_RATINGS = {"buy", "hold", "sell"}
MIN_SUMMARY_LENGTH = 100
MIN_SOURCES = 3
REQUIRED_FIELDS = ["stock_code", "stock_name", "report_date"]


def validate_report(report: dict) -> list[dict]:
    """
    校验研报结构是否符合 Spec 约束。

    返回错误列表，空列表表示校验通过。
    每个错误包含 type（错误类型）、detail（详情）、fix（修复指令）。
    修复指令让 AI Agent 可以直接执行修复（Harness Engineering 理念）。
    """
    errors = []

    # C7: 必填字段检查
    for field_name in REQUIRED_FIELDS:
        if not report.get(field_name):
            errors.append({
                "type": "missing_field",
                "detail": f"缺少必填字段: {field_name}",
                "fix": f"在报告中添加 '{field_name}' 字段，确保值非空。",
            })

    # C1: 维度完整性
    dims = report.get("dimensions", {})
    for dim in REQUIRED_DIMENSIONS:
        if dim not in dims:
            errors.append({
                "type": "missing_dimension",
                "detail": f"缺少维度: {dim}",
                "fix": (
                    f"在 dimensions 中添加 '{dim}' 键，"
                    f"包含 'summary'(>=100字) 和 'confidence'(0-1) 字段。"
                    f"参考 spec/research_spec.md 中的输出格式。"
                ),
            })

    # C2 + C3: 每个维度的字段校验
    for dim_name, dim_data in dims.items():
        if not isinstance(dim_data, dict):
            errors.append({
                "type": "invalid_dimension_format",
                "detail": f"维度 {dim_name} 格式错误，应为字典",
                "fix": f"将 dimensions['{dim_name}'] 改为 {{'summary': '...', 'confidence': 0.8}} 格式。",
            })
            continue

        # C2: 摘要最小长度
        summary = dim_data.get("summary", "")
        if len(summary) < MIN_SUMMARY_LENGTH:
            errors.append({
                "type": "summary_too_short",
                "detail": f"{dim_name}: 摘要长度 {len(summary)} 字符，要求至少 {MIN_SUMMARY_LENGTH}",
                "fix": (
                    f"扩充 dimensions['{dim_name}']['summary'] 的内容，"
                    f"至少 {MIN_SUMMARY_LENGTH} 个字符。"
                    f"可重新调用 collector.collect_single('{dim_name}') 获取更详细的数据。"
                ),
            })

        # C3: 置信度范围
        confidence = dim_data.get("confidence")
        if confidence is None:
            errors.append({
                "type": "missing_confidence",
                "detail": f"{dim_name}: 缺少 confidence 字段",
                "fix": f"为 dimensions['{dim_name}'] 添加 'confidence' 字段，值域 [0.0, 1.0]。",
            })
        elif not isinstance(confidence, (int, float)) or not (0 <= confidence <= 1):
            errors.append({
                "type": "confidence_out_of_range",
                "detail": f"{dim_name}: confidence={confidence}，超出 [0, 1] 范围",
                "fix": (
                    f"将 dimensions['{dim_name}']['confidence'] 修正为 0.0 到 1.0 之间的值。"
                    f"使用 analyzer.compute_confidence() 计算。"
                ),
            })

    # C4: 评级有效值
    rating = report.get("overall_rating", "")
    if rating not in VALID_RATINGS:
        errors.append({
            "type": "invalid_rating",
            "detail": f"评级 '{rating}' 不在有效值列表 {VALID_RATINGS} 中",
            "fix": (
                f"将 overall_rating 修改为 'buy'、'hold' 或 'sell' 之一。"
                f"使用 analyzer.determine_rating() 计算。"
            ),
        })

    # C5: 来源数量
    sources = report.get("sources", [])
    if len(sources) < MIN_SOURCES:
        errors.append({
            "type": "insufficient_sources",
            "detail": f"来源数量 {len(sources)}，要求至少 {MIN_SOURCES} 个",
            "fix": (
                f"补充 sources 列表，至少 {MIN_SOURCES} 个 URL。"
                f"来源可从 CollectionResult.all_sources 中获取。"
            ),
        })

    # C6: 风险因素
    risk_factors = report.get("risk_factors", [])
    if not risk_factors:
        errors.append({
            "type": "empty_risk_factors",
            "detail": "risk_factors 为空列表",
            "fix": (
                "使用 analyzer.extract_risk_factors() 提取风险因素。"
                "任何投资都有风险，空列表说明分析不完整。"
            ),
        })

    return errors


def generate_report(
    stock_code: str,
    stock_name: str,
    collection: CollectionResult,
    client: QwenResearchClient | None = None,
) -> dict:
    """
    根据采集结果生成结构化研究报告。

    Args:
        stock_code: 股票代码
        stock_name: 股票名称
        collection: 多维度采集结果
        client: 可选的 Qwen 客户端（用于 AI 提取风险因素）

    Returns:
        符合 Spec 格式的研报字典
    """
    # 构建各维度的分析结果
    dimensions = {}
    for dim_name, search_result in collection.results.items():
        if search_result.success:
            summary = search_result.content
            confidence = compute_confidence(summary)
        else:
            summary = f"数据采集失败: {search_result.error}"
            confidence = 0.0

        dimensions[dim_name] = {
            "summary": summary,
            "confidence": confidence,
        }

    # 计算综合评级
    scores = {dim: data["confidence"] for dim, data in dimensions.items()}
    overall_rating = determine_rating(scores)

    # 提取风险因素
    risk_factors = extract_risk_factors(collection, client)

    # 汇总来源
    sources = list(dict.fromkeys(collection.all_sources))

    report = {
        "stock_code": stock_code,
        "stock_name": stock_name,
        "report_date": date.today().isoformat(),
        "dimensions": dimensions,
        "overall_rating": overall_rating,
        "risk_factors": risk_factors,
        "sources": sources,
    }

    return report


def run_research(
    stock_code: str,
    stock_name: str = "",
    api_key: str | None = None,
    model: str = "qwen-max",
) -> dict:
    """
    端到端执行一次完整的股票深度研究。

    这是面向用户的顶层入口函数，串联：
    akshare(真实数据) -> Qwen(AI分析) -> analyzer(评分) -> reporter(组装报告)

    如果不提供 api_key，则仅使用 akshare 数据生成报告（不调用 Qwen）。
    """
    client = None
    if api_key or os.getenv("DASHSCOPE_API_KEY"):
        try:
            client = QwenResearchClient(api_key=api_key, model=model)
        except ValueError:
            pass

    collector = StockDataCollector(client)
    collection = collector.collect_all(stock_code)

    # 如果没有传入名称，使用 akshare 获取的名称
    resolved_name = stock_name or collection.stock_name or stock_code
    report = generate_report(stock_code, resolved_name, collection, client)

    # 校验报告结构
    errors = validate_report(report)
    if errors:
        report["_validation_errors"] = errors

    return report
