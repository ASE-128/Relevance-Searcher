#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""P0 新增单测：缓存、抓取守卫、元数据、并发、域名覆盖、分页。"""

import os
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, "_vendored"))
for _sub in ("win32", "win32\\lib", "pythonwin"):
    _p = os.path.join(BASE, "_vendored", _sub)
    if os.path.isdir(_p):
        sys.path.insert(0, _p)

import cache
import fetchguard
import filters
import pipeline
import searxng_client
import webpage


class CacheTests(unittest.TestCase):
    def test_set_get_and_expiry(self):
        c = cache.TTLCache(maxsize=2, ttl=0.02)
        c.set("a", 1)
        self.assertEqual(c.get("a"), 1)
        time.sleep(0.05)
        self.assertIsNone(c.get("a"))

    def test_lru_eviction(self):
        c = cache.TTLCache(maxsize=2, ttl=60)
        c.set("a", 1)
        c.set("b", 2)
        c.get("a")
        c.set("c", 3)
        self.assertEqual(c.get("a"), 1)
        self.assertIsNone(c.get("b"))
        self.assertEqual(c.get("c"), 3)


class FetchGuardTests(unittest.TestCase):
    def test_rejects_private_and_loopback(self):
        for url in (
            "http://127.0.0.1/",
            "http://10.0.0.1/",
            "http://169.254.169.254/latest/meta-data",
            "http://[::1]/",
            "file:///etc/passwd",
        ):
            with self.subTest(url=url):
                with self.assertRaises(fetchguard.FetchBlocked):
                    fetchguard.validate_public_url(url)

    def test_rejects_hostname_resolving_private(self):
        fake = [(2, 1, 6, "", ("10.0.0.5", 443))]
        with patch("fetchguard.socket.getaddrinfo", return_value=fake):
            with self.assertRaises(fetchguard.FetchBlocked):
                fetchguard.validate_public_url("https://evil.example/")

    def test_accepts_public_ip(self):
        fake = [(2, 1, 6, "", ("93.184.216.34", 443))]
        with patch("fetchguard.socket.getaddrinfo", return_value=fake):
            self.assertEqual(
                fetchguard.validate_public_url("https://example.com/x"),
                "https://example.com/x",
            )

    def test_guarded_get_blocks_before_network(self):
        result = fetchguard.guarded_get("http://127.0.0.1:8888/")
        self.assertFalse(result.ok)
        self.assertIn("127.0.0.1", result.error)


class ClientMetadataTests(unittest.TestCase):
    def test_maps_engine_rank_and_published(self):
        client = searxng_client.SearXNGClient()
        resp = Mock()
        resp.raise_for_status = Mock()
        resp.json.return_value = {
            "results": [
                {
                    "title": "t",
                    "url": "https://e.com/a",
                    "content": "c",
                    "engines": ["bing"],
                    "publishedDate": "2026-11-20",
                },
                {
                    "title": "t2",
                    "url": "https://e.com/b",
                    "content": "c2",
                    "engine": "pubmed",
                },
            ]
        }
        with patch.object(client._client, "get", return_value=resp):
            out = client.search("q", max_results=5)
        self.assertEqual(out[0]["engine"], "bing")
        self.assertEqual(out[0]["engine_rank"], 0)
        self.assertEqual(out[0]["published_at"], "2026-11-20")
        self.assertEqual(out[1]["engine"], "pubmed")
        self.assertEqual(out[1]["engine_rank"], 1)

    def test_error_is_not_silent(self):
        client = searxng_client.SearXNGClient()
        with patch.object(client._client, "get", side_effect=RuntimeError("boom")):
            with self.assertRaises(searxng_client.SearXNGError):
                client.search("q")

    def test_validate_engine_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "settings.yml")
            with open(path, "w", encoding="utf-8") as f:
                f.write("engines:\n  - name: crossref\n  - name: bing\n")
            self.assertEqual(
                searxng_client.validate_engine_names(["crossref", "nope"], path),
                ["nope"],
            )


class PipelineP0Tests(unittest.TestCase):
    def _hit(self):
        return {
            "title": "OpenAI DevDay 2026 releases 21 updates",
            "url": "https://example.com/ai",
            "snippet": "OpenAI DevDay 2026 releases 21 updates powered by GPT-6 Astra",
        }

    def test_science_engines_are_real(self):
        w = pipeline.WebSearcher()
        groups = w._engine_groups("zh-CN", "science", None)
        self.assertEqual(groups[0], pipeline.SCIENCE_ENGINES)
        self.assertNotIn("openalex", groups[0])
        self.assertNotIn("unpaywall", groups[0])

    def test_second_search_hits_cache(self):
        w = pipeline.WebSearcher()
        w._cache.clear()
        w._searxng.search = Mock(return_value=[self._hit()])
        first = w.search_outcome("OpenAI DevDay 2026 releases", max_results=5)
        second = w.search_outcome("OpenAI DevDay 2026 releases", max_results=5)
        self.assertTrue(first.results)
        self.assertTrue(second.cache_hit)
        self.assertEqual(w._searxng.search.call_count, 2)

    def test_multi_is_parallel(self):
        class Slow(pipeline.WebSearcher):
            def search_outcome(self, q, **kwargs):
                time.sleep(0.3)
                return pipeline.SearchOutcome(
                    results=[{"title": q, "url": "https://e.com/" + q}]
                )

        slow = Slow()
        started = time.monotonic()
        outcomes = slow.search_multi_outcomes(["a", "b", "c"], max_results=1)
        elapsed = time.monotonic() - started
        self.assertEqual(len(outcomes), 3)
        self.assertLess(elapsed, 0.7)

    def test_different_params_do_not_share_cache(self):
        w = pipeline.WebSearcher()
        w._cache.clear()
        w._searxng.search = Mock(return_value=[self._hit()])
        w.search_outcome("OpenAI DevDay 2026 releases", max_results=5)
        w.search_outcome("OpenAI DevDay 2026 releases", max_results=6)
        self.assertEqual(w._searxng.search.call_count, 4)


class DomainOverrideTests(unittest.TestCase):
    def test_allow_overrides_blacklist(self):
        out = filters.DomainBlacklist().filter(
            [{"url": "https://www.3dmgame.com/a"}, {"url": "https://github.com/b"}],
            allow_domains=["3dmgame.com"],
        )
        self.assertEqual(len(out), 2)

    def test_deny_removes(self):
        out = filters.DomainBlacklist().filter(
            [{"url": "https://github.com/a"}, {"url": "https://example.com/b"}],
            deny_domains=["github.com"],
        )
        self.assertEqual(len(out), 1)


class WebpagePagingTests(unittest.TestCase):
    def test_start_index_matches_slice(self):
        html = (
            "<html><head><title>t</title></head><body>"
            "<p>0123456789abcdefghij</p></body></html>"
        )
        full = webpage.extract_text(html, "https://e.com", 4000)
        part = webpage.extract_text(html, "https://e.com", 4000, start_index=10)
        self.assertEqual(part, full[10:])


if __name__ == "__main__":
    unittest.main(verbosity=2)
