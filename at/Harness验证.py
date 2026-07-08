"""
股票深度研究报告验证器测试用例
基于 TDD 模式，针对 SPEC 文档中的约束条件 C1-C8
"""
import pytest
import sys
import os

# 添加项目根目录到 Python 路径
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.validator import StockReportValidator


class TestC1_DimensionCompleteness:
    """C1: 维度完整性测试"""
    
    def test_all_dimensions_present(self):
        """测试：报告包含全部 4 个维度"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is True
        assert len(validator.get_errors()) == 0
    
    def test_missing_fundamental_dimension(self):
        """测试：缺少 fundamental 维度"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is False
        errors = validator.get_errors()
        assert any("C1" in error and "fundamental" in error for error in errors)
    
    def test_missing_multiple_dimensions(self):
        """测试：缺少多个维度"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is False
        errors = validator.get_errors()
        assert any("C1" in error for error in errors)


class TestC2_SummaryMinLength:
    """C2: 摘要最小长度测试"""
    
    def test_all_summaries_meet_min_length(self):
        """测试：所有维度的摘要都满足最小长度要求"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is True
    
    def test_summary_too_short(self):
        """测试：摘要长度不足"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点", "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is False
        errors = validator.get_errors()
        assert any("C2" in error and "analyst" in error for error in errors)
    
    def test_missing_summary_field(self):
        """测试：缺少 summary 字段"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is False
        errors = validator.get_errors()
        assert any("C2" in error and "analyst" in error for error in errors)


class TestC3_ConfidenceRange:
    """C3: 置信度范围测试"""
    
    def test_all_confidences_in_valid_range(self):
        """测试：所有置信度都在有效范围内"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is True
    
    def test_confidence_exceeds_max(self):
        """测试：置信度超过最大值"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 1.5, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is False
        errors = validator.get_errors()
        assert any("C3" in error and "fundamental" in error for error in errors)
    
    def test_confidence_below_min(self):
        """测试：置信度低于最小值"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": -0.1, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is False
        errors = validator.get_errors()
        assert any("C3" in error and "market" in error for error in errors)
    
    def test_confidence_boundary_values(self):
        """测试：置信度边界值 (0.0 和 1.0)"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.0, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 1.0, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.5, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is True


class TestC4_RatingValidValues:
    """C4: 评级有效值测试"""
    
    def test_valid_rating_buy(self):
        """测试：有效的 buy 评级"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is True
    
    def test_valid_rating_hold(self):
        """测试：有效的 hold 评级"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "hold",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is True
    
    def test_valid_rating_sell(self):
        """测试：有效的 sell 评级"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "sell",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is True
    
    def test_invalid_rating(self):
        """测试：无效的评级值"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "strong_buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is False
        errors = validator.get_errors()
        assert any("C4" in error for error in errors)


