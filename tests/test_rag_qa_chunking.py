# -*- coding: utf-8 -*-
"""TDD：切片策略（spec §3）"""

from __future__ import annotations

from pathlib import Path

import pandas as pd


class TestChunkCsv:
    """§3.2 CSV 按行切片"""

    def test_row_chunk_count_and_text_format(self, rag_qa, sample_csv: Path):
        chunks = rag_qa.chunk_csv(sample_csv)
        assert len(chunks) == 2
        c0 = chunks[0]
        assert c0.row_number == 2
        assert c0.file_type == "csv"
        assert c0.data_category == "商品"
        assert c0.date_range == "20260401-20260430"
        assert "[门店]" in c0.text
        assert "29800447" in c0.text
        assert "测试商品A" in c0.text
        assert "行号: 2" in c0.text

    def test_skip_empty_row(self, rag_qa, rag_project_root, tmp_path: Path):
        fp = tmp_path / "empty_row.csv"
        fp.write_text("a,b\n1,2\n,\n3,4\n", encoding="utf-8")
        chunks = rag_qa.chunk_csv(fp)
        assert len(chunks) == 2

    def test_chunk_id_stable(self, rag_qa, sample_csv: Path):
        a = rag_qa.chunk_csv(sample_csv)
        b = rag_qa.chunk_csv(sample_csv)
        assert [c.chunk_id for c in a] == [c.chunk_id for c in b]

    def test_drop_full_row_duplicates(self, rag_qa, tmp_path: Path):
        fp = tmp_path / "dup.csv"
        fp.write_text(
            "商品名称,销量\n"
            "商品A,1\n"
            "商品B,2\n"
            "商品A,1\n",
            encoding="utf-8",
        )
        chunks = rag_qa.chunk_csv(fp)
        assert len(chunks) == 2
        assert [c.row_number for c in chunks] == [2, 3]


class TestChunkMd:
    """§3.4 / §3.5 MD 层次切片与父块"""

    def test_heading_path_and_parent(self, rag_qa, sample_md: Path):
        chunks = rag_qa.chunk_md(sample_md)
        by_path = {c.heading_path: c for c in chunks if c.heading_path}
        assert "一级类目:文具办公" in by_path
        glue = by_path["一级类目:文具办公 > 二级类目:胶带胶水"]
        parent = by_path["一级类目:文具办公"]
        assert glue.parent_chunk_id == parent.chunk_id
        assert "459.46" in glue.text
        assert "[门店]" in glue.text
        # 一级块不含子块指标表，避免 embedding 重复（spec §3.4）
        assert "原价销售额（元）" not in parent.text

    def test_level2_chunk_has_metrics_table(self, rag_qa, sample_md: Path):
        chunks = rag_qa.chunk_md(sample_md)
        glue = next(c for c in chunks if c.heading_path and "胶带胶水" in c.heading_path)
        assert "原价销售额（元）" in glue.text

    def test_no_heading_whole_file_one_chunk(self, rag_qa, rag_project_root, tmp_path: Path):
        fp = tmp_path / "plain.md"
        fp.write_text("无标题全文内容", encoding="utf-8")
        chunks = rag_qa.chunk_md(fp)
        assert len(chunks) == 1
        assert chunks[0].heading_path is None


class TestChunkXlsx:
    """§3.3 XLSX 按行切片"""

    def test_xlsx_skips_description_row(self, rag_qa, rag_project_root, tmp_path: Path):
        fp = tmp_path / "list.xlsx"
        df_header = pd.DataFrame([["SKU", "名称"]])
        df_desc = pd.DataFrame([["字段说明", "商品名称"]])
        df_data = pd.DataFrame([["001", "商品A"], ["002", "商品B"]])
        with pd.ExcelWriter(fp, engine="openpyxl") as writer:
            pd.concat([df_header, df_desc, df_data], ignore_index=True).to_excel(
                writer, index=False, header=False
            )
        chunks = rag_qa.chunk_xlsx(fp, header_row=1, data_start_row=3)
        assert len(chunks) == 2
        assert chunks[0].row_number == 3
        assert "商品A" in chunks[0].text


class TestResolveParentChunks:
    """§3.5 父块召回"""

    def test_collects_parent_chain(self, rag_qa, sample_md: Path):
        chunks = rag_qa.chunk_md(sample_md)
        metadata = {c.chunk_id: {
            "chunk_id": c.chunk_id,
            "parent_chunk_id": c.parent_chunk_id,
            "text": c.text,
            "source_file": c.source_file,
        } for c in chunks}
        glue = next(c for c in chunks if c.heading_path and "胶带胶水" in c.heading_path)
        parents = rag_qa.resolve_parent_chunks([glue.chunk_id], metadata)
        assert len(parents) >= 1
        parent_chunk = next(c for c in chunks if c.chunk_id == parents[0])
        assert "文具办公" in (parent_chunk.heading_path or "")

    def test_parent_not_duplicated_if_already_hit(self, rag_qa):
        metadata = {
            "child": {"parent_chunk_id": "parent"},
            "parent": {"parent_chunk_id": None},
        }
        assert rag_qa.resolve_parent_chunks(["child", "parent"], metadata) == []


class TestBuildStoresSummary:
    """§3.6 stores.pkl 汇总"""

    def test_single_store_count(self, rag_qa, sample_csv: Path):
        chunks = rag_qa.chunk_csv(sample_csv)
        summary = rag_qa.build_stores_summary(chunks)
        assert len(summary) == 1
        assert summary[0]["store_id"] == "29800447"
        assert summary[0]["chunk_count"] == len(chunks)


class TestInjectStoreMetadata:
    """§3.6 门店前缀注入"""

    def test_prefix_prepended(self, rag_qa, store_config):
        chunk = rag_qa.ChunkRecord(
            chunk_id="x",
            source_file="f.csv",
            file_type="csv",
            row_number=2,
            heading_path=None,
            data_category="商品",
            date_range="",
            text="body",
            file_mtime=1.0,
        )
        rag_qa.inject_store_metadata(chunk, store_config)
        assert chunk.text.startswith("[门店]")
        assert chunk.store_id == "29800447"
