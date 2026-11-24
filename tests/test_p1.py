#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""P1 单测：RRF、多样性、Markdown、批量抓取、评估指标、观测性。"""

import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, "_vendored"))
for _sub in ("win32", "win32\\lib", "pythonwin"):
    _p = os.path.join(BASE, "_vendored", _sub)
    if os.path.isdir(_p):
        sys.path.insert(0, _p)

import eval_metrics
import fusion
import observability
import pipeline
import tools
import webpage


class FusionTests(unittest.TestCase):
    def test_same_url_accumulates_and_sorts(self):
        groups = [
            [
                {"title": "A", "url": "https://e.com/a"},
                {"title": "B", "url": "https://e.com/b"},
            ],
            [
                {"title": "B2", "url": "https://e.com/b?utm_source=x"},
                {"title": "C", "url": "https://e.com/c"},
            ],
        ]
        fused = fusion.rrf_fuse(groups, k=60)
        self.assertEqual([r["title"] for r in fused][0], "B2")
        self.assertGreater(fused[0]["rrf_score"], fused[1]["rrf_score"])
        self.assertEqual(len(fused), 3)

    def test_empty(self):
        self.assertEqual(fusion.rrf_fuse([]), [])
        self.assertEqual(fusion.rrf_fuse([[]]), [])

    def test_identity_query_not_merged(self):
        groups = [[
            {"title": "a", "url": "https://e.com/item?id=1"},
            {"title": "b", "url": "https://e.com/item?id=2"},
        ]]
        self.assertEqual(len(fusion.rrf_fuse(groups)), 2)


class DiversityTests(unittest.TestCase):
    def test_default_cap_two(self):
        rows = [{"url": f"https://same.com/{i}", "domain": "same.com"} for i in range(6)]
        rows += [{"url": "https://other.com/x", "domain": "other.com"}]
        kept = pipeline.WebSearcher._diversify(rows)
        self.assertEqual(sum(1 for r in kept if r["domain"] == "same.com"), 2)
        self.assertEqual(len(kept), 3)

    def test_cap_can_relax_to_five(self):
        rows = [{"url": f"https://same.com/{i}", "domain": "same.com"} for i in range(8)]
        kept = pipeline.WebSearcher._diversify(rows, max_per_domain=5)
        self.assertEqual(len(kept), 5)


class MarkdownTests(unittest.TestCase):
    def test_keeps_structure(self):
        html = """
        <html><head><title>Doc</title></head><body>
        <nav>menu</nav>
        <h1>Title</h1>
        <p>See <a href="https://e.com/x">link</a></p>
        <ul><li>one</li></ul>
        <table><tr><th>a</th><th>b</th></tr><tr><td>1</td><td>2</td></tr></table>
        <pre><code>x = 1</code></pre>
        </body></html>
        """
        md = webpage.extract_markdown(html, "https://e.com")
        self.assertIn("# Doc", md)
        self.assertIn("[link](https://e.com/x)", md)
        self.assertIn("* one", md)
        self.assertIn("| a | b |", md)
        self.assertIn("```", md)
        self.assertNotIn("menu", md)

    def test_truncates(self):
        md = webpage.extract_markdown("<p>" + "x" * 1000 + "</p>", "https://e.com", 500)
        self.assertLessEqual(len(md), 500 + len("…[截断]"))


class BatchFetchTests(unittest.TestCase):
    def test_one_failure_does_not_abort(self):
        def fake(url, *args, **kwargs):
            if "bad" in url:
                return "抓取失败：HTTP 404"
            return f"OK {url}"

        with patch("tools.webpage.fetch_page_text", side_effect=fake):
            out = tools.fetch_page(["https://good.example/a", "https://bad.example/b"])
        self.assertIn("## 抓取结果 1：https://good.example/a", out)
        self.assertIn("## 抓取结果 2：https://bad.example/b", out)
        self.assertIn("抓取失败：HTTP 404", out)

    def test_single_keeps_old_shape(self):
        with patch("tools.webpage.fetch_page_text", return_value="正文"):
            self.assertEqual(tools.fetch_page("https://e.com/a"), "正文")

    def test_format_and_start_index_passed(self):
        with patch("tools.webpage.fetch_page_text", return_value="MD") as mock:
            tools.fetch_page("https://e.com/a", 1000, 20, "markdown")
        mock.assert_called_once_with("https://e.com/a", 1000, 20, "markdown")


class PipelineFusionTests(unittest.TestCase):
    def test_results_have_rrf_and_blended_score(self):
        def hit(title, url):
            return {"title": title, "url": url, "snippet": "OpenAI DevDay 2026 releases updates"}

        w = pipeline.WebSearcher()
        w._cache.clear()
        w._searxng.search = Mock(
            side_effect=[
                [hit("OpenAI DevDay 2026 releases 21 updates", "https://example.com/a")],
                [hit("OpenAI DevDay 2026 releases 21 updates", "https://example.com/a")],
            ]
        )
        with patch("pipeline.config.SEARCH_FUSION", "rrf"):
            out = w.search_outcome("OpenAI DevDay 2026 releases", max_results=5)
        self.assertTrue(out.results)
        row = out.results[0]
        self.assertIn("rrf_score", row)
        self.assertIn("relevance_score", row)
        self.assertGreater(row["rrf_score"], 0)
        self.assertGreater(row["score"], 0)


class PipelineObservabilityTests(unittest.TestCase):
    def test_search_logs_backend_and_done_to_stderr(self):
        w = pipeline.WebSearcher()
        w._cache.clear()
        w._searxng.search = Mock(
            return_value=[
                {
                    "title": "OpenAI DevDay 2026 releases 21 updates",
                    "url": "https://example.com/a",
                    "snippet": "OpenAI DevDay 2026 releases updates",
                }
            ]
        )
        err = io.StringIO()
        with redirect_stderr(err):
            w.search_outcome("OpenAI DevDay 2026 releases", max_results=3)
        events = [json.loads(line)["event"] for line in err.getvalue().splitlines() if line]
        self.assertIn("backend_ok", events)
        self.assertIn("search_done", events)


class MetricsTests(unittest.TestCase):
    def setUp(self):
        self.grades = {"https://e.com/a": 3, "https://e.com/b": 2, "https://e.com/c": 0}

    def test_perfect_ranking(self):
        ranked = ["https://e.com/a", "https://e.com/b"]
        self.assertAlmostEqual(eval_metrics.ndcg_at_k(ranked, self.grades, 10), 1.0)
        self.assertAlmostEqual(eval_metrics.mrr(ranked, self.grades), 1.0)
        self.assertAlmostEqual(eval_metrics.recall_at_k(ranked, self.grades, 20), 1.0)

    def test_partial_ranking(self):
        ranked = ["https://e.com/c", "https://e.com/b", "https://e.com/a"]
        self.assertAlmostEqual(eval_metrics.mrr(ranked, self.grades), 0.5)
        self.assertGreater(eval_metrics.ndcg_at_k(ranked, self.grades, 10), 0)
        self.assertLess(eval_metrics.ndcg_at_k(ranked, self.grades, 10), 1)


class ObservabilityTests(unittest.TestCase):
    def test_json_to_stderr_and_hash_only(self):
        err = io.StringIO()
        out = io.StringIO()
        with redirect_stderr(err), redirect_stdout(out):
            observability.log_event(
                "backend_ok",
                query=observability.query_hash("secret query"),
                backend="bing",
            )
        self.assertEqual(out.getvalue(), "")
        payload = json.loads(err.getvalue().strip())
        self.assertEqual(payload["event"], "backend_ok")
        self.assertNotIn("secret query", err.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
