"""direct_providers 与 SEARCH_MODE=direct 管线接入的离线单测（全部 mock，不联网）。"""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import bootstrap  # noqa: F401,E402  注入 _vendored

import config  # noqa: E402
import direct_providers as dp  # noqa: E402
import pipeline  # noqa: E402
from browser_fetcher import CookieStore, parse_netscape_cookies  # noqa: E402


class IsolatedClientTestCase(unittest.TestCase):
    """隔离浏览器/本地 Cookie 磁盘状态：默认关闭浏览器兜底，Cookie 缓存放临时目录。"""

    def setUp(self):
        super().setUp()
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_dir.cleanup)
        p1 = mock.patch.object(config, "DIRECT_BROWSER_MODE", "off")
        p2 = mock.patch.object(config, "DIRECT_COOKIE_FILE", "")
        p3 = mock.patch.object(
            config, "DIRECT_COOKIE_CACHE", os.path.join(self._tmp_dir.name, "browser_cookies.json")
        )
        for p in (p1, p2, p3):
            p.start()
            self.addCleanup(p.stop)


def _bing_ck_url(target: str) -> str:
    token = base64.urlsafe_b64encode(target.encode("utf-8")).decode("ascii").rstrip("=")
    return f"https://www.bing.com/ck/a?!&&p=abc&u=a1{token}"


BING_HTML = """
<html><body><ol id="b_results">
<li class="b_algo"><h2><a href="__CK1__">第一条标题</a></h2>
  <div class="b_caption"><p>第一条摘要 内容。</p></div></li>
<li class="b_algo"><h2><a href="https://www.bing.com/ck/a?u=a1INVALID!">坏链接跳过</a></h2></li>
<li class="b_algo"><h2><a href="https://example.org/page2">第二条标题</a></h2>
  <p>第二条摘要</p></li>
<li class="b_algo"><h2><a href="https://example.org/page2">重复 URL</a></h2></li>
</ol></body></html>
""".replace("__CK1__", _bing_ck_url("https://example.com/a?b=1"))

BING_RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel>
<item><title>RSS 标题</title><link>https://rss.example.com/1</link><description>RSS 摘要</description><pubDate>Mon, 01 Dec 2026 00:00:00 GMT</pubDate></item>
</channel></rss>"""

BAIDU_HTML = """
<html><body>
<div class="result-op c-container" tpl="recommend_list" mu="http://28608.recommend_list.baidu.com"><h3><a href="https://www.baidu.com/link?url=rec">相关推荐</a></h3></div>
<div class="result c-container" tpl="www_index" mu="https://real.example.com/post/1">
  <h3><a href="http://www.baidu.com/link?url=abc">真实结果一</a></h3>
  <div class="c-abstract">这是第一条摘要。</div></div>
<div class="result c-container" tpl="ec_ad" mu="null">
  <h3><a href="https://www.baidu.com/baidu.php?url=ad123">广告条目</a></h3></div>
<div class="result c-container" tpl="www_index" mu="null">
  <h3><a href="http://www.baidu.com/link?url=need_resolve">需要解析的结果</a></h3>
  <span>足够长的摘要文本，长度超过二十五个字符用来验证兜底选择器提取。</span></div>
<div class="result c-container" tpl="www_index" mu="https://dup.example.com/x">
  <h3><a href="http://www.baidu.com/link?url=dup">重复条目</a></h3></div>
</body></html>
"""

SO360_HTML = """
<html><body>
<li class="res-list" data-result-type="ai"><h3></h3></li>
<li class="res-list"><h3><a href="https://www.so.com/link?m=xyz" data-mdurl="https://blog.example.com/1">360 结果一</a></h3>
  <p class="res-list-summary">360 的摘要文本</p></li>
<li class="res-list"><h3><a href="https://direct.example.com/2">360 直连链接</a></h3></li>
<li class="res-list"><h3><a href="https://www.so.com/link?m=no_mdurl">无 mdurl 跳转跳过</a></h3></li>
</body></html>
"""

ARXIV_ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry><id>http://arxiv.org/abs/2501.00001v1</id><updated>2026-01-01T00:00:00Z</updated>
  <published>2026-01-02T10:00:00Z</published><title>Test   Paper\n Title</title><summary>  Abstract\n text  </summary></entry>
</feed>"""

