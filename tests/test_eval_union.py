"""scripts/eval_union_compare.py 的纯离线单测（不联网、不启动浏览器）。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import bootstrap  # noqa: F401,E402
from scripts import eval_union_compare as euc  # noqa: E402


def _item(title: str, url: str, snippet: str, engine: str) -> dict:
    return {
        "title": title, "url": url, "snippet": snippet, "engine": engine,
        "engine_rank": 0, "published_at": "", "score": None,
    }


class TestUnionEvalOffline(unittest.TestCase):
    def test_union_labels_symmetric_and_include_both_pools(self):
        q = "新能源汽车 固态电池"
        pools_a = [{
            "case": {"query": q, "category": "general"},
            "raw_groups": [[_item("新能源汽车固态电池最新突破", "https://sx.example.com/a", "新能源汽车与固态电池技术进展详解", "bing")]],
            "latency_ms": 100, "errors": [],
        }]
        pools_b = [{
            "case": {"query": q, "category": "general"},
            "raw_groups": [[_item("固态电池新能源汽车续航提升", "https://di.example.com/b", "固态电池装车新能源汽车续航里程", "baidu")]],
            "latency_ms": 200, "errors": [],
        }]
        g1 = euc.build_union_golden({"searxng": pools_a, "direct": pools_b},
                                    [{"query": q, "category": "general"}])
        g2 = euc.build_union_golden({"direct": pools_b, "searxng": pools_a},
                                    [{"query": q, "category": "general"}])
        urls = set(g1[0]["graded_urls"].keys())
        self.assertIn("https://sx.example.com/a", urls)
        self.assertIn("https://di.example.com/b", urls)
        self.assertEqual(g1[0]["graded_urls"], g2[0]["graded_urls"])
        self.assertIn("union", g1[0]["label_method"])

    def test_union_labels_empty_pools(self):
        q = "空结果查询xyz"
        pools = [{"case": {"query": q}, "raw_groups": [[]], "latency_ms": 0, "errors": []}]
        g = euc.build_union_golden({"searxng": pools, "direct": pools}, [{"query": q}])
        self.assertEqual(g[0]["graded_urls"], {})

    def test_score_pool_metrics_and_no_network(self):
        q = "量子计算 纠错"
        u1, u2 = "https://good.example.com/1", "https://other.example.com/2"
        pool = [{
            "case": {"query": q, "category": "general"},
            "raw_groups": [[
                _item("量子计算纠错研究", u2, "量子计算与纠错最新进展", "bing"),
                _item("量子计算纠错综述", u1, "量子计算量子纠错综述与突破", "baidu"),
            ]],
            "latency_ms": 1200, "errors": [],
        }]
        golden = {q: {"graded_urls": {u1: 3, u2: 2, "https://missing.example.com/3": 3}}}
        with mock.patch("searxng_client.SearXNGClient.search", side_effect=AssertionError("禁网")), \
             mock.patch("direct_providers.DirectSearchClient.search", side_effect=AssertionError("禁网")):
            rep = euc.score_pool(pool, golden, fusion="rrf")
        row = rep["rows"][0]
        self.assertAlmostEqual(row["candidate_graded_recall"], round(2 / 3, 4))
        self.assertGreater(row["mrr"], 0)
        self.assertEqual(rep["count"], 1)
        self.assertEqual(rep["mean_latency_ms"], 1200)

    def test_main_reuse_pools_writes_outputs_offline(self):
        q = "固态电池 量产"
        url = "https://union.example.com/x"
        p_a = [{"case": {"query": q, "locale": "zh-CN", "category": "general"},
                "raw_groups": [[_item("固态电池量产进展", url, "固态电池量产最新消息", "bing")]],
                "latency_ms": 500, "errors": []}]
        p_b = [{"case": {"query": q, "locale": "zh-CN", "category": "general"},
                "raw_groups": [[_item("固态电池量产分析", url + "?utm=1", "固态电池量产分析", "baidu")]],
                "latency_ms": 700, "errors": []}]
        with tempfile.TemporaryDirectory() as td:
            cache_p = os.path.join(td, "pools.json")
            labels_p = os.path.join(td, "labels.jsonl")
            out_p = os.path.join(td, "report.json")
            with open(cache_p, "w", encoding="utf-8") as f:
                json.dump({"mode_pools": {"searxng": p_a, "direct": p_b}}, f)
            argv = [
                "eval_union_compare.py", "--reuse-pools", "--queries", "tests/eval/golden_queries.jsonl",
                "--pool-cache", cache_p, "--labels-out", labels_p, "--output", out_p,
            ]
            # --queries 传真实文件避免找不到，但 --reuse-pools 不会用它联网
            with mock.patch.object(sys, "argv", argv):
                self.assertEqual(euc.main(), 0)
            with open(out_p, encoding="utf-8") as f:
                rep = json.load(f)
            self.assertTrue(rep["reused_pools"])
            self.assertIn("searxng", rep["mode_details"])
            self.assertIn("direct", rep["mode_details"])
            with open(labels_p, encoding="utf-8") as f:
                line = json.loads(f.readline())
            self.assertIn("graded_urls", line)


if __name__ == "__main__":
    unittest.main()
