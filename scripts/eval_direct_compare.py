#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""联网对比评测：SearXNG 模式 vs 直连 Provider 模式（不依赖 SearXNG 原型验证）。

为排除降级兜底与缓存干扰，两种模式都：
  - 使用各自独立的 WebSearcher 实例（空缓存）；
  - 关闭 ddgs yandex 兜底（w._ddgs = None）；
  - 只跑 search_sync（非流式默认路径）。

用法（仓库根目录）：
  python scripts/eval_direct_compare.py --concurrency 2 \
      --output dist/direct_vs_searxng_report.json
  # 快速冒烟：
  python scripts/eval_direct_compare.py --limit 6 --concurrency 2

注意：golden_queries.jsonl 的标注源自 SearXNG 候选池（auto_pool_relevance_v1），
直连链路独有的新相关 URL 不在标注集中不会被加分，解读 nDCG/Recall 时需考虑这一偏向；
domain_hit@10 衡量返回域名是否覆盖标注来源域，可辅助观察。
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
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
from scripts.eval_search import load_cases  # noqa: E402


def _domain(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def _pct(values: list[float], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(ratio * len(ordered)) - 1))
    return round(ordered[idx], 2)


def run_mode(mode: str, cases: list[dict], concurrency: int) -> dict:
    import pipeline

    w = pipeline.WebSearcher()
    w._ddgs = None  # 关闭兜底，单独评估主检索源

    # 包装后端 search 累加每条查询进入排序前的原始候选数（按 query 字符串归集，线程安全）
    from collections import Counter

    counter_lock = threading.Lock()
    raw_by_query: dict[str, int] = {}
    raw_by_engine: Counter = Counter()

    def _wrap_search(fn):
        def _inner(query, *args, **kwargs):
            rows = fn(query, *args, **kwargs)
            with counter_lock:
                raw_by_query[query] = raw_by_query.get(query, 0) + len(rows or [])
                for r in (rows or []):
                    raw_by_engine[str(r.get("engine") or "?")] += 1
            return rows
        return _inner

    w._searxng.search = _wrap_search(w._searxng.search)
    w._direct.search = _wrap_search(w._direct.search)

    def _run_one(pair: tuple[int, dict]) -> dict:
        idx, case = pair
        region = case.get("region") or ("cn-zh" if case.get("locale") == "zh-CN" else "us-en")
        categories = case.get("category", "general")
        t0 = time.perf_counter()
        try:
            outcome = w.search_outcome(
                case["query"], max_results=20, region=region, categories=categories,
            )
            results = outcome.results or []
            errors = list(outcome.errors or [])
        except Exception as exc:
            results = []
            errors = [f"{type(exc).__name__}: {exc}"]
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        with counter_lock:
            raw_n = raw_by_query.pop(case["query"], 0)

        ranked = [r.get("url", "") for r in results if isinstance(r, dict)]
        grades = case["graded_urls"]
        graded_domains = {_domain(u) for u, g in grades.items() if int(g) > 0}
        top_domains = [_domain(u) for u in ranked[:10]]
        return {
            "idx": idx,
            "query": case["query"],
            "category": categories,
            "ndcg@10": round(ndcg_at_k(ranked, grades, 10), 4),
            "mrr": round(mrr(ranked, grades), 4),
            "recall@20": round(recall_at_k(ranked, grades, 20), 4),
            "domain_hit@10": 1.0 if (set(top_domains) & graded_domains) else 0.0,
            "raw_candidates": raw_n,
            "result_count": len(ranked),
            "latency_ms": latency_ms,
            "errors": errors,
            "top_domains": top_domains[:5],
            "urls": ranked[:10],
        }

    # 整个模式只切一次全局 config.SEARCH_MODE，避免 worker 线程并发反复改写模块属性
    old_mode = config.SEARCH_MODE
    config.SEARCH_MODE = mode
    try:
        with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
            rows = list(pool.map(_run_one, list(enumerate(cases))))
    finally:
        config.SEARCH_MODE = old_mode

    rows.sort(key=lambda r: r["idx"])
    lat = [r["latency_ms"] for r in rows]
    summary = {
        "mode": mode,
        "count": len(rows),
        "ndcg@10": _mean([r["ndcg@10"] for r in rows]),
        "mrr": _mean([r["mrr"] for r in rows]),
        "recall@20": _mean([r["recall@20"] for r in rows]),
        "domain_hit@10": _mean([r["domain_hit@10"] for r in rows]),
        "mean_raw_candidates": _mean([r["raw_candidates"] for r in rows]),
        "raw_by_engine": dict(raw_by_engine.most_common()),
        "mean_final_results": _mean([r["result_count"] for r in rows]),
        "empty_result_queries": sum(1 for r in rows if r["result_count"] == 0),
        "queries_with_backend_errors": sum(1 for r in rows if r["errors"]),
        "mean_latency_ms": round(sum(lat) / len(lat), 2) if lat else 0.0,
        "p50_latency_ms": _pct(lat, 0.50),
        "p95_latency_ms": _pct(lat, 0.95),
        "rows": rows,
    }
    return summary


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--queries", default=os.path.join(BASE, "tests", "eval", "golden_queries.jsonl"))
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 条（0 表示全部）")
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--modes", default="searxng,direct", help="逗号分隔：searxng,direct")
    parser.add_argument("--output", help="完整报告 JSON 输出路径")
    args = parser.parse_args()

    cases = load_cases(args.queries)
    if args.limit and args.limit > 0:
        cases = cases[: args.limit]

    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    results: dict[str, dict] = {}
    for mode in modes:
        if mode not in ("searxng", "direct"):
            raise SystemExit(f"未知模式：{mode}")
        print(f"[compare] 开始模式 {mode}（{len(cases)} 条查询，concurrency={args.concurrency}）", flush=True)
        report = run_mode(mode, cases, args.concurrency)
        results[mode] = report
        brief = {k: v for k, v in report.items() if k != "rows"}
        print(json.dumps(brief, ensure_ascii=False, indent=2), flush=True)

    full = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "concurrency": args.concurrency,
        "count": len(cases),
        "note": "无 ddgs 兜底、无缓存干扰；golden 标注源自 SearXNG 池，对直连独有新 URL 存在低估偏向",
        "modes": results,
    }
    if args.output:
        out_path = os.path.abspath(args.output)
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(full, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print(f"[compare] 报告已写入 {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