PUBMED_XML = """<?xml version="1.0"?>
<PubmedArticleSet>
<PubmedArticle><MedlineCitation><PMID>12345</PMID><Article><ArticleTitle>Deep <i>RAG</i> study</ArticleTitle>
<Abstract><AbstractText>Background text.</AbstractText><AbstractText>Conclusion text.</AbstractText></Abstract>
<Journal><JournalIssue><PubDate><Year>2026</Year><Month>Mar</Month><Day>5</Day></PubDate></JournalIssue></Journal>
</Article></MedlineCitation></PubmedArticle>
</PubmedArticleSet>"""

CROSSREF_JSON = {
    "message": {
        "items": [
            {"URL": "https://doi.org/10.1/test", "title": ["CR Paper"],
             "abstract": "<jats:p>Crossref abstract</jats:p>",
             "published": {"date-parts": [[2025, 11, 3]]}}
        ]
    }
}


class TestPureParsers(unittest.TestCase):
    def test_unwrap_bing_url(self):
        self.assertEqual(dp.unwrap_bing_url(_bing_ck_url("https://example.com/x")), "https://example.com/x")
        self.assertEqual(dp.unwrap_bing_url("https://example.com/plain"), "https://example.com/plain")

    def test_bing_html_and_ck_decoding(self):
        rows = dp.parse_bing_html(BING_HTML, max_results=10)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["url"], "https://example.com/a?b=1")
        self.assertEqual(rows[0]["title"], "第一条标题")
        self.assertIn("摘要", rows[0]["snippet"])
        self.assertEqual(rows[1]["engine"], "bing")

    def test_bing_rss(self):
        rows = dp.parse_bing_rss(BING_RSS)
        self.assertEqual(rows[0]["url"], "https://rss.example.com/1")
        self.assertEqual(rows[0]["published_at"], "Mon, 01 Dec 2026 00:00:00 GMT")

    def test_baidu_mu_ad_filter_and_pending(self):
        rows, pending = dp.parse_baidu_html(BAIDU_HTML, max_results=10)
        # recommend_list、广告 baidu.php 均被剔除；dup 与第一条同 href 占位时保留为 pending
        self.assertEqual(rows[0]["url"], "https://real.example.com/post/1")
        self.assertEqual(rows[0]["snippet"], "这是第一条摘要。")
        self.assertTrue(rows[1]["snippet"].startswith("足够长"))
        self.assertTrue(all(u != "" or any(pos == idx for pos, _ in pending) for idx, u in enumerate(r["url"] for r in rows)))
        pending_links = [link for _, link in pending]
        self.assertTrue(any("url=need_resolve" in u for u in pending_links))
        self.assertFalse(any("baidu.php" in u for u in pending_links))
        self.assertFalse(any("url=rec" in u for u in pending_links))
        self.assertTrue(all(0 <= pos < len(rows) for pos, _ in pending))

    def test_baidu_captcha_detection(self):
        self.assertTrue(dp.is_baidu_captcha("https://bioc-static.cdn.bcebos.com/pages/ds_svcp.html", "<html></html>"))
        self.assertTrue(dp.is_baidu_captcha("https://www.baidu.com/s?wd=x", "<html><title>安全验证码-独立验证</title></html>"))
        self.assertFalse(dp.is_baidu_captcha("https://www.baidu.com/s?wd=x", BAIDU_HTML))

    def test_so360_mdurl(self):
        rows = dp.parse_so360_html(SO360_HTML)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["url"], "https://blog.example.com/1")
        self.assertEqual(rows[0]["engine"], "360search")
        self.assertIn("摘要", rows[0]["snippet"])

    def test_academic_parsers(self):
        arxiv = dp.parse_arxiv_atom(ARXIV_ATOM)
        self.assertEqual(arxiv[0]["title"], "Test Paper Title")
        self.assertEqual(arxiv[0]["published_at"], "2026-01-02")
        pm = dp.parse_pubmed_efetch(PUBMED_XML)
        self.assertEqual(pm[0]["title"], "Deep RAG study")
        self.assertEqual(pm[0]["url"], "https://pubmed.ncbi.nlm.nih.gov/12345/")
        self.assertEqual(pm[0]["published_at"], "2026-03-05")
        self.assertIn("Conclusion", pm[0]["snippet"])
        cr = dp.parse_crossref_json(CROSSREF_JSON)
        self.assertEqual(cr[0]["published_at"], "2025-11-03")
        self.assertEqual(cr[0]["snippet"], "Crossref abstract")


