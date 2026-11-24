#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""离线/联网检索评估：nDCG@10、MRR、Recall@20，支持与基线 JSON 对比。"""

from __future__ import annotations

import argparse
import json
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, "_vendored"))
for _sub in ("win32", "win32\\lib", "pythonwin"):
    _p = os.path.join(BASE, "_vendored", _sub)
    if os.path.isdir(_p):
        sys.path.insert(0, _p)

from eval_metrics import mrr, ndcg_at_k, recall_at_k  # noqa: E402


def load_cases(path: str) -> list[dict]:
    cases = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            case = json.loads(line)
            case["graded_urls"] = {str(k): int(v) for k, v in case["graded_urls"].items()}
            cases.append(case)
    return cases


def evaluate(cases: list[dict], predictions: dict[str, list[str]] | None = None) -> dict:
    from pipeline import searcher  # 延迟导入，指标本身可离线使用

    rows = []
    for case in cases:
        query = case["query"]
        if predictions is not None:
            ranked = predictions.get(query, [])
        else:
            region = case.get("region") or ("cn-zh" if case.get("locale") == "zh-CN" else "us-en")
            results = searcher.search_sync(
                query,
                max_results=20,
                region=region,
                categories=case.get("category", "general"),
            )
            ranked = [r.get("url", "") for r in results]
        grades = case["graded_urls"]
        rows.append(
            {
                "query": query,
                "ndcg@10": round(ndcg_at_k(ranked, grades, 10), 4),
                "mrr": round(mrr(ranked, grades), 4),
                "recall@20": round(recall_at_k(ranked, grades, 20), 4),
            }
        )

    def mean(key: str) -> float:
        return round(sum(r[key] for r in rows) / len(rows), 4) if rows else 0.0

    return {
        "count": len(rows),
        "ndcg@10": mean("ndcg@10"),
        "mrr": mean("mrr"),
        "recall@20": mean("recall@20"),
        "rows": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--queries", default="tests/eval/golden_queries.jsonl")
    parser.add_argument("--predictions", help="JSON: {query: [url, ...]}，用于离线复算")
    parser.add_argument("--baseline", help="上次报告的 JSON 文件")
    parser.add_argument("--output", help="把本次报告写入该 JSON 文件")
    args = parser.parse_args()

    cases = load_cases(args.queries)
    predictions = None
    if args.predictions:
        with open(args.predictions, "r", encoding="utf-8") as f:
            predictions = json.load(f)

    report = evaluate(cases, predictions)
    if args.baseline:
        with open(args.baseline, "r", encoding="utf-8") as f:
            base = json.load(f)
        for key in ("ndcg@10", "mrr", "recall@20"):
            before = float(base.get(key, 0.0))
            after = float(report[key])
            report[f"delta_{key}"] = round(after - before, 4)
            report[f"relative_{key}"] = (
                round((after - before) / before, 4) if before else None
            )

    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
