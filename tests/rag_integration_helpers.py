# -*- coding: utf-8 -*-
"""RAG 集成测试公共断言与 metadata 过滤 helper"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from typing import Any, Callable


def match_all(text: str, patterns: list[str]) -> bool:
    return all(p in text for p in patterns)


def match_any(text: str, patterns: list[str]) -> bool:
    return any(p in text for p in patterns)


def check_search_case(results: list[Any], case: dict[str, Any]) -> bool:
    """判断 search 结果是否满足切片准确性期望（与 assert_search_case 同规则）"""
    direct = [r for r in results if not r.is_parent_context]
    if not direct:
        return False

    all_hits = results
    sources = [r.source_file for r in all_hits]
    texts = [r.text for r in all_hits]
    direct_texts = [r.text for r in direct]
    headings = [(r.heading_path or "") + r.text for r in all_hits]

    if patterns := case.get("source_file_contains_any"):
        if not any(match_any(s, patterns) for s in sources):
            return False

    if patterns := case.get("source_file_contains"):
        if not any(match_all(s, patterns) for s in sources):
            return False

    if patterns := case.get("date_range_contains"):
        date_ranges = [r.date_range for r in all_hits]
        if not any(match_all(d, patterns) for d in date_ranges):
            return False

    if patterns := case.get("heading_contains"):
        if not any(match_any(h, patterns) for h in headings):
            return False

    if patterns := case.get("text_contains"):
        if not any(match_all(t, patterns) for t in texts):
            return False

    if patterns := case.get("text_must_not_contain"):
        for t in direct_texts:
            if match_any(t, patterns):
                return False

    if case.get("require_parent"):
        if not any(r.is_parent_context for r in results):
            return False

    return True


def assert_search_case(results: list[Any], case: dict[str, Any]) -> None:
    """校验 search 结果是否满足切片准确性期望"""
    q = case["question"]
    direct = [r for r in results if not r.is_parent_context]
    assert direct, f"[{case['id']}] 无直接命中切片: {q}"
    assert check_search_case(results, case), (
        f"[{case['id']}] 检索结果未满足切片准确性期望: {q}"
    )


def reciprocal_rank_for_case(results: list[Any], case: dict[str, Any]) -> float:
    """累积前缀 MRR：首个使全部断言满足的排名倒数，未命中为 0"""
    for rank in range(1, len(results) + 1):
        if check_search_case(results[:rank], case):
            return 1.0 / rank
    return 0.0


@dataclass
class EvalCaseResult:
    """单条检索评测结果"""

    case_id: str
    question: str
    top_k: int
    retrieve_k: int
    hit: bool
    reciprocal_rank: float
    seed: bool = False


@dataclass
class EvalReport:
    """检索评测汇总"""

    mode: str
    total: int
    hits: int
    hit_rate: float
    mrr: float
    cases: list[EvalCaseResult] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["hit_rate_pct"] = round(self.hit_rate * 100, 1)
        return payload


SearchFn = Callable[..., list[Any]]


def run_retrieval_eval(
    cases: list[dict[str, Any]],
    search_fn: SearchFn,
    *,
    uniform_top_k: int | None = None,
) -> EvalReport:
    """对用例列表执行检索评测，返回 Hit Rate 与 MRR"""
    case_results: list[EvalCaseResult] = []
    hits = 0
    rr_sum = 0.0

    for case in cases:
        top_k = uniform_top_k if uniform_top_k is not None else case.get("top_k", 5)
        retrieve_k = case.get("retrieve_k", 20)
        results = search_fn(
            case["question"],
            top_k=top_k,
            retrieve_k=retrieve_k,
        )
        hit = check_search_case(results, case)
        rr = reciprocal_rank_for_case(results, case)
        hits += int(hit)
        rr_sum += rr
        case_results.append(
            EvalCaseResult(
                case_id=case["id"],
                question=case["question"],
                top_k=top_k,
                retrieve_k=retrieve_k,
                hit=hit,
                reciprocal_rank=rr,
                seed=bool(case.get("seed")),
            )
        )

    total = len(cases)
    mode = f"uniform_top_k={uniform_top_k}" if uniform_top_k is not None else "per_case_top_k"
    return EvalReport(
        mode=mode,
        total=total,
        hits=hits,
        hit_rate=hits / total if total else 0.0,
        mrr=rr_sum / total if total else 0.0,
        cases=case_results,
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