class TestDirectClientBehavior(IsolatedClientTestCase):
    def setUp(self):
        super().setUp()
        self.client = dp.DirectSearchClient(timeout=5)

    def test_partial_group_failure_returns_survivors(self):
        def fake_fetch(self, query, max_results, language, budget):
            if self.name == "baidu":
                raise RuntimeError("network down")
            return [{"title": "ok", "url": "https://360.example.com/1", "snippet": "s"}]

        with mock.patch.object(dp.So360DirectProvider, "fetch", fake_fetch):
            rows = self.client.search("测试", max_results=10, engines="baidu,360search")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["engine"], "360search")
        self.assertEqual(rows[0]["engine_rank"], 0)

    def test_all_fail_raises(self):
        with mock.patch.object(dp.So360DirectProvider, "fetch", side_effect=RuntimeError("down")):
            with self.assertRaises(dp.DirectSearchError):
                self.client.search("测试", engines="360search")

    def test_captcha_triggers_cooldown_and_skips_next_call(self):
        gate = dp._PolitenessGate()
        client = dp.DirectSearchClient(timeout=5, gate=gate)
        resp = mock.Mock()
        resp.raise_for_status.return_value = None
        resp.url = "https://bioc-static.cdn.bcebos.com/pages/ds_svcp.html"
        resp.text = "<html><title>安全验证码-独立验证</title></html>"

        with mock.patch("direct_providers.httpx.get", return_value=resp) as get_mock:
            # 单引擎组触发验证码后无成功源 -> 抛错，并进入冷却
            with self.assertRaises(dp.DirectSearchError):
                client.search("测试", engines="baidu")
            self.assertGreater(gate.cooldown_remaining("baidu"), 10)
            # 再次请求 baidu 应直接命中冷却，不再发 HTTP；若组内有其他源则正常降级
            with mock.patch.object(dp.So360DirectProvider, "fetch", return_value=[
                {"title": "t", "url": "https://s.example.com/1", "snippet": ""}
            ]):
                rows = client.search("测试", engines="baidu,360search")
            self.assertEqual(len(rows), 1)
            self.assertEqual(get_mock.call_count, 1)

    def test_so360_qcaptcha_redirect_triggers_cooldown(self):
        gate = dp._PolitenessGate()
        client = dp.DirectSearchClient(timeout=5, gate=gate)
        resp = mock.Mock()
        resp.raise_for_status.return_value = None
        resp.url = "https://qcaptcha.so.com/?ret=https%3A%2F%2Fwww.so.com%2Fs"
        resp.text = "<html><body>captcha</body></html>"
        with mock.patch("direct_providers.httpx.get", return_value=resp):
            with self.assertRaises(dp.DirectSearchError):
                client.search("测试", engines="360search")
        self.assertGreater(gate.cooldown_remaining("360search"), 10)

    def test_unsupported_engine_names(self):
        with self.assertRaises(dp.DirectSearchError):
            self.client.search("q", engines="duckduckgo,brave")
        with mock.patch.object(dp.BingDirectProvider, "fetch", return_value=[
            {"title": "b", "url": "https://b.example.com", "snippet": ""}
        ]):
            rows = self.client.search("q", engines="brave,bing")
        self.assertEqual(len(rows), 1)

    def test_timeout_limit_overrides_budget(self):
        captured = {}

        def fake_fetch(self, query, max_results, language, budget):
            captured[self.name] = budget
            return []

        with mock.patch.object(dp.BingDirectProvider, "fetch", fake_fetch):
            self.client.search("q", engines="bing", timeout_limit=3.5)
        self.assertEqual(captured["bing"], 3.5)


