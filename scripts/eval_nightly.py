#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""夜间检索质量门禁：nDCG@10 相对基线回退与端到端 p95 延迟检查。

用法（真实 SearXNG）：
  python scripts/eval_nightly.py --baseline tests/eval/ci_baseline.json \
      --output nightly-report.json --max-p95-ms 15000

首次建立/有意更新基线（不会执行门禁比较）：
  python scripts/eval_nightly.py --write-baseline tests/eval/ci_baseline.json
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import math
import os
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import bootstrap  # noqa: F401,E402  先注入 _vendored 再导入第三方/业务模块
from eval_metrics import mrr, ndcg_at_k, recall_at_k  # noqa: E402
from scripts.eval_search import load_cases  # noqa: E402


def _mean(rows: list[dict], key: str) -> float:
    return round(sum(r[key] for r in rows) / len(rows), 4) if rows else 0.0


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return round(ordered[idx], 2)


def run_evaluation(cases: list[dict], search_fn=None, concurrency: int = 1) -> dict:
    """对 golden set 跑生产检索并计算质量/延迟指标；search_fn(case) 可注入用于离线测试。"""
    if search_fn is None:
        from pipeline import searcher

        def search_fn(case):  # noqa: E731
            region = case.get("region") or ("cn-zh" if case.get("locale") == "zh-CN" else "us-en")
            return searcher.search_sync(
                case["query"],
                max_results=20,
                region=region,
                categories=case.get("category", "general"),
            )

    def run_one(case):
        start = time.perf_counter()
        try:
            results = search_fn(case) or []
            error = ""
        except Exception as exc:
            results = []
            error = type(exc).__name__
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        ranked = [r.get("url", "") for r in results if isinstance(r, dict)]
        grades = case["graded_urls"]
        return {
            "query": case["query"],
            "ndcg@10": round(ndcg_at_k(ranked, grades, 10), 4),
            "mrr": round(mrr(ranked, grades), 4),
            "recall@20": round(recall_at_k(ranked, grades, 20), 4),
            "latency_ms": latency_ms,
            "result_count": len(ranked),
            "error": error,
        }

    if concurrency and concurrency > 1:
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            rows = list(pool.map(run_one, cases))
    else:
        rows = [run_one(c) for c in cases]

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(rows),
        "ndcg@10": _mean(rows, "ndcg@10"),
        "mrr": _mean(rows, "mrr"),
        "recall@20": _mean(rows, "recall@20"),
        "p95_latency_ms": _p95([r["latency_ms"] for r in rows]),
        "error_queries": sum(1 for r in rows if r["error"]),
        "rows": rows,
    }


def evaluate_gate(
    report: dict,
    baseline: dict,
    max_ndcg_drop: float = 0.05,
    max_p95_ms: float = 15000,
) -> dict:
    """返回 {ok, failures, ndcg_relative_delta}；不写文件、不联网。"""
    failures: list[str] = []
    cur_ndcg = float(report.get("ndcg@10", 0.0))
    base_ndcg = float(baseline.get("ndcg@10", 0.0))
    rel_delta = round((cur_ndcg - base_ndcg) / base_ndcg, 4) if base_ndcg > 0 else None

    if base_ndcg > 0 and rel_delta is not None and rel_delta < -abs(max_ndcg_drop) - 1e-9:
        failures.append(
            f"nDCG@10 相对下降 {abs(rel_delta):.2%}，超过阈值 {abs(max_ndcg_drop):.2%}"
        )

    if max_p95_ms and max_p95_ms > 0:
        p95 = report.get("p95_latency_ms")
        if p95 is None or not isinstance(p95, (int, float)):
            failures.append("报告缺少 p95_latency_ms，无法执行延迟门禁")
        elif float(p95) > max_p95_ms:
            failures.append(f"p95 延迟 {p95:.2f}ms 超过目标 {max_p95_ms:.2f}ms")

    return {
        "ok": not failures,
        "failures": failures,
        "ndcg_at_10": cur_ndcg,
        "baseline_ndcg_at_10": base_ndcg,
        "ndcg_relative_delta": rel_delta,
        "p95_latency_ms": report.get("p95_latency_ms"),
        "max_p95_ms": max_p95_ms,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--queries", default="tests/eval/golden_queries.jsonl")
    parser.add_argument("--baseline", default="tests/eval/ci_baseline.json")
    parser.add_argument("--output", help="完整评估报告输出路径")
    parser.add_argument("--max-ndcg-drop", type=float, default=float(os.environ.get("EVAL_MAX_NDCG_DROP", "0.05")))
    parser.add_argument("--max-p95-ms", type=float, default=float(os.environ.get("EVAL_MAX_P95_MS", "15000")))
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="计算并记录门禁结果到报告 JSON，但即使门禁不通过也返回退出码 0（用于定时任务防上游波动误报）",
    )
    parser.add_argument("--write-baseline", help="把本次摘要写入基线文件后退出（不做门禁）")
    args = parser.parse_args()

    cases = load_cases(args.queries)
    report = run_evaluation(cases, concurrency=args.concurrency)

    if args.write_baseline:
        summary = {k: v for k, v in report.items() if k != "rows"}
        summary["metric_note"] = "production searcher.search_sync; sequential latency unless noted"
        with open(args.write_baseline, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print(json.dumps({"baseline_written": args.write_baseline, **summary}, ensure_ascii=False))
        return 0

    with open(args.baseline, "r", encoding="utf-8") as f:
        baseline = json.load(f)
    gate = evaluate_gate(report, baseline, args.max_ndcg_drop, args.max_p95_ms)
    report["gate"] = gate

    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
            f.write("\n")

    print(json.dumps(gate, ensure_ascii=False, indent=2))
    for msg in gate["failures"]:
        tag = "WARN (report-only)" if args.report_only else "FAIL"
        print(f"[eval_gate] {tag}: {msg}", file=sys.stderr)
    if args.report_only:
        return 0
    return 0 if gate["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
