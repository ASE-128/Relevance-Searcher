#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""在同一候选集上对比 lexical 与 RRF（混合融合）的排序指标。

每条查询只抓取一次 SearXNG 原始候选并缓存到本地 JSON，随后 lexical 与 rrf
都在这份固定候选上离线打分，排除联网波动与缓存干扰。
输出官方指标（nDCG@10 / MRR / Recall@20）及辅助诊断指标：
- candidate_graded_recall：标注 URL 在原始候选池中的占比（精确 URL 得分的上限）
- domain_hit@10 / domain_p@10：按域名匹配的辅助命中率（非 AC 官方口径，仅作参考）
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import bootstrap  # noqa: E402

bootstrap.ensure_sys_path()

from eval_metrics import mrr, ndcg_at_k, recall_at_k  # noqa: E402
from textutil import _normalize_url  # noqa: E402
from urllib.parse import urlparse  # noqa: E402


def _domain(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _mean(rows: list[dict], key: str) -> float:
    return round(sum(r[key] for r in rows) / len(rows), 4) if rows else 0.0


def collect(cases: list[dict], limit: int | None, cache_path: str) -> list[dict]:
    import pipeline

    if os.path.exists(cache_path):
        with open(cache_path, "r", encoding="utf-8") as f:
            cached = json.load(f)
        if len(cached) == (limit or len(cases)):
            print(f"复用已缓存候选池：{cache_path} ({len(cached)} 条)", flush=True)
            return cached

    w = pipeline.WebSearcher()
    selected = cases[:limit] if limit else cases
    pools = []
    for idx, case in enumerate(selected, 1):
        query = case["query"]
        categories = case.get("category", "general")
        region = case.get("region") or ("cn-zh" if case.get("locale") == "zh-CN" else "us-en")
        language = pipeline._to_searxng_lang(region)
        raw_groups: list[list[dict]] = []
        errors: list[str] = []
        t_q = time.monotonic()
        for eg in w._engine_groups(language, categories, None):
            try:
                raw = w._searxng.search(
                    query, max_results=80, language=language,
                    categories=categories, engines=eg,
                )
                raw_groups.append(raw)
            except Exception as exc:
                errors.append(f"{eg}: {type(exc).__name__}: {str(exc)[:120]}")
        fetch_ms = int((time.monotonic() - t_q) * 1000)
        pools.append({"case": case, "raw_groups": raw_groups, "fetch_ms": fetch_ms, "errors": errors})
        print(f"[fetch] {idx}/{len(selected)} {query!r} raw={sum(len(g) for g in raw_groups)} ms={fetch_ms}", flush=True)

    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(pools, f, ensure_ascii=False)
    return pools


def score(fusion: str, pools: list[dict]) -> dict:
    import pipeline

    w = pipeline.WebSearcher()
    rows = []
    for p in pools:
        case = p["case"]
        query = case["query"]
        categories = case.get("category", "general")
        grades = case["graded_urls"]
        raw_groups = p["raw_groups"]
        ranked = w.rank_candidates(
            copy.deepcopy(raw_groups), query, max_results=20,
            categories=categories, fusion=fusion,
        )
        urls = [r.get("url", "") for r in ranked]
        all_raw_urls = [r.get("url", "") for g in raw_groups for r in g]
        norm_pool = {_normalize_url(u) or u.rstrip("/").lower() for u in all_raw_urls}
        graded_in_pool = sum(
            1 for u in grades
            if (_normalize_url(u) or u.rstrip("/").lower()) in norm_pool
        )
        good_domains = {_domain(u) for u, g in grades.items() if int(g) > 0}
        top10_domains = [_domain(u) for u in urls[:10]]
        domain_hits = sum(1 for d in top10_domains if d in good_domains)
        rows.append({
            "query": query,
            "category": categories,
            "ndcg@10": round(ndcg_at_k(urls, grades, 10), 4),
            "mrr": round(mrr(urls, grades), 4),
            "recall@20": round(recall_at_k(urls, grades, 20), 4),
            "candidate_graded_recall": round(graded_in_pool / len(grades), 4) if grades else 0.0,
            "domain_hit@10": round(1.0 if domain_hits else 0.0, 4),
            "domain_p@10": round(domain_hits / min(10, len(top10_domains)), 4) if top10_domains else 0.0,
            "raw_candidates": len(all_raw_urls),
            "final_results": len(urls),
            "fetch_ms": p["fetch_ms"],
            "errors": p["errors"],
            "urls": urls,
        })

    keys = ("ndcg@10", "mrr", "recall@20", "candidate_graded_recall", "domain_hit@10", "domain_p@10")
    latencies = sorted(r["fetch_ms"] for r in rows)
    p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0
    return {
        "fusion": fusion,
        "count": len(rows),
        **{k: _mean(rows, k) for k in keys},
        "mean_raw_candidates": _mean(rows, "raw_candidates"),
        "p95_fetch_ms": p95,
        "backend_error_groups": sum(len(r["errors"]) for r in rows),
        "empty_result_queries": sum(1 for r in rows if not r["final_results"]),
        "rows": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--queries", default="tests/eval/golden_queries.jsonl")
    parser.add_argument("--baseline", default="tests/eval/baseline.json")
    parser.add_argument("--rrf-output", default="tests/eval/rrf_report.json")
    parser.add_argument("--pool-cache", default=".test-tmp/eval_pools.json")
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()

    with open(args.queries, "r", encoding="utf-8") as f:
        cases = [json.loads(line) for line in f if line.strip()]
    pools = collect(cases, args.limit, args.pool_cache)

    lex = score("lexical", pools)
    rrf = score("rrf", pools)
    # 额外记录 top10 重合度，衡量 RRF 与词法排序差异幅度
    overlaps = [
        len(set(a["urls"][:10]) & set(b["urls"][:10])) / max(1, min(10, len(set(a["urls"][:10]) | set(b["urls"][:10]))))
        for a, b in zip(lex["rows"], rrf["rows"])
    ]
    overlap = round(sum(overlaps) / len(overlaps), 4) if overlaps else 0.0

    for key in ("ndcg@10", "mrr", "recall@20", "domain_hit@10", "domain_p@10"):
        before = float(lex.get(key, 0.0))
        after = float(rrf[key])
        rrf[f"delta_{key}"] = round(after - before, 4)
        rrf[f"relative_{key}"] = round((after - before) / before, 4) if before else None
    rrf["top10_jaccard_with_lexical"] = overlap

    with open(args.baseline, "w", encoding="utf-8") as f:
        json.dump(lex, f, ensure_ascii=False, indent=2)
    with open(args.rrf_output, "w", encoding="utf-8") as f:
        json.dump(rrf, f, ensure_ascii=False, indent=2)

    summary = {k: rrf[k] for k in (
        "count", "ndcg@10", "mrr", "recall@20", "domain_hit@10",
        "delta_ndcg@10", "relative_ndcg@10", "relative_mrr", "relative_recall@20",
        "candidate_graded_recall", "top10_jaccard_with_lexical", "empty_result_queries",
    )}
    summary["lexical_ndcg@10"] = lex["ndcg@10"]
    summary["lexical_mrr"] = lex["mrr"]
    summary["lexical_recall@20"] = lex["recall@20"]
    print("SUMMARY " + json.dumps(summary, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
