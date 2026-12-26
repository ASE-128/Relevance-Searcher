"""crawler.py 离线单测：页数/深度上限、同域限制、相对链接解析与失败隔离。"""

from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import bootstrap  # noqa: E402

bootstrap.ensure_sys_path()

import crawler  # noqa: E402


class CrawlerTests(unittest.TestCase):
    def test_respects_max_pages_and_same_site(self):
        pages = {
            "https://example.com/": "# 首页\n[一](/a) [外链](https://other.com/x) [图](https://example.com/a.png)",
            "https://example.com/a": "# A\n[二](/b)",
            "https://example.com/b": "# B 正文",
        }

        def fake(url, mc, fmt):
            return pages.get(url, "# 页\n内容")

        out = crawler.crawl("https://example.com/", max_pages=2, max_depth=2, fetcher=fake)
        self.assertEqual(len(out), 2)
        urls = [r["url"] for r in out]
        self.assertTrue(all("other.com" not in u and not u.endswith(".png") for u in urls))

    def test_relative_links_and_failure_isolated(self):
        pages = {
            "https://example.com/start": "# S\n[坏](/bad) [好](https://sub.example.com/ok)",
            "https://example.com/bad": "",
            "https://sub.example.com/ok": "# 好页面\n正文内容",
        }

        def fake(url, mc, fmt):
            if url.startswith("https://example.com/bad"):
                return "抓取失败：timeout"
            return pages.get(url, "# 其他")

        out = crawler.crawl("https://example.com/start", max_pages=5, max_depth=1, fetcher=fake)
        self.assertEqual(len(out), 3)
        bad = [r for r in out if "bad" in r["url"]][0]
        self.assertTrue(bad["text"].startswith("抓取失败"))
        self.assertTrue(any("sub.example.com/ok" in r["url"] for r in out))

    def test_invalid_start_url(self):
        out = crawler.crawl("ftp://x", fetcher=lambda *a: "never")
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0]["text"].startswith("无效 URL"))



class ToolSurfaceTests(unittest.TestCase):
    def test_max_per_domain_normalization_and_crawl_tool(self):
        import tools
        self.assertEqual(tools.normalize_search_args(max_per_domain=None)["max_per_domain"], 2)
        self.assertEqual(tools.normalize_search_args(max_per_domain=99)["max_per_domain"], 5)
        self.assertEqual(tools.normalize_multi_args(max_per_domain=0)["max_per_domain"], 1)
        with mock.patch.object(
            tools.crawler, "crawl",
            return_value=[{"url": "https://e.com", "depth": 0, "text": "正文"}],
        ) as mocked:
            out = tools.crawl("https://e.com", max_pages=99, max_depth=9)
        self.assertIn("https://e.com", out)
        self.assertIn("共抓取 1 页", out)
        self.assertEqual(mocked.call_args.kwargs["max_pages"], 20)
        self.assertEqual(mocked.call_args.kwargs["max_depth"], 2)

    def test_max_per_domain_in_cache_key_and_diversify(self):
        import pipeline
        k1 = pipeline.WebSearcher._cache_key("q", 8, "cn-zh", "general", None, None, True, False, "relevance", None, None, 2)
        k2 = pipeline.WebSearcher._cache_key("q", 8, "cn-zh", "general", None, None, True, False, "relevance", None, None, 5)
        self.assertNotEqual(k1, k2)


if __name__ == "__main__":
    unittest.main()
