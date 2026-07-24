# -*- coding: utf-8 -*-
"""TDD：扫描与元数据解析（spec §2）"""

from __future__ import annotations

from pathlib import Path


class TestParseDateRange:
    """§2.6 日期范围解析"""

    def test_yyyymmdd_dash_range(self, rag_qa):
        assert rag_qa.parse_date_range("20260401-20260430-report.csv") == "20260401-20260430"

    def test_yyyymmdd_underscore_range(self, rag_qa):
        assert rag_qa.parse_date_range("20260401_20260430.csv") == "20260401-20260430"

    def test_no_date_returns_empty(self, rag_qa):
        assert rag_qa.parse_date_range("商品列表.xlsx") == ""


class TestInferDataCategory:
    """§2.5 数据类别推断"""

    def test_product_path(self, rag_qa):
        assert rag_qa.infer_data_category("美团/商品数据/商品销售/a.csv") == "商品"

    def test_traffic_path(self, rag_qa):
        assert rag_qa.infer_data_category("美团/流量数据/门店流量明细/a.csv") == "流量"

    def test_product_list_xlsx(self, rag_qa):
        assert rag_qa.infer_data_category("美团/商品列表.xlsx") == "商品"

    def test_unknown_path(self, rag_qa):
        assert rag_qa.infer_data_category("美团/其他/abc.csv") == "未知"


class TestInferDataDomain:
    """§2.5b 数据领域推断"""

    def test_store_traffic(self, rag_qa):
        assert (
            rag_qa.infer_data_domain("美团/流量数据/门店流量明细/a.csv") == "门店流量明细"
        )

    def test_channel_traffic(self, rag_qa):
        assert (
            rag_qa.infer_data_domain("美团/流量数据/流量渠道明细/a.csv") == "流量渠道明细"
        )

    def test_deal_detail(self, rag_qa):
        assert (
            rag_qa.infer_data_domain("美团/交易数据/门店成交明细/a.csv") == "门店成交明细"
        )

    def test_category_sales(self, rag_qa):
        assert (
            rag_qa.infer_data_domain("美团/商品数据/商品分类销售/a.md") == "商品分类销售"
        )

    def test_product_list(self, rag_qa):
        assert rag_qa.infer_data_domain("美团/商品列表.xlsx") == "商品列表"

    def test_resolve_from_source_file_when_missing(self, rag_qa):
        meta = {"source_file": "美团/服务数据/评价数据/a.csv"}
        assert rag_qa.resolve_chunk_data_domain(meta) == "评价数据"


class TestScanFiles:
    """§2.2 / §2.3 扫描与排除"""

    def test_scan_includes_csv_md_excludes_order(self, rag_qa, sample_scan_root: Path):
        files = rag_qa.scan_files(
            root="美团",
            exclude=["美团/订单数据"],
        )
        rel_paths = {rag_qa._normalize_rel_path(f) for f in files}
        assert any(p.endswith("test.csv") for p in rel_paths)
        assert any(p.endswith("test.md") for p in rel_paths)
        assert not any("订单数据" in p for p in rel_paths)
        assert not any(p.endswith(".txt") for p in rel_paths)

    def test_scan_empty_root_returns_empty(self, rag_qa, tmp_path: Path):
        missing = tmp_path / "not_exist"
        assert rag_qa.scan_files(root=str(missing)) == []

    def test_scan_excludes_category_sales_csv(self, rag_qa, sample_scan_root: Path):
        """商品分类销售目录仅纳入 MD，排除 CSV 原始导出"""
        cat_dir = sample_scan_root / "美团" / "商品数据" / "商品分类销售"
        (cat_dir / "20260601-20260630-test.csv").write_text("类目名称,a\n食品>零食,1\n", encoding="utf-8")
        files = rag_qa.scan_files(root="美团", exclude=["美团/订单数据"])
        rel_paths = {rag_qa._normalize_rel_path(f) for f in files}
        assert "美团/商品数据/商品分类销售/20260401-20260430-test.md" in rel_paths
        assert not any(p.endswith(".csv") and "商品分类销售" in p for p in rel_paths)


class TestStoreConfig:
    """§2.7 门店元数据"""

    def test_get_store_config_from_yaml(self, rag_qa):
        store = rag_qa.get_store_config()
        assert store["store_id"] == "29800447"
        assert "鲸条甄选" in store["store_name"]
        assert store["store_city"] == "上海"
