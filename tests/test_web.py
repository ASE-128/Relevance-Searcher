# -*- coding: utf-8 -*-
"""Web 页面服务离线测试：默认免密、可选 token、按 IP 限流、条数默认值/上限、错误不泄露路径。"""

from __future__ import annotations

import asyncio
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import bootstrap  # noqa: F401,E402
import httpx  # noqa: E402

import config  # noqa: E402
import web_server  # noqa: E402
from pipeline import SearchOutcome  # noqa: E402
from research_engine import Citation, ResearchOutcome  # noqa: E402


def _make_cfg(**overrides):
    defaults = dict(
        WEB_HOST="0.0.0.0",
        WEB_PORT=8765,
        WEB_TOKENS=[],
        WEB_RATE_LIMIT_RPM=120,
        WEB_HEAVY_RPM=10,
        WEB_MAX_CONCURRENT_HEAVY=2,
        WEB_DEFAULT_MAX_RESULTS=15,
        WEB_SEARCH_MAX_RESULTS=20,
        WEB_MULTI_MAX_QUERIES=10,
        SEARXNG_URL=config.SEARXNG_URL,
        SEARCH_BACKENDS=config.SEARCH_BACKENDS,
        RESEARCH_LLM_URL="",
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _fake_outcome():
    return SearchOutcome(
        results=[{
            "title": "示例标题",
            "url": "https://example.com/a",
            "snippet": "示例摘要",
            "score": 0.88,
            "domain": "example.com",
            "engine": "bing",
        }],
        errors=["部分引擎超时"],
        cache_hit=False,
        elapsed_ms=12,
        backends=["searxng"],
    )


class WebAppTestBase(unittest.TestCase):
    def _client(self, app):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    def _run(self, coro):
        return asyncio.run(coro)


class TestWebPagesAndAuth(WebAppTestBase):
    def test_index_static_and_health_are_public(self):
        app = web_server.create_web_app(_make_cfg())

        async def run():
            async with self._client(app) as c:
                r = await c.get("/")
                self.assertEqual(r.status_code, 200)
                self.assertIn("text/html", r.headers["content-type"])
                self.assertIn("panel-search", r.text)
                self.assertEqual((await c.get("/static/app.js")).status_code, 200)
                self.assertEqual((await c.get("/healthz")).json(), {"status": "ok"})
                st = (await c.get("/api/status")).json()
                self.assertFalse(st["auth_required"])
        self._run(run())

    def test_default_no_token_allows_anonymous_requests(self):
        app = web_server.create_web_app(_make_cfg())
        with mock.patch.object(web_server.searcher, "search_outcome", return_value=_fake_outcome()) as m:
            async def run():
                async with self._client(app) as c:
                    r = await c.post("/api/search", json={"query": "测试"})
                    self.assertEqual(r.status_code, 200, r.text)
                    data = r.json()
                    self.assertEqual(data["count"], 1)
                    self.assertIn("llm_markdown", data)
                    self.assertIn("部分引擎超时", data["llm_markdown"])
            self._run(run())
        self.assertEqual(m.call_args.kwargs["max_results"], 15)

    def test_tokens_enable_auth_and_leave_static_open(self):
        app = web_server.create_web_app(_make_cfg(WEB_TOKENS=["secret-web-token"]))

        async def run():
            async with self._client(app) as c:
                self.assertEqual((await c.get("/")).status_code, 200)
                self.assertEqual((await c.get("/api/status")).status_code, 401)
                st = await c.get("/api/status", headers={"Authorization": "Bearer secret-web-token"})
                self.assertTrue(st.status_code == 200)
                self.assertTrue(st.json()["auth_required"])
                denied = await c.post("/api/search", json={"query": "q"})
                self.assertEqual(denied.status_code, 401)
                bad = await c.post("/api/search", json={"query": "q"}, headers={"Authorization": "Bearer bad"})
                self.assertEqual(bad.status_code, 401)
                with mock.patch.object(web_server.searcher, "search_outcome", return_value=_fake_outcome()):
                    ok = await c.post("/api/search", json={"query": "q"}, headers={"Authorization": "Bearer secret-web-token"})
                    self.assertEqual(ok.status_code, 200)
                    ok2 = await c.post("/api/search", json={"query": "q"}, headers={"X-API-Key": "secret-web-token"})
                    self.assertEqual(ok2.status_code, 200)
        self._run(run())

    def test_per_ip_rate_limit_without_token_and_heavy_quota(self):
        cfg = _make_cfg(WEB_RATE_LIMIT_RPM=3, WEB_HEAVY_RPM=1)
        app = web_server.create_web_app(cfg)

        async def run():
            async with self._client(app) as c:
                for _ in range(3):
                    self.assertEqual((await c.get("/api/status")).status_code, 200)
                limited = await c.get("/api/status")
                self.assertEqual(limited.status_code, 429)
                self.assertEqual(limited.json()["error"], "rate_limited")
                # 重型配额独立耗尽也不影响静态页与 healthz
                self.assertEqual((await c.get("/healthz")).status_code, 200)
                self.assertEqual((await c.get("/")).status_code, 200)
        self._run(run())

        cfg2 = _make_cfg(WEB_RATE_LIMIT_RPM=100, WEB_HEAVY_RPM=1)
        app2 = web_server.create_web_app(cfg2)

        async def run_heavy():
            async with self._client(app2) as c:
                with mock.patch.object(web_server.research_engine, "research", return_value=ResearchOutcome(query="q")):
                    r1 = await c.post("/api/research", json={"query": "q"})
                    r2 = await c.post("/api/research", json={"query": "q"})
                    self.assertEqual(r1.status_code, 200)
                    self.assertEqual(r2.status_code, 429)
        self._run(run_heavy())

    def test_lifespan_does_not_touch_client_config_and_warns_on_open_host(self):
        app = web_server.create_web_app(_make_cfg(WEB_HOST="0.0.0.0"))
        import io
        err = io.StringIO()
        with mock.patch("client_config.ensure_client_config") as cc, \
             mock.patch.object(web_server.searxng_runtime, "ensure_running") as sr, \
             mock.patch.object(web_server, "_check_engines_config"), \
             mock.patch.object(sys, "stderr", err):
            inner = app.app  # 中间件内层为 Starlette 实例

            async def run():
                async with inner.router.lifespan_context(inner):
                    pass
            self._run(run())
        cc.assert_not_called()
        sr.assert_called_once()
        self.assertIn("WEB_TOKENS", err.getvalue())


class TestWebParamsAndErrors(WebAppTestBase):
    def test_max_results_default_and_web_cap_not_mcp_cap(self):
        app = web_server.create_web_app(_make_cfg(WEB_DEFAULT_MAX_RESULTS=15, WEB_SEARCH_MAX_RESULTS=20))
        with mock.patch.object(web_server.searcher, "search_outcome", return_value=_fake_outcome()) as m:
            async def run():
                async with self._client(app) as c:
                    await c.post("/api/search", json={"query": "q", "max_results": 999})
                    self.assertEqual(m.call_args.kwargs["max_results"], 20)
                    await c.post("/api/search", json={"query": "q", "max_results": 18, "category": "bad-cat"})
                    self.assertEqual(m.call_args.kwargs["max_results"], 18)
                    self.assertEqual(m.call_args.kwargs["categories"], "general")
            self._run(run())

    def test_invalid_inputs_return_400(self):
        app = web_server.create_web_app(_make_cfg())

        async def run():
            async with self._client(app) as c:
                self.assertEqual((await c.post("/api/search", json={"query": "  "})).status_code, 400)
                self.assertEqual((await c.post("/api/search", json={"query": "q", "engines": "bing; rm -rf"})).status_code, 400)
                self.assertEqual((await c.post("/api/search", content=b"{bad json")).status_code, 400)
                self.assertEqual((await c.post("/api/fetch", json={"url": "ftp://x"})).status_code, 400)
        self._run(run())

    def test_internal_error_does_not_leak_paths(self):
        import io
        app = web_server.create_web_app(_make_cfg())
        with mock.patch.object(web_server.searcher, "search_outcome", side_effect=RuntimeError(f"boom at {BASE}\\secret.py")), \
             mock.patch.object(sys, "stderr", io.StringIO()):
            async def run():
                async with self._client(app) as c:
                    r = await c.post("/api/search", json={"query": "q"})
                    self.assertEqual(r.status_code, 500)
                    self.assertEqual(r.json()["error"], "internal_error")
                    self.assertNotIn(BASE, r.text)
                    self.assertNotIn("secret", r.text)
            self._run(run())

    def test_fetch_clamps_and_keeps_per_url_results(self):
        app = web_server.create_web_app(_make_cfg())
        with mock.patch.object(web_server.webpage, "fetch_page_text", side_effect=["正文A", "抓取失败：拒绝"]) as m:
            async def run():
                async with self._client(app) as c:
                    r = await c.post("/api/fetch", json={
                        "url": ["https://a.example/1", "https://b.example/2"],
                        "max_chars": 999999,
                        "format": "bad",
                    })
                    self.assertEqual(r.status_code, 200)
                    data = r.json()
                    self.assertEqual(data["max_chars"], 20000)
                    self.assertEqual(data["format"], "text")
                    self.assertEqual([it["ok"] for it in data["items"]], [True, False])
            self._run(run())
        self.assertEqual(m.call_args.args[1], 20000)

    def test_research_returns_structured_citations_and_markdown(self):
        outcome = ResearchOutcome(
            query="研究主题",
            subqueries=["子问题1"],
            answer="答案引用 [1]",
            citations=[Citation(id=1, url="https://example.com/1", title="来源1", snippet="证据文本", subquery="子问题1", injection_warnings=["ignore previous"])],
            used_llm=True,
            elapsed_ms=10,
        )
        app = web_server.create_web_app(_make_cfg())
        with mock.patch.object(web_server.research_engine, "research", return_value=outcome) as m:
            async def run():
                async with self._client(app) as c:
                    r = await c.post("/api/research", json={"query": "研究主题", "max_sources": 50, "include_domains": "example.com"})
                    self.assertEqual(r.status_code, 200)
                    data = r.json()
                    self.assertEqual(data["citations"][0]["injection_warnings"], ["ignore previous"])
                    self.assertTrue(data["used_llm"])
                    self.assertIn("markdown", data)
                    self.assertEqual(m.call_args.kwargs["max_sources"], 10)
                    self.assertEqual(m.call_args.kwargs["include_domains"], ["example.com"])
            self._run(run())

    def test_multi_and_crawl_routes(self):
        app = web_server.create_web_app(_make_cfg())
        outs = [_fake_outcome(), SearchOutcome()]
        with mock.patch.object(web_server.searcher, "search_multi_outcomes", return_value=outs) as mm, \
             mock.patch.object(web_server.crawler, "crawl", return_value=[{"url": "https://example.com/", "text": "首页"}]) as mc:
            async def run():
                async with self._client(app) as c:
                    r = await c.post("/api/search/multi", json={"queries": "甲\n乙", "max_results": 99})
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(len(r.json()["groups"]), 2)
                    self.assertEqual(mm.call_args.kwargs["max_results"], 10)

                    r2 = await c.post("/api/crawl", json={"url": "https://example.com", "max_pages": 99})
                    self.assertEqual(r2.status_code, 200)
                    self.assertEqual(r2.json()["count"], 1)
                    self.assertEqual(mc.call_args.kwargs["max_pages"], 20)
            self._run(run())

    def test_busy_concurrency_guard_returns_429(self):
        # 占住底层并发槽（路由内部自建信号量，通过 patch BoundedSemaphore 实例模拟被占满）
        with mock.patch.object(web_server.threading, "BoundedSemaphore", return_value=__import__("threading").BoundedSemaphore(0)):
            app_busy = web_server.create_web_app(_make_cfg(WEB_MAX_CONCURRENT_HEAVY=1, WEB_HEAVY_RPM=100))
            async def run():
                async with self._client(app_busy) as c:
                    r = await c.post("/api/crawl", json={"url": "https://example.com"})
                    self.assertEqual(r.status_code, 429)
                    self.assertEqual(r.json()["error"], "busy")
            self._run(run())



class TestWebStreamingSSE(unittest.TestCase):
    def _client(self, app):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    def test_search_stream_emits_progress_partial_and_result(self):
        def fake_search(query, **kwargs):
            cb = kwargs.get("progress_cb")
            assert cb is not None
            cb("stage", {"stage": "fetch", "groups": ["g1", "g2"]})
            cb("partial", {"results": [{"title": "预览", "url": "https://example.com", "snippet": "s"}], "sources_done": 1, "sources_total": 2})
            return _fake_outcome()

        app = web_server.create_web_app(_make_cfg())
        with mock.patch.object(web_server.searcher, "search_outcome", side_effect=fake_search):
            async def run():
                async with self._client(app) as c:
                    async with c.stream("POST", "/api/search/stream", json={"query": "AI"}) as r:
                        self.assertEqual(r.status_code, 200)
                        self.assertIn("text/event-stream", r.headers["content-type"])
                        chunks = []
                        async for chunk in r.aiter_text():
                            chunks.append(chunk)
                        return "".join(chunks)
            body = asyncio.run(run())

        self.assertIn("event: stage", body)
        self.assertIn("event: partial", body)
        self.assertIn("event: result", body)
        self.assertLess(body.index("event: partial"), body.index("event: result"))

    def test_search_stream_invalid_query_returns_400_before_stream(self):
        app = web_server.create_web_app(_make_cfg())
        async def run():
            async with self._client(app) as c:
                r = await c.post("/api/search/stream", json={"query": "  "})
                self.assertEqual(r.status_code, 400)
                self.assertEqual(r.json()["error"], "invalid_query")
        asyncio.run(run())

    def test_research_stream_emits_subqueries_and_citations_ready(self):
        def fake_research(query, **kwargs):
            cb = kwargs.get("progress_cb")
            cb("subqueries", {"subqueries": ["子问题A"]})
            cb("citations_ready", {"citations": [{"id": 1, "title": "来源A", "url": "https://example.com/a", "snippet": "证据", "subquery": "子问题A", "injection_warnings": []}]})
            return ResearchOutcome(query=query, subqueries=["子问题A"])

        app = web_server.create_web_app(_make_cfg())
        with mock.patch.object(web_server.research_engine, "research", side_effect=fake_research):
            async def run():
                async with self._client(app) as c:
                    async with c.stream("POST", "/api/research/stream", json={"query": "测试研究"}) as r:
                        self.assertEqual(r.status_code, 200)
                        chunks = [chunk async for chunk in r.aiter_text()]
                        return "".join(chunks)
            body = asyncio.run(run())
        self.assertIn("event: subqueries", body)
        self.assertIn("event: citations_ready", body)
        self.assertIn("event: result", body)

    def test_progress_cb_does_not_break_pipeline_when_callback_throws(self):
        from pipeline import WebSearcher
        w = WebSearcher()
        # 空关键词直接返回，不触发外部 IO；回调抛错也被内部吞掉
        w.search_outcome("   ", progress_cb=lambda *_: (_ for _ in ()).throw(RuntimeError("cb boom")))


class TestPerEngineStreamingRecall(unittest.TestCase):
    def test_stream_mode_splits_groups_and_passes_timeout_limit(self):
        from pipeline import WebSearcher
        w = WebSearcher()
        calls = []
        events = []

        w._ddgs = None  # 离线测试禁用 DDGS 兜底联网

        def fake_search(query, max_results=8, language="zh-CN", categories="general", engines=None, timeout_limit=None):
            calls.append((engines, timeout_limit, categories))
            samples = {
                "bing": ("What is artificial intelligence (AI)? - IBM", "https://www.ibm.com/think/topics/artificial-intelligence", "Artificial intelligence (AI) is technology enabling computers and machines to simulate human intelligence."),
                "360search": ("千问-阿里 AI 助手官网", "https://www.qianwen.com/", "阿里巴巴推出的智能助手，支持 AI 对话问答、文档总结与多模态内容创作等功能。"),
            }
            if engines not in samples:
                return []
            t, u, sn = samples[engines]
            return [{"title": t, "url": u, "snippet": sn, "engine": engines, "score": 1.0}]

        w._searxng.search = fake_search
        # 确保不走缓存与 DDG 兜底分支干扰断言
        w._cache.clear()
        outcome = w.search_outcome("AI 助手", max_results=10, progress_cb=lambda ev, d: events.append(ev))

        # 拆成单引擎请求，并只对流式请求传 timeout_limit
        self.assertTrue(all(c[0] in ("bing", "360search", "baidu", "sogou", "duckduckgo", "brave") for c in calls))
        self.assertTrue(all(c[1] is not None and c[1] > 1 for c in calls))
        self.assertIn("partial", events)
        self.assertGreater(len(outcome.results), 0)

        # 非流式默认路径不传 timeout_limit
        calls.clear()
        w._cache.clear()
        w.search_outcome("AI 助手", max_results=10)
        self.assertTrue(all(c[1] is None for c in calls))
        self.assertTrue(all(c[0] in ("baidu,sogou,360search", "bing,duckduckgo,brave") for c in calls))


class TestPortableRuntimeBootstrap(unittest.TestCase):
    def test_embeddable_runtime_can_bootstrap_web_and_mcp_modules(self):
        import subprocess
        import tempfile
        rt_py = os.path.join(BASE, "runtime", "python", "python.exe")
        if not os.path.isfile(rt_py):
            self.skipTest("便携运行时未安装（CI/Linux 环境跳过）")

        with tempfile.TemporaryDirectory() as tmp:
            # 1) Web 入口用 --help 在 argparse 阶段正常退出（不启动服务、不触发网络与配置写入）
            r_web = subprocess.run(
                [rt_py, os.path.join(BASE, "web_server.py"), "--help"],
                cwd=tmp, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(r_web.returncode, 0, "web_server.py portable launch failed:\n" + r_web.stderr[-800:])

            # 2) server.py 只导入模块（不执行 main()，不触发 ensure_client_config 或 stdio 启动）
            r_mcp = subprocess.run(
                [rt_py, "-c", "import sys; sys.path.insert(0, r'%s'); import server; print('IMPORT_OK')" % BASE],
                cwd=tmp, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(r_mcp.returncode, 0, "server.py portable import failed:\n" + r_mcp.stderr[-800:])
            self.assertIn("IMPORT_OK", r_mcp.stdout)


class TestDeepSeekLLMSupport(unittest.TestCase):
    def setUp(self):
        self.p_url = mock.patch.object(web_server.config, "RESEARCH_LLM_URL", "")
        self.p_key = mock.patch.object(web_server.config, "DEEPSEEK_API_KEY", "")
        self.p_ds_model = mock.patch.object(web_server.config, "DEEPSEEK_MODEL", "deepseek-flash")
        self.p_think = mock.patch.object(web_server.config, "DEEPSEEK_THINKING", False)
        for p in (self.p_url, self.p_key, self.p_ds_model, self.p_think):
            p.start()
            self.addCleanup(p.stop)

    def test_resolve_settings_from_deepseek_api_key(self):
        import research_engine
        with mock.patch.object(web_server.config, "DEEPSEEK_API_KEY", "sk-server-key"):
            cfg = research_engine.resolve_llm_settings()
            cfg_pro = research_engine.resolve_llm_settings(model="deepseek-v4-pro", thinking=True)
        self.assertIsNotNone(cfg)
        self.assertEqual(cfg["url"], "https://api.deepseek.com/chat/completions")
        self.assertEqual(cfg["model"], "deepseek-flash")
        # 服务端有 Key 时，页面只切换模型与思考开关也应生效
        self.assertEqual(cfg_pro["model"], "deepseek-v4-pro")
        self.assertTrue(cfg_pro["thinking_enabled"])

    def test_v4_thinking_and_nonthinking_payloads(self):
        import research_engine
        captured = []

        class FakeResp:
            def raise_for_status(self):
                pass

            def json(self):
                return {"choices": [{"message": {"content": "答案 [1]"}}]}

        def fake_post(url, headers=None, json=None, timeout=None):
            captured.append((json, timeout))
            return FakeResp()

        citations = [Citation(id=1, url="https://example.com", title="来源", snippet="证据", subquery="q")]
        with mock.patch.object(research_engine.httpx, "post", side_effect=fake_post):
            ans_on, _ = research_engine._llm_answer("q", citations, {
                "url": "https://api.deepseek.com/chat/completions", "api_key": "sk-secret-999999",
                "model": "deepseek-v4-pro", "thinking_enabled": True, "timeout": 120.0,
            })
            ans_off, _ = research_engine._llm_answer("q", citations, {
                "url": "https://api.deepseek.com/chat/completions", "api_key": "sk-secret-999999",
                "model": "deepseek-flash", "thinking_enabled": False, "timeout": 60.0,
            })
        self.assertEqual(ans_on, "答案 [1]")
        self.assertEqual(ans_off, "答案 [1]")
        payload_on, timeout_on = captured[0]
        self.assertEqual(payload_on["thinking"], {"type": "enabled"})
        self.assertNotIn("temperature", payload_on)
        self.assertGreaterEqual(payload_on["max_tokens"], 2048)
        self.assertGreaterEqual(timeout_on, 120.0)

        payload_off, _ = captured[1]
        self.assertEqual(payload_off["thinking"], {"type": "disabled"})
        self.assertEqual(payload_off["temperature"], 0.2)
        self.assertEqual(payload_off["model"], "deepseek-flash")

    def test_401_failure_reason_hides_api_key(self):
        import httpx as real_httpx
        import research_engine

        req = real_httpx.Request("POST", "https://api.deepseek.com/chat/completions")
        resp = real_httpx.Response(401, json={"error": {"message": "Authentication Fails: invalid token sk-leak-123456789"}}, request=req)
        err = real_httpx.HTTPStatusError("401", request=req, response=resp)
        with mock.patch.object(research_engine.httpx, "post", side_effect=err):
            answer, warns = research_engine._llm_answer(
                "q", [Citation(id=1, url="https://example.com", title="t", snippet="s", subquery="q")],
                {"url": "https://api.deepseek.com/chat/completions", "api_key": "sk-leak-123456789", "model": "deepseek-flash", "thinking_enabled": False, "timeout": 30},
            )
        self.assertIsNone(answer)
        self.assertIn("401", warns[0])
        self.assertNotIn("sk-leak-123456789", warns[0])
        self.assertIn("***", warns[0])

    def test_llm_test_endpoint_and_key_not_leaked(self):
        app = web_server.create_web_app(_make_cfg())
        with mock.patch.object(web_server.research_engine, "test_llm_connection", return_value=(False, "连接失败：API Key 无效或未授权 (HTTP 401)", "deepseek-flash")) as m:
            async def run():
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
                    r = await c.post("/api/llm/test", json={}, headers={"X-LLM-Key": "sk-web-test-123456", "X-LLM-Model": "deepseek-flash", "X-LLM-Thinking": "1"})
                    self.assertEqual(r.status_code, 200)
                    self.assertFalse(r.json()["ok"])
                    self.assertNotIn("sk-web-test-123456", r.text)
            asyncio.run(run())
        m.assert_called_once_with("sk-web-test-123456", "deepseek-flash", True)

    def test_research_passes_llm_headers_and_filters_model_allowlist(self):
        outcome = ResearchOutcome(query="研究", llm_model="deepseek-flash")
        app = web_server.create_web_app(_make_cfg())
        with mock.patch.object(web_server.research_engine, "research", return_value=outcome) as m:
            async def run():
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
                    r = await c.post("/api/research", json={"query": "研究"}, headers={"X-LLM-Key": "sk-secret-abcdef123", "X-LLM-Model": "gpt-4o", "X-LLM-Thinking": "0"})
                    self.assertEqual(r.status_code, 200)
                    self.assertNotIn("sk-secret-abcdef123", r.text)
            asyncio.run(run())
        opts = m.call_args.kwargs.get("llm_options", {})
        self.assertEqual(opts.get("api_key"), "sk-secret-abcdef123")
        self.assertNotIn("model", opts)
        self.assertIs(opts.get("thinking"), False)


if __name__ == "__main__":
    unittest.main(verbosity=2)