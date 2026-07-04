# -*- coding: utf-8 -*-
"""RAG 集成测试公共断言与 metadata 过滤 helper"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any


def match_all(text: str, patterns: list[str]) -> bool:
    return all(p in text for p in patterns)


def match_any(text: str, patterns: list[str]) -> bool:
    return any(p in text for p in patterns)


def assert_search_case(results: list[Any], case: dict[str, Any]) -> None:
    """校验 search 结果是否满足切片准确性期望"""
    q = case["question"]
    direct = [r for r in results if not r.is_parent_context]
    assert direct, f"[{case['id']}] 无直接命中切片: {q}"

    all_hits = results
    sources = [r.source_file for r in all_hits]
    texts = [r.text for r in all_hits]
    direct_texts = [r.text for r in direct]
    headings = [(r.heading_path or "") + r.text for r in all_hits]

    if patterns := case.get("source_file_contains_any"):
        assert any(match_any(s, patterns) for s in sources), (
            f"[{case['id']}] source_file 未命中任一 {patterns}，实际: {sources[:3]}"
        )

    if patterns := case.get("source_file_contains"):
        assert any(match_all(s, patterns) for s in sources), (
            f"[{case['id']}] source_file 未同时命中 {patterns}，实际: {sources[:3]}"
        )

    if patterns := case.get("date_range_contains"):
        date_ranges = [r.date_range for r in all_hits]
        assert any(match_all(d, patterns) for d in date_ranges), (
            f"[{case['id']}] date_range 未同时命中 {patterns}，实际: {date_ranges[:3]}"
        )

    if patterns := case.get("heading_contains"):
        assert any(match_any(h, patterns) for h in headings), (
            f"[{case['id']}] heading/text 未含 {patterns}"
        )

    if patterns := case.get("text_contains"):
        assert any(match_all(t, patterns) for t in texts), (
            f"[{case['id']}] text 未同时含 {patterns}"
        )

    if patterns := case.get("text_must_not_contain"):
        for t in direct_texts:
            assert not match_any(t, patterns), (
                f"[{case['id']}] 直接命中 text 不应含 {patterns}"
            )

    if case.get("require_parent"):
        assert any(r.is_parent_context for r in results), (
            f"[{case['id']}] 未召回 MD 父块"
        )


def filter_metadata_by_token(metadata: dict[str, Any], token: str) -> list[dict[str, Any]]:
    """按 source_file 或 date_range 含 token 过滤 metadata 记录"""
    records: list[dict[str, Any]] = []
    for rec in metadata.values():
        sf = rec.get("source_file", "")
        dr = rec.get("date_range", "")
        if token in sf or token in dr:
            records.append(rec)
    return records


def count_chunks_by_source_patterns(
    metadata: dict[str, Any],
    patterns_list: list[list[str]],
) -> dict[tuple[str, ...], int]:
    """统计每个路径模式组合命中的 chunk 数（按 source_file 去重后按文件计数）"""
    files_by_pattern: dict[tuple[str, ...], set[str]] = defaultdict(set)
    chunk_count_by_pattern: dict[tuple[str, ...], int] = defaultdict(int)

    for rec in metadata.values():
        sf = rec.get("source_file", "")
        for patterns in patterns_list:
            key = tuple(patterns)
            if match_all(sf, patterns):
                files_by_pattern[key].add(sf)
                chunk_count_by_pattern[key] += 1

    return dict(chunk_count_by_pattern)


def assert_no_duplicate_chunk_ids(page_info: list[dict[str, Any]]) -> None:
    chunk_ids = [p["chunk_id"] for p in page_info]
    dup = {k: v for k, v in Counter(chunk_ids).items() if v > 1}
    assert not dup, f"存在重复 chunk_id: {list(dup.items())[:5]}"


def assert_no_duplicate_text_in_files(
    metadata: dict[str, Any],
    *,
    source_substr: str,
) -> None:
    """同一 source_file 内不应存在完全相同 text 的 chunk"""
    texts_by_file: dict[str, set[str]] = defaultdict(set)
    for rec in metadata.values():
        sf = rec.get("source_file", "")
        if source_substr not in sf:
            continue
        text = rec.get("text", "")
        assert text not in texts_by_file[sf], f"文件 {sf} 存在重复 text chunk"
        texts_by_file[sf].add(text)
