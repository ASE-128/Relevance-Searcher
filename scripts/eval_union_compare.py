#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SearXNG 与直连模式的并集候选池去偏对比评测。

背景：tests/eval/golden_queries.jsonl 的 graded_urls 源自 SearXNG 候选池自动标注，
直接拿它评直连会低估直连独有的优质 URL。本脚本改为：
  1. 两个模式各抓一次原始候选（各自独立空缓存 WebSearcher，关闭 ddgs 兜底）并落盘缓存；
  2. 将两种模式候选取并集去重，用与 scripts/eval_fusion.py 完全相同的 RelevanceScorer
     自动分级规则打 3/2/1 标注（非人工复核，仍带词法打分偏向，但不再偏袒单一来源池）；
  3. 在共享标注集上同时评两种模式，并额外给出 candidate_graded_recall（候选池覆盖率）
     区分“上游没抓到”与“抓到了但下游排序没排上来”。

用法：
  python scripts/eval_union_compare.py --concurrency 2
  # 已有池子缓存后纯离线复算（秒级）：
  python scripts/eval_union_compare.py --reuse-pools --fusion rrf
"""

from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import json
import math
import os
import sys
import threading
import time
from urllib.parse import urlparse

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import bootstrap  # noqa: F401,E402
import config  # noqa: E402
from eval_metrics import mrr, ndcg_at_k, recall_at_k  # noqa: E402
from textutil import _normalize_url  # noqa: E402

UNION_LABEL_METHOD = (
    "union_pool_relevance_v1: graded from UNION of SearXNG + direct live candidate pools "
    "by RelevanceScorer relative to query max score (not human-reviewed; lexical scorer bias)"
)


def _domain(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _norm_key(url: str) -> str:
    return _normalize_url(url) or (url or "").strip().rstrip("/").lower()


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def _pct(values: list[float], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(ratio * len(ordered)) - 1))
    return round(ordered[idx], 2)


def _grade_union_items(raw_items: list[dict], query: str, scorer) -> dict[str, int]:
    dedup: dict[str, dict] = {}
    for item in raw_items:
        u = (item.get("url") or "").strip()
        if not u:
            continue
        key = _normalize_url(u) or u
        if key not in dedup:
            dedup[key] = item
    scored: list[tuple[float, str]] = []
    for key, it in dedup.items():
        u = it.get("url", "")
        s = scorer.score(
            {**it, "title": it.get("title") or "", "snippet": it.get("snippet") or ""}, query
        )
        if s >= 0.05:
            scored.append((float(s), u))
    scored.sort(key=lambda x: -x[0])
    max_s = scored[0][0] if scored else 0.0
    grades: dict[str, int] = {}
    for s, u in scored[:12]:
        ratio = s / max_s if max_s else 0.0
        grades[u] = 3 if ratio >= 0.75 else (2 if ratio >= 0.45 else 1)
    return grades


def build_union_golden(mode_pools: dict[str, list[dict]], cases: list[dict]) -> list[dict]:
    """从所有模式候选并集生成共享分级标注（纯离线，模式交换对称）。"""
    import pipeline

    scorer = pipeline.RelevanceScorer()
    indexed = {
        mode: {p["case"]["query"]: p for p in pools}
        for mode, pools in mode_pools.items()
    }
    out: list[dict] = []
    for case in cases:
        q = case["query"]
        merged: list[dict] = []
        for mode in sorted(mode_pools.keys()):
            p = indexed.get(mode, {}).get(q)
            if not p:
                continue
            for group in p.get("raw_groups", []):
                for item in group:
                    merged.append(item)
        row = {
            "query": q,
            "locale": case.get("locale") or ("zh-CN" if case.get("category") != "science" else "zh-CN"),
            "category": case.get("category", "general"),
            "graded_urls": _grade_union_items(merged, q, scorer),
            "label_method": UNION_LABEL_METHOD,
        }
        if case.get("region"):
            row["region"] = case["region"]
        out.append(row)
    return out


def score_pool(pools_for_mode: list[dict], golden_by_q: dict[str, dict], fusion: str = "rrf", w=None) -> dict:
    """在共享 golden 标注上对某模式缓存的候选组离线跑 rank_candidates 并计分（纯离线）。"""
    import pipeline

    if w is None:
        w = pipeline.WebSearcher()

    rows: list[dict] = []
    for p in pools_for_mode:
        q = p["case"]["query"]
        categories = p["case"].get("category", "general")
        raw_groups = copy.deepcopy(p.get("raw_groups", []))
        ranked = w.rank_candidates(
            raw_groups, q, max_results=20, categories=categories, fusion=fusion,
        ) or []
        urls = [r.get("url", "") for r in ranked]
        grades = (golden_by_q.get(q) or {}).get("graded_urls") or {}
        good_domains = {_domain(u) for u, g in grades.items() if int(g) > 0}
        top10_domains = [_domain(u) for u in urls[:10]]
        domain_hits = sum(1 for d in top10_domains if d in good_domains)

        norm_pool = {
            _norm_key(r.get("url", ""))
            for g in raw_groups for r in g
            if r.get("url")
        }
        graded_in_pool = sum(1 for u, g in grades.items() if int(g) > 0 and _norm_key(u) in norm_pool)
        graded_pos_count = sum(1 for g in grades.values() if int(g) > 0)

        rows.append({
            "query": q,
            "category": categories,
            "ndcg@10": round(ndcg_at_k(urls, grades, 10), 4),
            "mrr": round(mrr(urls, grades), 4),
            "recall@20": round(recall_at_k(urls, grades, 20), 4),
            "candidate_graded_recall": round(graded_in_pool / graded_pos_count, 4) if graded_pos_count else 1.0,
            "domain_hit@10": 1.0 if domain_hits > 0 else 0.0,
            "domain_p@10": round(domain_hits / min(10, len(top10_domains)), 4) if top10_domains else 0.0,
            "raw_candidates": sum(len(g) for g in raw_groups),
            "final_results": len(urls),
            "latency_ms": p.get("latency_ms", 0.0),
            "errors": p.get("errors", []),
            "urls": urls[:10],
        })

    metric_keys = (
        "ndcg@10", "mrr", "recall@20", "candidate_graded_recall", "domain_hit@10", "domain_p@10",
    )
    lat = [float(r["latency_ms"]) for r in rows]
    return {
        "fusion": fusion,
        "count": len(rows),
        **{k: _mean([r[k] for r in rows]) for k in metric_keys},
        "mean_raw_candidates": _mean([r["raw_candidates"] for r in rows]),
        "mean_final_results": _mean([r["final_results"] for r in rows]),
        "empty_result_queries": sum(1 for r in rows if r["final_results"] == 0),
        "mean_latency_ms": round(sum(lat) / len(lat), 2) if lat else 0.0,
        "p50_latency_ms": _pct(lat, 0.50),
        "p95_latency_ms": _pct(lat, 0.95),
        "rows": rows,
    }


def _index_by_query(pools: list[dict]) -> dict[str, dict]:
    return {p["case"]["query"]: p for p in pools}


def collect_mode_pools(mode: str, cases: list[dict], concurrency: int = 2) -> list[dict]:
    """联网抓取单个模式的原始候选组（每模式独立空缓存 WebSearcher，关闭 ddgs 兜底）。"""
    import pipeline

    w = pipeline.WebSearcher()
    w._ddgs = None
    capture_lock = threading.Lock()
    captured_raw: dict[str, list[list[dict]]] = {}

    orig_rank = w.rank_candidates

    def _capturing_rank(raw_groups, query, *args, **kwargs):
        # 非流式 search_outcome 每条查询仅调用一次 rank_candidates；记录传入的原始候选组
        with capture_lock:
            captured_raw[query] = copy.deepcopy(raw_groups)
        return orig_rank(raw_groups, query, *args, **kwargs)

    w.rank_candidates = _capturing_rank

    def _one(pair: tuple[int, dict]) -> dict:
        idx, case = pair
        query = case["query"]
        region = case.get("region") or ("cn-zh" if case.get("locale") == "zh-CN" else "us-en")
        categories = case.get("category", "general")
        t0 = time.perf_counter()
        try:
            outcome = w.search_outcome(query, max_results=20, region=region, categories=categories)
            errors = list(outcome.errors or [])
        except Exception as exc:
            errors = [f"{type(exc).__name__}: {str(exc)[:120]}"]
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        with capture_lock:
            raw_groups = captured_raw.pop(query, [])
        return {
            "idx": idx,
            "case": {"query": query, "locale": case.get("locale", ""), "category": categories},
            "raw_groups": raw_groups,
            "latency_ms": latency_ms,
            "errors": errors,
        }

    old_mode = config.SEARCH_MODE
    config.SEARCH_MODE = mode
    try:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
            out = list(pool.map(_one, list(enumerate(cases))))
    finally:
        config.SEARCH_MODE = old_mode
        try:
            from browser_fetcher import shutdown_browser_worker

            shutdown_browser_worker()
        except Exception:
            pass

    out.sort(key=lambda r: r["idx"])
    for r in out:
        r.pop("idx", None)
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--queries", default=os.path.join(BASE, "tests", "eval", "golden_queries.jsonl"))
    parser.add_argument("--pool-cache", default=os.path.join(BASE, "dist", "union_pools_cache.json"))
    parser.add_argument("--labels-out", default=os.path.join(BASE, "dist", "union_golden_auto.jsonl"))
    parser.add_argument("--output", default=os.path.join(BASE, "dist", "union_compare_report.json"))
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--modes", default="searxng,direct")
    parser.add_argument("--fusion", default="rrf", help="离线 rank_candidates 融合模式：rrf（默认）或 lexical")
    parser.add_argument("--reuse-pools", action="store_true", help="复用 --pool-cache 已有候选池，不联网抓取")
    args = parser.parse_args()

    with open(args.queries, encoding="utf-8") as f:
        cases = [json.loads(line) for line in f if line.strip()]
    if args.limit and args.limit > 0:
        cases = cases[: args.limit]

    mode_list = [m.strip() for m in args.modes.split(",") if m.strip()]
    mode_pools: dict[str, list[dict]] = {}
    cache_loaded = False
    if args.reuse_pools and os.path.isfile(args.pool_cache):
        with open(args.pool_cache, encoding="utf-8") as f:
            cached = json.load(f)
        mode_pools = cached.get("mode_pools") or {}
        cache_loaded = all(m in mode_pools for m in mode_list)

    if not cache_loaded:
        for mode in mode_list:
            if mode not in ("searxng", "direct"):
                raise SystemExit(f"未知模式：{mode}")
            print(f"[union-eval] 联网抓取模式 {mode} 候选池（{len(cases)} 条，concurrency={args.concurrency}）", flush=True)
            mode_pools[mode] = collect_mode_pools(mode, cases, concurrency=args.concurrency)
            print(f"[union-eval] {mode} 完成", flush=True)
        os.makedirs(os.path.dirname(os.path.abspath(args.pool_cache)), exist_ok=True)
        with open(args.pool_cache, "w", encoding="utf-8") as f:
            json.dump({"generated_at": datetime.now(timezone.utc).isoformat(), "mode_pools": mode_pools},
                      f, ensure_ascii=False)
    else:
        print(f"[union-eval] 复用缓存候选池：{args.pool_cache}（纯离线计分）", flush=True)

    golden = build_union_golden(mode_pools, cases)
    os.makedirs(os.path.dirname(os.path.abspath(args.labels_out)), exist_ok=True)
    with open(args.labels_out, "w", encoding="utf-8") as f:
        for row in golden:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    golden_by_q = {r["query"]: r for r in golden}
    results = {m: score_pool(mode_pools[m], golden_by_q, fusion=args.fusion) for m in mode_list}
    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "label_method": UNION_LABEL_METHOD,
        "labeled_queries_with_grades": sum(1 for r in golden if r["graded_urls"]),
        "count": len(cases),
        "fusion": args.fusion,
        "reused_pools": cache_loaded,
        "modes": {m: {k: v for k, v in r.items() if k != "rows"} for m, r in results.items()},
        "mode_details": results,
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
        f.write("\n")

    print(json.dumps(summary["modes"], ensure_ascii=False, indent=2), flush=True)
    print(f"[union-eval] 报告已写入 {args.output}；标注已写入 {args.labels_out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
