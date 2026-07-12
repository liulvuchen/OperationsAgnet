# -*- coding: utf-8 -*-
"""RAG 检索 Hit Rate / MRR 评测 CLI（spec/rag_qa.md §16.7）"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
RAG_QA_PATH = PROJECT_ROOT / "data" / "rag" / "rag_qa.py"
TESTS_DIR = PROJECT_ROOT / "tests"


def _load_rag_qa():
    spec = importlib.util.spec_from_file_location("rag_qa", RAG_QA_PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载模块: {RAG_QA_PATH}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["rag_qa"] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_eval_deps():
    if str(TESTS_DIR) not in sys.path:
        sys.path.insert(0, str(TESTS_DIR))
    from rag_integration_helpers import EvalReport, run_retrieval_eval
    from rag_qa_integration_cases import INTEGRATION_SEARCH_CASES

    return run_retrieval_eval, INTEGRATION_SEARCH_CASES, EvalReport


def _index_exists(rag_qa) -> bool:
    return rag_qa._faiss_paths()["index"].exists()


def print_eval_report(report: EvalReport, *, verbose: bool = False) -> None:
    """格式化打印评测报告"""
    print("=== RAG 检索评测 ===")
    print(f"模式:         {report.mode}")
    print(f"用例数:       {report.total}")
    print(f"Hit Rate:     {report.hits}/{report.total} = {report.hit_rate:.4f} ({report.hit_rate * 100:.1f}%)")
    print(f"MRR:          {report.mrr:.4f}")

    if verbose:
        print("\n逐条明细:")
        for item in report.cases:
            status = "HIT" if item.hit else "MISS"
            seed_tag = " [seed]" if item.seed else ""
            print(
                f"  {item.case_id:8s}{seed_tag}  top_k={item.top_k:2d}  "
                f"{status:4s}  RR={item.reciprocal_rank:.4f}  {item.question}"
            )

        misses = [c.case_id for c in report.cases if not c.hit]
        if misses:
            print(f"\n未命中: {', '.join(misses)}")


def run_eval(
    *,
    uniform_top_k: int | None = None,
    store_id: str | None = None,
    use_rerank: bool = True,
    use_bm25: bool = True,
) -> EvalReport:
    """执行 24 条集成用例检索评测"""
    rag_qa = _load_rag_qa()
    run_retrieval_eval, cases, _ = _load_eval_deps()

    if not _index_exists(rag_qa):
        raise FileNotFoundError(
            "索引未构建，请先执行: python data/rag/rag_qa.py build --stages"
        )

    rag_qa.warmup_models(include_rerank=use_rerank)
    rag_qa._persistence_cache = None

    def search_fn(question: str, *, top_k: int, retrieve_k: int) -> list[Any]:
        results, _ = rag_qa.search(
            question,
            top_k=top_k,
            retrieve_k=retrieve_k,
            store_id=store_id,
            use_rerank=use_rerank,
            use_bm25=use_bm25,
            return_trace=True,
        )
        return results

    return run_retrieval_eval(cases, search_fn, uniform_top_k=uniform_top_k)


def run_from_args(args: argparse.Namespace) -> int:
    """根据 argparse 命名空间执行评测"""
    report = run_eval(
        uniform_top_k=args.top_k,
        store_id=args.store_id,
        use_rerank=not args.no_rerank,
        use_bm25=not args.no_bm25,
    )

    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print_eval_report(report, verbose=args.verbose)

    return 0 if report.hits == report.total else 1


def run_cli(argv: list[str] | None = None) -> None:
    """独立 CLI 入口"""
    parser = argparse.ArgumentParser(description="RAG 检索 Hit Rate / MRR 评测")
    parser.add_argument(
        "--top-k",
        type=int,
        default=None,
        help="统一 top_k（默认按用例各自 top_k，与集成测试一致）",
    )
    parser.add_argument("--store-id", default=None, help="门店 ID 过滤")
    parser.add_argument("--no-rerank", action="store_true", help="跳过重排")
    parser.add_argument("--no-bm25", action="store_true", help="跳过 BM25")
    parser.add_argument("--verbose", "-v", action="store_true", help="打印逐条明细")
    parser.add_argument("--json", action="store_true", help="JSON 输出")
    args = parser.parse_args(argv)
    try:
        code = run_from_args(args)
    except FileNotFoundError as exc:
        print(exc, file=sys.stderr)
        code = 2
    raise SystemExit(code)


if __name__ == "__main__":
    run_cli()