class TestPipelineDirectMode(IsolatedClientTestCase):
    def test_engine_groups_direct(self):
        w = pipeline.WebSearcher()
        with mock.patch.object(config, "SEARCH_MODE", "direct"):
            self.assertEqual(w._engine_groups("zh-CN", "general", None), ["baidu,sogou,360search", "bing"])
            self.assertEqual(w._engine_groups("en-US", "general", None), ["bing"])
            self.assertEqual(w._engine_groups("zh-CN", "science", None), ["arxiv,pubmed", "bing"])
            self.assertEqual(w._engine_groups("zh-CN", "general", "baidu"), ["baidu"])

    def test_search_outcome_uses_direct_client_and_keeps_searxng_untouched(self):
        w = pipeline.WebSearcher()
        w._searxng.search = mock.Mock(side_effect=AssertionError("不应调用 SearXNG"))
        w._ddgs = None
        fake_rows = [
            {"title": "标题", "url": "https://example.com/a", "snippet": "测试关键词标题",
             "engine": "360search", "engine_rank": 0, "published_at": "", "score": None}
        ]
        w._direct.search = mock.Mock(return_value=fake_rows)
        with mock.patch.object(config, "SEARCH_MODE", "direct"):
            out = w.search_outcome("测试关键词标题", max_results=5)
        self.assertEqual(len(out.results), 1)
        w._searxng.search.assert_not_called()
        # 2 个引擎组（国内组 + bing）
        self.assertEqual(w._direct.search.call_count, 2)

    def test_default_group_cooldown_is_silent_but_explicit_engines_report(self):
        w = pipeline.WebSearcher()
        w._ddgs = None
        w._direct.search = mock.Mock(side_effect=dp.DirectCooldownError("baidu 冷却中"))
        with mock.patch.object(config, "SEARCH_MODE", "direct"):
            # 默认分组冷却 -> 不污染用户可见 errors（另走 ddgs 关闭后的空结果路径）
            out_default = w.search_outcome("冷却测试查询", max_results=3)
            self.assertFalse(out_default.results)
            self.assertEqual(out_default.errors, [])
            # 用户显式点名 baidu -> 返回冷却原因
            out_explicit = w.search_outcome("冷却测试查询", max_results=3, engines="baidu")
            self.assertTrue(any("冷却" in e for e in out_explicit.errors))

    def test_server_direct_mode_skips_searxng_autostart(self):
        import server

        with mock.patch.object(config, "MCP_TRANSPORT", "stdio"), \
             mock.patch.object(config, "SEARCH_MODE", "direct"), \
             mock.patch.object(server.client_config, "ensure_client_config"), \
             mock.patch.object(server.searxng_runtime, "ensure_running") as sr, \
             mock.patch.object(server.mcp, "run"):
            server.main()
        sr.assert_not_called()

    def test_search_outcome_direct_error_label(self):
        w = pipeline.WebSearcher()
        w._searxng.search = mock.Mock()
        w._ddgs = None
        w._direct.search = mock.Mock(side_effect=dp.DirectSearchError("cooldown"))
        with mock.patch.object(config, "SEARCH_MODE", "direct"):
            out_default = w.search_outcome("不存在的词xyzqwe", max_results=3)
            self.assertFalse(out_default.results)
            self.assertEqual(out_default.errors, [])  # 默认分组失败静默，不刷用户告警
            out_explicit = w.search_outcome("不存在的词xyzqwe", max_results=3, engines="baidu")
        self.assertTrue(any(e.startswith("Direct[baidu]") for e in out_explicit.errors))
        w._searxng.search.assert_not_called()

    def test_stream_mode_passes_timeout_limit_to_direct(self):
        w = pipeline.WebSearcher()
        w._ddgs = None
        calls = []

        def fake_direct(query, max_results=8, language="zh-CN", categories="general", engines=None, timeout_limit=None):
            calls.append((engines, timeout_limit))
            return [{"title": "AI 新闻", "url": f"https://{engines or 'x'}.example.com/{len(calls)}",
                     "snippet": "AI", "engine": engines or "bing", "engine_rank": 0,
                     "published_at": "", "score": None}]

        w._direct.search = fake_direct
        with mock.patch.object(config, "SEARCH_MODE", "direct"), \
             mock.patch.object(config, "WEB_STREAM_SOURCE_TIMEOUT", 2.5):
            w.search_outcome("AI", max_results=5, progress_cb=lambda ev, d: None)
        self.assertTrue(calls)
        self.assertTrue(all(tl == 2.5 for _, tl in calls))
        self.assertTrue(all(eng in ("baidu", "sogou", "360search", "bing") for eng, _ in calls))


