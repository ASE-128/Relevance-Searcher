"""Offline/evaluable search baseline runner."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from typing import Iterable

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, "_vendored"))

from pipeline import searcher


def dcg(relevances: Iterable[float]) -> float:
    return sum(rel / math.log2(index + 2) for index, rel in enumerate(relevances))


def ndcg_at_k(ranked_urls: list[str], graded_urls: dict[str, float], k: int = 10) -> float:
    actual = [graded_urls.get(url.lower().rstrip("/"), 0.0) for url in ranked_urls[:k]]
    ideal = sorted(graded_urls.values(), reverse=True)[:k]
    ideal_dcg = dcg(ideal)
    return dcg(actual) / ideal_dcg if ideal_dcg else 0.0


def mrr(ranked_urls: list[str], graded_urls: dict[str, float]) -> float:
    for rank, url in enumerate(ranked_urls, 1):
        if graded_urls.get(url.lower().rstrip("/"), 0.0) > 0:
            return 1.0 / rank
    return 0.0


def recall_at_k(ranked_urls: list[str], graded_urls: dict[str, float], k: int = 20) -> float:
    relevant = {url.lower().rstrip("/") for url, grade in graded_urls.items() if grade > 0}
    if not relevant:
        return 0.0
    returned = {url.lower().rstrip("/") for url in ranked_urls[:k]}
    return len(relevant & returned) / len(relevant)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--queries", default="tests/eval/golden_queries.jsonl")
    parser.add_argument("--baseline", default=None)
    args = parser.parse_args()
    query_path = args.queries if os.path.isabs(args.queries) else os.path.join(BASE, args.queries)
    cases = []
    with open(query_path, "r", encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                cases.append(json.loads(line))

    ndcg_values = []
    mrr_values = []
    recall_values = []
    for case in cases:
        results = searcher.search_sync(
            case["query"],
            max_results=20,
            region=case.get("locale", "cn-zh"),
            categories=case.get("category", "general"),
        )
        ranked = [result["url"] for result in results]
        grades = {
            url.lower().rstrip("/"): float(grade)
            for url, grade in case.get("graded_urls", {}).items()
        }
        ndcg_values.append(ndcg_at_k(ranked, grades))
        mrr_values.append(mrr(ranked, grades))
        recall_values.append(recall_at_k(ranked, grades))

    report = {
        "cases": len(cases),
        "nDCG@10": sum(ndcg_values) / len(ndcg_values) if ndcg_values else 0.0,
        "MRR": sum(mrr_values) / len(mrr_values) if mrr_values else 0.0,
        "Recall@20": sum(recall_values) / len(recall_values) if recall_values else 0.0,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
