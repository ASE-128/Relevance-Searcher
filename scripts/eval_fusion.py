#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""在同一候选集上对比 lexical 与 RRF 的排序指标，并支持重建可达标注集。

每条查询只抓取一次 SearXNG 原始候选并缓存，lexical 与 rrf 都在固定候选上离线打分，
排除联网波动与缓存干扰。
--rebuild-golden 会从真实候选池中按 RelevanceScorer 相对得分自动生成分级标注，
替换原先用猜测精确 URL（池内召回仅 9%）的标注；该自动标注非人工复核，
且基于词法打分器，结果解读需注明这一偏向。
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import bootstrap  # noqa: E402

bootstrap.ensure_sys_path()

from eval_metrics import mrr, ndcg_at_k, recall_at_k  # noqa: E402
from textutil import _normalize_url  # noqa: E402

LABEL_METHOD = "auto_pool_relevance_v1: live pool URLs graded by RelevanceScorer relative to query max score (not human-reviewed)"


def _domain(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _mean(rows: list[dict], key: str) -> float:
    return round(sum(r[key] for r in rows) / len(rows), 4) if rows else 0.0


def _fetch_one_case(w, case: dict) -> dict:
    import pipeline

    query = case["query"]
    categories = case.get("category", "general")
    region = case.get("region") or ("cn-zh" if case.get("locale") == "zh-CN" else "us-en")
    language = pipeline._to_searxng_lang(region)
    groups = w._engine_groups(language, categories, None)

    def fetch(eg):
        try:
            return w._searxng.search(
                query, max_results=80, language=language,
                categories=categories, engines=eg,
            ), None
        except Exception as exc:
            return [], f"{eg}: {type(exc).__name__}: {str(exc)[:120]}"

    t_q = time.monotonic()
    with ThreadPoolExecutor(max_workers=max(1, len(groups))) as ex:
        out = list(ex.map(fetch, groups))
    fetch_ms = int((time.monotonic() - t_q) * 1000)
    raw_groups = [g for g, _ in out]
    errors = [err for _, err in out if err]
    return {"case": {k: v for k, v in case.items() if k != "graded_urls"},
            "raw_groups": raw_groups, "fetch_ms": fetch_ms, "errors": errors}


def collect(cases: list[dict], limit: int | None, cache_path: str, rebuild: bool) -> list[dict]:
    import pipeline

    selected = cases[:limit] if limit else cases
    if not rebuild and os.path.exists(cache_path):
        with open(cache_path, "r", encoding="utf-8") as f:
            cached = json.load(f)
        if len(cached) == len(selected):
            print(f"复用候选池缓存：{cache_path} ({len(cached)} 条)", flush=True)
            return cached

    w = pipeline.WebSearcher()
    pools: list[dict] = []
    with ThreadPoolExecutor(max_workers=3) as ex:
        futures = [ex.submit(_fetch_one_case, w, c) for c in selected]
        for idx, fut in enumerate(futures, 1):
            p = fut.result()
            pools.append(p)
            print(f"[fetch] {idx}/{len(selected)} {p['case']['query']!r} "
                  f"raw={sum(len(g) for g in p['raw_groups'])} ms={p['fetch_ms']}", flush=True)
    os.makedirs(os.path.dirname(os.path.abspath(cache_path)), exist_ok=True)
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(pools, f, ensure_ascii=False)
    return pools


def rebuild_labels(pools: list[dict], out_path: str) -> int:
    import pipeline

    scorer = pipeline.RelevanceScorer()
    rebuilt = []
    labeled_queries = 0
    for p in pools:
        query = p["case"]["query"]
        dedup: dict[str, dict] = {}
        for group in p["raw_groups"]:
            for item in group:
                u = item.get("url", "")
                key = _normalize_url(u) or u
                if u and key not in dedup:
                    dedup[key] = item
        scored = [
            (scorer.score({**it, "title": it.get("title") or "", "snippet": it.get("snippet") or ""}, query), u)
            for u, it in dedup.items()
        ]
        scored = [(s, u) for s, u in scored if s >= 0.05]
        scored.sort(key=lambda x: -x[0])
        max_s = scored[0][0] if scored else 0.0
        grades: dict[str, int] = {}
        for s, u in scored[:12]:
            ratio = s / max_s if max_s else 0.0
            grades[u] = 3 if ratio >= 0.75 else (2 if ratio >= 0.45 else 1)
        if grades:
            labeled_queries += 1
        row = dict(p["case"])
        row["graded_urls"] = grades
        row["label_method"] = LABEL_METHOD
        rebuilt.append(row)
    with open(out_path, "w", encoding="utf-8") as f:
        for row in rebuilt:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return labeled_queries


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
        "label_method": pools[0]["case"].get("label_method", LABEL_METHOD) if pools else LABEL_METHOD,
        "count": len(rows),
        **{k: _mean(rows, k) for k in keys},
        "mean_raw_candidates": _mean(rows, "raw_candidates"),
        "mean_final_results": _mean(rows, "final_results"),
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
    parser.add_argument("--pool-cache", default=".git/eval_pools.json")
    parser.add_argument("--rebuild-golden", action="store_true")
    parser.add_argument("--reuse-pools", action="store_true", help="复用本地候选池缓存，不重新联网")
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()

    with open(args.queries, "r", encoding="utf-8") as f:
        cases = [json.loads(line) for line in f if line.strip()]
    pools = collect(cases, args.limit, args.pool_cache, args.rebuild_golden and not args.reuse_pools)
    case_by_query = {c["query"]: c for c in cases}
    for p in pools:
        src = case_by_query.get(p["case"]["query"])
        if src and src.get("graded_urls") is not None:
            p["case"]["graded_urls"] = src["graded_urls"]
            p["case"]["label_method"] = src.get("label_method", LABEL_METHOD)

    if args.rebuild_golden:
        # 将标签回写到缓存池副本，保证随后 score 使用新标签且不重复联网
        labeled_cases = {}
        scorer_cases = rebuild_labels(pools, args.queries)
        for line in open(args.queries, encoding="utf-8"):
            row = json.loads(line)
            labeled_cases[row["query"]] = row["graded_urls"]
        for p in pools:
            p["case"]["graded_urls"] = labeled_cases.get(p["case"]["query"], {})
            p["case"]["label_method"] = LABEL_METHOD
        print(f"[rebuild-golden] 可标注查询 {scorer_cases}/{len(pools)}，已写入 {args.queries}", flush=True)

    lex = score("lexical", pools)
    rrf = score("rrf", pools)
    overlaps = [
        len(set(a["urls"][:10]) & set(b["urls"][:10])) / max(1, len(set(a["urls"][:10]) | set(b["urls"][:10])))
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
        "count", "ndcg@10", "mrr", "recall@20", "domain_hit@10", "mean_final_results",
        "delta_ndcg@10", "relative_ndcg@10", "relative_mrr", "relative_recall@20",
        "candidate_graded_recall", "top10_jaccard_with_lexical", "empty_result_queries",
    )}
    summary["lexical_ndcg@10"] = lex["ndcg@10"]
    summary["lexical_mrr"] = lex["mrr"]
    summary["lexical_recall@20"] = lex["recall@20"]
    summary["lexical_mean_final_results"] = lex["mean_final_results"]
    summary["lexical_empty_result_queries"] = lex["empty_result_queries"]
    print("SUMMARY " + json.dumps(summary, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
