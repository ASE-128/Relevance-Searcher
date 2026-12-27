# -*- coding: utf-8 -*-
"""P3 离线测试：认证/多租户限流、6 工具结构化输出 schema、Registry 元数据、评估门禁与 HTTP smoke。"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import threading
import time
import unittest
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import bootstrap  # noqa: F401,E402
import httpx  # noqa: E402
import jsonschema  # noqa: E402
import uvicorn  # noqa: E402

import http_server  # noqa: E402
import server  # noqa: E402
from scripts.eval_nightly import evaluate_gate, run_evaluation  # noqa: E402


async def _dummy_ok(scope, receive, send):
    body = b'{"ok":true}'
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
    await send({"type": "http.response.body", "body": body})


async def _dummy_crash(scope, receive, send):
    raise RuntimeError(f"boom at {BASE}\\secret\\config.py")


def _run(coro):
    return asyncio.run(coro)


class TestP3AuthAndRateLimit(unittest.TestCase):
    def _client(self, app):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    def test_rejects_missing_and_invalid_token_without_path_leak(self):
        app = http_server.MCPAuthRateLimitMiddleware(_dummy_ok, tokens=["good-token"])

        async def run():
            async with self._client(app) as c:
                for headers in ({}, {"Authorization": "Bearer bad"}):
                    r = await c.post("/mcp", json={}, headers=headers)
                    assert r.status_code == 401, r.text
                    assert r.json() == {"error": "unauthorized"}
                    assert BASE not in r.text and ".py" not in r.text

        _run(run())

    def test_accepts_bearer_and_x_api_key_and_separates_tenant_quotas(self):
        app = http_server.MCPAuthRateLimitMiddleware(
            _dummy_ok, tokens=["tok-a", "tok-b"], rate_limit_rpm=2
        )

        async def run():
            async with self._client(app) as c:
                assert (await c.get("/healthz")).status_code == 200
                for _ in range(2):
                    r = await c.get("/mcp", headers={"Authorization": "Bearer tok-a"})
                    assert r.status_code == 200
                limited = await c.get("/mcp", headers={"Authorization": "Bearer tok-a"})
                assert limited.status_code == 429
                assert limited.json() == {"error": "rate_limited"}
                # 另一租户配额独立，不受 tok-a 超限影响
                other = await c.get("/mcp", headers={"X-API-Key": "tok-b"})
                assert other.status_code == 200
                # healthz 不计入配额
                assert (await c.get("/healthz")).status_code == 200

        _run(run())

    def test_internal_error_response_does_not_leak_internal_paths(self):
        app = http_server.MCPAuthRateLimitMiddleware(_dummy_crash, tokens=["tok-a"])

        async def run():
            async with self._client(app) as c:
                r = await c.get("/mcp", headers={"Authorization": "Bearer tok-a"})
                assert r.status_code == 500
                assert r.json() == {"error": "internal_error"}
                assert BASE not in r.text and "secret" not in r.text

        _run(run())


class TestP3ToolContractsAndRegistry(unittest.TestCase):
    def test_six_tools_output_schema_and_structured_content(self):
        async def run():
            tools = await server.mcp.list_tools()
            self.assertEqual(len(tools), 6)
            schema_map = {t.name: t.outputSchema for t in tools}
            for t in tools:
                self.assertIsNotNone(t.outputSchema)
                self.assertEqual(t.outputSchema.get("type"), "object")
                self.assertIsNotNone(t.annotations)
                self.assertTrue(t.annotations.readOnlyHint)
                self.assertFalse(t.annotations.destructiveHint)

            cases = [
                ("web_search", {"query": "q"}, "tools.web_search"),
                ("search_multi", {"queries": ["q"]}, "tools.search_multi"),
                ("search_format", {"query": "q"}, "tools.search_format"),
                ("fetch", {"url": "https://example.com"}, "tools.fetch"),
                ("crawl", {"url": "https://example.com"}, "tools.crawl"),
                ("research", {"query": "q"}, "tools.research"),
            ]
            for name, args, target in cases:
                with mock.patch(f"server.{target}", return_value="fixture output"):
                    content, structured = await server.mcp.call_tool(name, args)
                jsonschema.validate(instance=structured, schema=schema_map[name])
                self.assertEqual(structured, {"result": "fixture output"})
                self.assertTrue(content)

        _run(run())

    def test_server_json_valid_against_official_schema(self):
        with open(os.path.join(BASE, "tests/fixtures/server-2025-12-11.schema.json"), encoding="utf-8") as f:
            schema = json.load(f)
        with open(os.path.join(BASE, "server.json"), encoding="utf-8") as f:
            data = json.load(f)
        cls = jsonschema.validators.validator_for(schema)
        cls(schema, format_checker=jsonschema.FormatChecker()).validate(data)
        self.assertEqual(data["packages"][0]["transport"]["type"], "streamable-http")


class TestP3EvalGate(unittest.TestCase):
    def test_ndcg_drop_threshold_boundary(self):
        base = {"ndcg@10": 0.40}
        # 0.40 -> 0.38 恰好下降 5%，不算“超过 5%”
        ok = evaluate_gate({"ndcg@10": 0.38, "p95_latency_ms": 900}, base, 0.05, 15000)
        self.assertTrue(ok["ok"], ok)
        # 下降 7.5% 失败
        bad = evaluate_gate({"ndcg@10": 0.37, "p95_latency_ms": 900}, base, 0.05, 15000)
        self.assertFalse(bad["ok"])
        self.assertTrue(any("nDCG" in m for m in bad["failures"]))

    def test_p95_latency_threshold_and_missing_latency(self):
        base = {"ndcg@10": 0.40}
        self.assertTrue(evaluate_gate({"ndcg@10": 0.40, "p95_latency_ms": 15000}, base)["ok"])
        over = evaluate_gate({"ndcg@10": 0.40, "p95_latency_ms": 15001}, base)
        self.assertFalse(over["ok"])
        missing = evaluate_gate({"ndcg@10": 0.40}, base)
        self.assertFalse(missing["ok"])

    def test_run_evaluation_with_injected_search(self):
        cases = [
            {"query": "q1", "graded_urls": {"https://a.example/": 3}},
            {"query": "q2", "graded_urls": {"https://b.example/": 3}},
        ]

        def fake_search(case):
            if case["query"] == "q2":
                raise RuntimeError("backend down")
            return [{"url": "https://a.example/"}]

        report = run_evaluation(cases, search_fn=fake_search)
        self.assertEqual(report["count"], 2)
        self.assertEqual(report["error_queries"], 1)
        self.assertGreaterEqual(report["p95_latency_ms"], 0)
        self.assertTrue(all(r["latency_ms"] >= 0 for r in report["rows"]))
        self.assertIn("ndcg@10", report)

    def test_report_only_vs_enforced_gate_exit_codes(self):
        import tempfile
        from scripts import eval_nightly

        fake_report = {"count": 1, "ndcg@10": 0.1, "mrr": 0.1, "recall@20": 0.1, "p95_latency_ms": 100, "rows": []}
        with tempfile.TemporaryDirectory() as tmp:
            base_p = os.path.join(tmp, "base.json")
            out_p = os.path.join(tmp, "report.json")
            with open(base_p, "w", encoding="utf-8") as f:
                json.dump({"ndcg@10": 0.5}, f)

            with mock.patch.object(eval_nightly, "load_cases", return_value=[{"query": "q"}]), \
                 mock.patch.object(eval_nightly, "run_evaluation", return_value=dict(fake_report)), \
                 mock.patch.object(sys, "argv", ["eval_nightly.py", "--baseline", base_p, "--output", out_p, "--report-only"]):
                self.assertEqual(eval_nightly.main(), 0)
            saved = json.load(open(out_p, encoding="utf-8"))
            self.assertFalse(saved["gate"]["ok"])
            self.assertTrue(saved["gate"]["failures"])

            with mock.patch.object(eval_nightly, "load_cases", return_value=[{"query": "q"}]), \
                 mock.patch.object(eval_nightly, "run_evaluation", return_value=dict(fake_report)), \
                 mock.patch.object(sys, "argv", ["eval_nightly.py", "--baseline", base_p, "--output", out_p]):
                self.assertEqual(eval_nightly.main(), 1)


class TestP3MainTransportSelection(unittest.TestCase):
    def test_stdio_main_keeps_original_startup_sequence(self):
        with mock.patch.object(server.config, "MCP_TRANSPORT", "stdio"), \
             mock.patch.object(server.client_config, "ensure_client_config") as cc, \
             mock.patch.object(server.searxng_runtime, "ensure_running") as sr, \
             mock.patch.object(server, "_warn_engine_config"), \
             mock.patch.object(server.mcp, "run") as run:
            server.main()
        cc.assert_called_once()
        sr.assert_called_once()
        run.assert_called_once_with(transport="stdio")

    def test_http_main_does_not_touch_local_client_config_or_windows_searxng(self):
        with mock.patch.object(server.config, "MCP_TRANSPORT", "streamable-http"), \
             mock.patch.object(server.client_config, "ensure_client_config") as cc, \
             mock.patch.object(server.searxng_runtime, "ensure_running") as sr, \
             mock.patch.object(server, "_warn_engine_config"), \
             mock.patch("http_server.run_http") as rh:
            server.main()
        cc.assert_not_called()
        sr.assert_not_called()
        rh.assert_called_once_with(server.mcp, server.config)


class TestP3StreamableHTTPSmoke(unittest.TestCase):
    def test_mcp_client_smoke_over_streamable_http(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()

        app = http_server.create_http_app(
            server.mcp, tokens=["smoke-secret"], rate_limit_rpm=600
        )
        cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        srv = uvicorn.Server(cfg)
        thread = threading.Thread(target=srv.run, daemon=True)
        thread.start()
        try:
            deadline = time.time() + 15
            while not srv.started and time.time() < deadline:
                time.sleep(0.05)
            self.assertTrue(srv.started, "uvicorn did not start in time")

            async def run():
                url = f"http://127.0.0.1:{port}/mcp"
                async with httpx.AsyncClient() as raw:
                    denied = await raw.post(
                        url,
                        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                    )
                    self.assertEqual(denied.status_code, 401)
                    self.assertNotIn(BASE, denied.text)
                    self.assertEqual((await raw.get(f"http://127.0.0.1:{port}/healthz")).status_code, 200)

                async with streamablehttp_client(
                    url, headers={"Authorization": "Bearer smoke-secret"}
                ) as (read, write, _):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        listed = await session.list_tools()
                        self.assertEqual(len(listed.tools), 6)
                        res = await session.call_tool("web_search", {"query": "   "})
                        schema = next(
                            t.outputSchema for t in listed.tools if t.name == "web_search"
                        )
                        jsonschema.validate(instance=res.structuredContent, schema=schema)
                        self.assertFalse(res.isError)

            asyncio.run(run())
        finally:
            srv.should_exit = True
            thread.join(timeout=10)


if __name__ == "__main__":
    unittest.main(verbosity=2)