SOGOU_HTML = """
<html><head><title>测试 - 搜狗搜索</title></head><body>
<div class="vrwrap"><div class="sugg">大家还在搜 <a href="?user_ip=1&query=abc">推荐词</a></div></div>
<div class="vrwrap"><h3 class="vr-title"><a href="/link?url=abc123">搜狗结果一</a></h3>
  <div class="fz-mid space-txt">这是搜狗的第一条摘要内容，足够长用来验证解析。</div></div>
<div class="vrwrap" data-reactroot><h3 class="vr-title"><a href="https://direct.example.com/page">搜狗直链二</a></h3>
  <p class="fz-mid">第二条摘要</p></div>
</body></html>
"""


class TestCookiesAndNewProviders(IsolatedClientTestCase):
    def test_netscape_and_domain_matching(self):
        path = os.path.join(self._tmp_dir.name, "cookies.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(
                "# Netscape HTTP Cookie File\n"
                "#HttpOnly_.baidu.com\tTRUE\t/\tFALSE\t1893456000\tBDUSS\tsecret123\n"
                ".sogou.com\tTRUE\t/\tFALSE\t0\tSNUID\tSNU-XYZ\n"
            )
        store = CookieStore(cookie_file=path, cache_path=os.path.join(self._tmp_dir.name, "cache.json"))
        self.assertEqual(store.header_for("www.baidu.com"), "BDUSS=secret123")
        self.assertIn("SNUID=SNU-XYZ", store.header_for("www.sogou.com"))
        self.assertEqual(store.header_for("notbaidu.com"), "")
        pw = store.playwright_cookies()
        self.assertTrue(any(c["name"] == "BDUSS" and c["domain"] == ".baidu.com" for c in pw))

    def test_cookie_json_and_browser_precedence_and_persistence(self):
        json_path = os.path.join(self._tmp_dir.name, "cookies.json")
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump([
                {"name": "TOKEN", "value": "file_val", "domain": ".example.com",
                 "sameSite": "no_restriction", "expires": -1},
            ], f)
        cache_path = os.path.join(self._tmp_dir.name, "cache.json")
        store = CookieStore(cookie_file=json_path, cache_path=cache_path)
        store.update_browser_cookies([
            {"name": "TOKEN", "value": "browser_val", "domain": ".example.com"},
            {"name": "EXTRA", "value": "1", "domain": ".example.com"},
        ])
        hdr = store.header_for("api.example.com")
        self.assertIn("TOKEN=file_val", hdr)  # 显式文件优先
        self.assertIn("EXTRA=1", hdr)
        pw = [c for c in store.playwright_cookies() if c["name"] == "TOKEN"][0]
        self.assertEqual(pw.get("sameSite"), "None")
        self.assertNotIn("expires", pw)  # expires=-1 已剔除，避免 Playwright 校验报错
        # 新实例能从磁盘缓存读回浏览器 Cookie
        store2 = CookieStore(cookie_file="", cache_path=cache_path)
        self.assertIn("EXTRA=1", store2.header_for("www.example.com"))

    def test_format_bing_query_quoting_rules(self):
        self.assertEqual(dp.format_bing_query("retrieval augmented generation survey"),
                         '"retrieval" "augmented" "generation" "survey"')
        self.assertEqual(dp.format_bing_query('"already quoted"'), '"already quoted"')
        self.assertEqual(dp.format_bing_query("retrieval"), "retrieval")
        self.assertEqual(dp.format_bing_query("5G-A 商用"), "5G-A 商用")
        self.assertEqual(dp.format_bing_query("OpenAI GPT site:openai.com"), "OpenAI GPT site:openai.com")
        with mock.patch.object(config, "BING_QUOTE_MULTIWORD", False):
            self.assertEqual(dp.format_bing_query("retrieval augmented generation"), "retrieval augmented generation")

    def test_sogou_parse_and_link_extract(self):
        rows, pending = dp.parse_sogou_html(SOGOU_HTML, max_results=10)
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(pending), 1)
        self.assertIn("url=abc123", pending[0][1])
        self.assertEqual(pending[0][0], 0)
        self.assertEqual(rows[1]["url"], "https://direct.example.com/page")
        self.assertIn("搜狗", rows[0]["snippet"])
        self.assertTrue(dp.is_sogou_antibot("https://antispider.sogou.com/", "<html></html>"))
        self.assertFalse(dp.is_sogou_antibot("https://www.sogou.com/web?query=x", SOGOU_HTML))

        script = '<script>window.location.replace("https://real.example.com/a?x=1")</script>'
        self.assertEqual(dp.extract_sogou_target(script), "https://real.example.com/a?x=1")
        self.assertEqual(dp.extract_sogou_target(script, "https://302.example.com/"), "https://302.example.com/")
        self.assertEqual(dp.extract_sogou_target("<meta http-equiv='refresh' content='0;URL=https://meta.example.com/'>"),
                         "https://meta.example.com/")

    def test_sogou_httpx_avoids_browser_cookie_and_resolves_links(self):
        store = CookieStore(cookie_file="", cache_path=os.path.join(self._tmp_dir.name, "c.json"))
        # 浏览器上下文里收获的 SNUID 不应被塞回 httpx（实测带此 Cookie 必跳反爬页）
        store.update_browser_cookies([{"name": "SNUID", "value": "SN123", "domain": ".sogou.com"}])
        client = dp.DirectSearchClient(timeout=5, cookie_store=store)
        seen_cookies = []

        # 更直接：区分链接页返回脚本、搜索页返回 HTML
        class LinkResp:
            status_code = 200
            url = ""
            headers: dict = {}
            text = '<script>window.location.replace("https://resolved.example.com/a")</script>'

            def raise_for_status(self):
                return None

        class SearchResp:
            status_code = 200
            url = "https://www.sogou.com/web?query=x"
            headers: dict = {}
            text = SOGOU_HTML

            def raise_for_status(self):
                return None

        def route_get(url, **kwargs):
            seen_cookies.append(kwargs.get("headers", {}).get("Cookie", ""))
            return LinkResp() if "/link?url=" in url else SearchResp()

        with mock.patch("direct_providers.httpx.get", side_effect=route_get):
            rows = client.search("测试", max_results=10, engines="sogou")
        self.assertTrue(seen_cookies and all("SNUID=SN123" not in c for c in seen_cookies))
        urls = [r["url"] for r in rows]
        self.assertIn("https://resolved.example.com/a", urls)
        self.assertIn("https://direct.example.com/page", urls)

    def test_browser_worker_job_dispatch_and_page_job(self):
        from browser_fetcher import BrowserWorker

        # 1) _page_job 直接逻辑：页面关闭 + Cookie 回写 store
        page = mock.Mock()
        page.url = "https://www.sogou.com/web?query=x"
        page.content.return_value = SOGOU_HTML
        ctx = mock.Mock()
        ctx.new_page.return_value = page
        ctx.cookies.return_value = [{"name": "SNUID", "value": "NEW", "domain": ".sogou.com"}]
        store = CookieStore(cookie_file="", cache_path=os.path.join(self._tmp_dir.name, "w.json"))
        out = BrowserWorker._page_job(ctx, store, "https://www.sogou.com/web?query=x", wait_selector=".vrwrap")
        self.assertEqual(out["url"], "https://www.sogou.com/web?query=x")
        page.close.assert_called_once()
        self.assertIn("SNUID=NEW", store.header_for("www.sogou.com"))

        # 2) fetch_page 队列项按 (fn, args, kwargs, fut) 解包调用 _run 的同一方式，断言参数数量匹配
        w = BrowserWorker()
        job_calls = []
        job_holder = job_calls

        class FakeFuture:
            def set_running_or_notify_cancel(self):
                return True

            def set_result(self, val):
                self.result = val

            def set_exception(self, exc):
                raise exc

        orig_put = w._jobs.put

        def capture(job):
            _prio, _seq, fn, args, kwargs, fut = job
            # 模拟 worker 线程对真实 _page_job 的调用签名检查并回填 Future
            try:
                val = fn(ctx, *args, **kwargs)
                job_calls.append(val)
                fut.set_result(val)
            except Exception as exc:
                fut.set_exception(exc)

        w._ensure_started = mock.Mock()
        w._jobs.put = capture
        res = w.fetch_page("https://www.sogou.com/web?query=x", wait_selector=".vrwrap", cookie_store=store)
        self.assertEqual(res["html"], SOGOU_HTML)
        self.assertEqual(len(job_calls), 1)  # 恰好执行一次
        w._jobs.put = orig_put

    def test_baidu_httpx_sends_trust_cookies_from_store(self):
        store = CookieStore(cookie_file="", cache_path=os.path.join(self._tmp_dir.name, "bt.json"))
        store.update_browser_cookies([
            {"name": "PSTM", "value": "PT_OK", "domain": ".baidu.com"},
            {"name": "ZFY", "value": "ZF_OK", "domain": ".baidu.com"},
        ])
        client = dp.DirectSearchClient(timeout=5, cookie_store=store)
        captured = []

        class Resp:
            status_code = 200
            url = "https://www.baidu.com/s?wd=x"
            text = BAIDU_HTML

            def raise_for_status(self):
                return None

        def fake_get(url, **kwargs):
            captured.append(kwargs.get("headers", {}).get("Cookie", ""))
            return Resp()

        with mock.patch("direct_providers.httpx.get", side_effect=fake_get):
            rows = client.search("百度信任Cookie测试", max_results=5, engines="baidu")
        self.assertTrue(rows)
        self.assertTrue(captured and "PSTM=PT_OK" in captured[0] and "ZFY=ZF_OK" in captured[0])

    def test_baidu_captcha_uses_browser_fallback_when_enabled(self):
        store = CookieStore(cookie_file="", cache_path=os.path.join(self._tmp_dir.name, "c.json"))
        client = dp.DirectSearchClient(timeout=8, cookie_store=store)
        baidu_provider = client._providers["baidu"]
        cap_resp = mock.Mock()
        cap_resp.raise_for_status.return_value = None
        cap_resp.url = "https://bioc-static.cdn.bcebos.com/pages/ds_svcp.html"
        cap_resp.text = "<html><title>安全验证码</title></html>"

        fake_worker = mock.Mock()
        fake_worker.fetch_page.return_value = {"url": "https://www.baidu.com/s?wd=x", "html": BAIDU_HTML, "status": 200}
        client._get_browser = mock.Mock(return_value=fake_worker)
        baidu_provider.browser_getter = client._get_browser

        with mock.patch("direct_providers.httpx.get", return_value=cap_resp), \
             mock.patch.object(baidu_provider, "_resolve_links", return_value={}):
            rows = client.search("OpenAI 测试", max_results=5, engines="baidu")
        # mu 为空的那条链接解析 mock 为空被剔除，mu 有效的保留
        self.assertTrue(rows and rows[0]["engine"] == "baidu")
        fake_worker.fetch_page.assert_called_once()


if __name__ == "__main__":
    unittest.main()
