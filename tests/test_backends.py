"""backends.py 离线单测：协议、博查/Tavily 映射、默认关闭与缺 Key 回退。"""

from __future__ import annotations

import os
import sys
import unittest
from unittest.mock import patch

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import bootstrap  # noqa: E402

bootstrap.ensure_sys_path()

import backends  # noqa: E402


class FakeResponse:
    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        return None

    def json(self):
        return self._data


class FakeHttpClient:
    def __init__(self, payload):
        self.payload = payload
        self.last = None

    def post(self, url, headers=None, json=None):
        self.last = (url, headers, json)
        return FakeResponse(self.payload)


class BackendTests(unittest.TestCase):
    def test_bocha_mapping_and_auth(self):
        fake = FakeHttpClient({
            "code": 200,
            "data": {"webPages": {"value": [
                {"name": "标题", "url": "https://a.com/1", "snippet": "摘要", "datePublished": "2026-01-01"},
                {"name": "无URL"},
            ]}},
        })
        b = backends.BochaBackend(api_key="k", client=fake)
        self.assertTrue(isinstance(b, backends.SearchBackend))
        rows = b.search("q", max_results=5, time_range="7d")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["engine"], "bocha")
        self.assertEqual(rows[0]["published_at"], "2026-01-01")
        self.assertEqual(fake.last[1]["Authorization"], "Bearer k")
        self.assertEqual(fake.last[2]["freshness"], "oneWeek")

    def test_tavily_mapping(self):
        fake = FakeHttpClient({"results": [
            {"title": "T", "url": "https://t.com/1", "content": "body", "published_date": "2026-02-02"},
        ]})
        b = backends.TavilyBackend(api_key="tk", client=fake)
        rows = b.search("q", max_results=3)
        self.assertEqual(rows[0]["engine"], "tavily")
        self.assertEqual(rows[0]["snippet"], "body")
        self.assertEqual(fake.last[2]["api_key"], "tk")

    def test_unconfigured_by_default_and_skips_missing_key(self):
        with patch.object(backends.config, "SEARCH_BACKENDS", "searxng"):
            self.assertEqual(backends.enabled_commercial_backends(), [])
        with patch.object(backends.config, "SEARCH_BACKENDS", "searxng,bocha"), \
             patch.object(backends.config, "BOCHA_API_KEY", ""):
            self.assertEqual(backends.enabled_commercial_backends(), [])
        with patch.object(backends.config, "SEARCH_BACKENDS", "bocha"), \
             patch.object(backends.config, "BOCHA_API_KEY", "secret"):
            out = backends.enabled_commercial_backends()
            self.assertEqual([b.name for b in out], ["bocha"])

    def test_protocol_runtime_check(self):
        self.assertTrue(isinstance(backends.SearXNGBackend(), backends.SearchBackend))


if __name__ == "__main__":
    unittest.main()