class TestC5_SourcesCount:
    """C5: 来源数量测试"""
    
    def test_sources_count_meets_minimum(self):
        """测试：来源数量满足最小要求"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is True
    
    def test_sources_count_below_minimum(self):
        """测试：来源数量低于最小要求"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is False
        errors = validator.get_errors()
        assert any("C5" in error for error in errors)
    
    def test_sources_count_exactly_minimum(self):
        """测试：来源数量正好等于最小要求"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is True


class TestC6_RiskFactors:
    """C6: 风险因素测试"""
    
    def test_risk_factors_not_empty(self):
        """测试：风险因素列表不为空"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is True
    
    def test_risk_factors_empty(self):
        """测试：风险因素列表为空"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": [],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is False
        errors = validator.get_errors()
        assert any("C6" in error for error in errors)


class TestC7_RequiredFields:
    """C7: 必填字段测试"""
    
    def test_all_required_fields_present(self):
        """测试：所有必填字段都存在"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is True
    
    def test_missing_stock_code(self):
        """测试：缺少 stock_code 字段"""
        report = {
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is False
        errors = validator.get_errors()
        assert any("C7" in error and "stock_code" in error for error in errors)
    
    def test_missing_stock_name(self):
        """测试：缺少 stock_name 字段"""
        report = {
            "stock_code": "600519",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is False
        errors = validator.get_errors()
        assert any("C7" in error and "stock_name" in error for error in errors)
    
    def test_missing_report_date(self):
        """测试：缺少 report_date 字段"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is False
        errors = validator.get_errors()
        assert any("C7" in error and "report_date" in error for error in errors)
    
    def test_invalid_report_date_format(self):
        """测试：report_date 格式无效"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026/04/20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is False
        errors = validator.get_errors()
        assert any("C7" in error and "report_date 格式" in error for error in errors)
    
    def test_valid_report_date_format(self):
        """测试：report_date 格式有效"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is True


class TestC8_AkShareDataUsage:
    """C8: AkShare 数据使用测试"""
    
    def test_all_dimensions_have_akshare_data(self):
        """测试：所有维度都有 akshare_data 字段"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is True
    
    def test_missing_akshare_data_in_dimension(self):
        """测试：某个维度缺少 akshare_data 字段"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is False
        errors = validator.get_errors()
        assert any("C8" in error and "analyst" in error for error in errors)
    
    def test_missing_akshare_version(self):
        """测试：缺少 akshare_version 字段"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": True},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"]
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is False
        errors = validator.get_errors()
        assert any("C8" in error and "akshare_version" in error for error in errors)
    
    def test_akshare_data_false_value(self):
        """测试：akshare_data 为 False（表示未使用 AkShare 数据）"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {"summary": "测试基本面分析" * 15, "confidence": 0.85, "akshare_data": True},
                "market": {"summary": "测试市场面分析" * 15, "confidence": 0.78, "akshare_data": True},
                "news": {"summary": "测试消息面分析" * 15, "confidence": 0.72, "akshare_data": False},
                "analyst": {"summary": "测试分析师观点" * 15, "confidence": 0.80, "akshare_data": True}
            },
            "overall_rating": "buy",
            "risk_factors": ["风险因素1", "风险因素2"],
            "sources": ["https://example1.com", "https://example2.com", "https://example3.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is True


class TestIntegration:
    """集成测试：测试完整报告的验证"""
    
    def test_complete_valid_report(self):
        """测试：完整的有效报告"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {
                    "summary": "贵州茅台是中国领先的白酒制造商，拥有强大的品牌价值和市场地位。公司主营业务为茅台酒的生产与销售，产品包括茅台酒和系列酒。近期财报显示，公司营收和利润保持稳定增长，毛利率维持在较高水平。公司具有强大的品牌优势和市场竞争力，在行业中处于领先地位。",
                    "confidence": 0.85,
                    "akshare_data": True
                },
                "market": {
                    "summary": "近期股价呈现震荡上行趋势，成交量相对稳定。技术指标显示，RSI指标处于中性偏强区域，MACD指标出现金叉信号，短期内可能继续走强。整体市场情绪偏向乐观，投资者对公司未来发展保持信心。股价表现相对稳健，显示出较强的抗跌性和上涨潜力。",
                    "confidence": 0.78,
                    "akshare_data": True
                },
                "news": {
                    "summary": "近期公司发布了年度业绩报告，超出市场预期。行业方面，白酒行业整体保持稳定发展，消费升级趋势明显。公司新产品推出受到市场关注，有望带来新的增长点。同时，公司在市场拓展和产品创新方面也取得了积极进展，为未来发展奠定了坚实基础。",
                    "confidence": 0.72,
                    "akshare_data": True
                },
                "analyst": {
                    "summary": "多家机构给予买入评级，目标价区间在1800-2000元之间。分析师普遍认为公司基本面稳健，长期投资价值突出。建议关注公司新产品市场表现和行业政策变化。多数分析师对公司未来业绩增长持乐观态度，认为公司具有较强的持续发展能力。",
                    "confidence": 0.80,
                    "akshare_data": True
                }
            },
            "overall_rating": "buy",
            "risk_factors": [
                "宏观经济下行风险",
                "行业政策变化风险",
                "市场竞争加剧风险"
            ],
            "sources": [
                "https://finance.sina.com.cn/stock/600519",
                "https://www.eastmoney.com/600519",
                "https://www.10jqka.com.cn/600519"
            ],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is True
        assert len(validator.get_errors()) == 0
    
    def test_report_with_multiple_errors(self):
        """测试：包含多个错误的报告"""
        report = {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "report_date": "2026-04-20",
            "dimensions": {
                "fundamental": {
                    "summary": "测试基本面分析",
                    "confidence": 1.5,
                    "akshare_data": True
                },
                "market": {
                    "summary": "测试市场面分析" * 15,
                    "confidence": 0.78,
                    "akshare_data": True
                },
                "news": {
                    "summary": "测试消息面分析" * 15,
                    "confidence": 0.72,
                    "akshare_data": True
                }
            },
            "overall_rating": "strong_buy",
            "risk_factors": [],
            "sources": ["https://example1.com"],
            "akshare_version": "1.10.60"
        }
        
        validator = StockReportValidator(report)
        assert validator.validate() is False
        errors = validator.get_errors()
        assert len(errors) >= 4
