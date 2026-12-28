"""Relevance-Searcher Web 页面服务（独立于 MCP stdio / streamable-http 入口）。

只复用 tools 的参数规整与底层检索/抓取/研究函数，不修改 6 个 MCP 工具契约。
所有阻塞型检索/抓取均放入线程池执行；默认内网免密（按 IP 限流），配置 WEB_TOKENS 后开启认证。
"""

from __future__ import annotations

# 便携版 Python（python312._pth）不会把脚本目录加入 sys.path，导入 bootstrap 前必须先注入项目根目录
import os  # noqa: E402
import sys  # noqa: E402

_PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
if _PROJECT_DIR not in sys.path:
    sys.path.insert(0, _PROJECT_DIR)

try:  # 包模式
    from .bootstrap import ensure_sys_path
except ImportError:  # 脚本模式
    from bootstrap import ensure_sys_path

ensure_sys_path()

import argparse  # noqa: E402
import asyncio  # noqa: E402
import dataclasses  # noqa: E402
import functools  # noqa: E402
import hashlib  # noqa: E402
import hmac  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import traceback  # noqa: E402
from contextlib import asynccontextmanager  # noqa: E402

from starlette.applications import Starlette  # noqa: E402
from starlette.concurrency import run_in_threadpool  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse  # noqa: E402
from starlette.routing import Mount, Route  # noqa: E402
from starlette.staticfiles import StaticFiles  # noqa: E402

import config  # noqa: E402
import crawler  # noqa: E402
import formatting  # noqa: E402
import research_engine  # noqa: E402
import searxng_client  # noqa: E402
import searxng_runtime  # noqa: E402
import tools  # noqa: E402
import webpage  # noqa: E402
from http_server import SlidingWindowRateLimiter  # noqa: E402
from pipeline import SCIENCE_ENGINES, searcher  # noqa: E402

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "web_static")

REGIONS = ("cn-zh", "us-en", "wt-wt")
TIME_RANGES = ("24h", "7d", "30d")
ENGINES_RE = re.compile(r"^[a-zA-Z0-9_,\s-]*$")
FETCH_ERROR_PREFIXES = ("抓取失败", "无效 URL", "未能从")


def _json_error(status: int, code: str, message: str = "") -> JSONResponse:
    payload = {"error": code}
    if message:
        payload["message"] = message
    return JSONResponse(payload, status_code=status)


def _clamp_int(value, low: int, high: int, default: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    return min(max(n, low), high)


def _opt_choice(value, choices: tuple[str, ...], default: str | None = None) -> str | None:
    return value if value in choices else default


async def _read_json_object(request: Request) -> tuple[dict | None, JSONResponse | None]:
    try:
        raw = await request.json()
    except Exception:
        return None, _json_error(400, "invalid_json", "请求体必须是合法的 JSON。")
    if not isinstance(raw, dict):
        return None, _json_error(400, "invalid_json", "请求体必须是 JSON 对象。")
    return raw, None


def _fetch_items_sync(urls: list[str], max_chars: int, start_index: int, fmt: str) -> list[dict]:
    items = []
    for u in urls:
        try:
            text = webpage.fetch_page_text(u, max_chars, start_index, fmt)
        except Exception as exc:
            text = f"抓取失败：{type(exc).__name__}: {exc}"
        items.append({
            "url": u,
            "text": text,
            "ok": not text.startswith(FETCH_ERROR_PREFIXES),
        })
    return items


def _prepare_search_params(body: dict, cfg):
    query = str(body.get("query") or "").strip()
    if not query:
        return None, _json_error(400, "invalid_query", "请输入搜索关键词。")
    if len(query) > 500:
        return None, _json_error(400, "invalid_query", "关键词过长（上限 500 字符）。")

    region = _opt_choice(body.get("region"), REGIONS, "cn-zh")
    time_range = _opt_choice(body.get("time_range"), TIME_RANGES, None)
    engines = body.get("engines") or None
    if engines:
        engines = str(engines).strip() or None
    if engines and (len(engines) > 200 or not ENGINES_RE.match(engines)):
        return None, _json_error(400, "invalid_engines", "引擎名只能包含字母、数字、逗号、连字符与空格。")

    default_n = _clamp_int(body.get("max_results"), 1, 1000, cfg.WEB_DEFAULT_MAX_RESULTS)
    max_results = _clamp_int(default_n, 1, max(1, cfg.WEB_SEARCH_MAX_RESULTS), cfg.WEB_DEFAULT_MAX_RESULTS)
    args = tools.normalize_search_args(
        max_results=max_results,
        category=body.get("category", "general"),
        engines=engines,
        time_range=time_range,
        dedup=body.get("dedup", True),
        rewrite=body.get("rewrite", False),
        sort_by=body.get("sort_by", "relevance"),
        include_domains=body.get("include_domains"),
        exclude_domains=body.get("exclude_domains"),
        max_per_domain=body.get("max_per_domain"),
    )
    args["max_results"] = max_results
    return {"query": query, "region": region, "args": args}, None


def _run_search_sync(params: dict, progress_cb=None) -> dict:
    args = params["args"]
    kwargs = dict(
        max_results=args["max_results"],
        region=params["region"],
        categories=args["categories"],
        engines=args["engines"],
        time_range=args["time_range"],
        dedup=args["dedup"],
        rewrite=args["rewrite"],
        sort_by=args["sort_by"],
        include_domains=args["include_domains"],
        exclude_domains=args["exclude_domains"],
        max_per_domain=args["max_per_domain"],
    )
    if progress_cb is not None:
        kwargs["progress_cb"] = progress_cb
    started = time.monotonic()
    outcome = searcher.search_outcome(params["query"], **kwargs)
    elapsed_ms = int((time.monotonic() - started) * 1000)
    warning_md = formatting.format_warning(outcome.errors)
    if outcome.results:
        llm_md = formatting.format_as_context(outcome.results, heading=args["heading"]) + warning_md
    else:
        llm_md = f"未找到与「{params['query']}」相关的结果。" + warning_md
    return {
        "query": params["query"],
        "results": outcome.results,
        "count": len(outcome.results),
        "llm_markdown": llm_md,
        "errors": outcome.errors,
        "backends": outcome.backends,
        "cache_hit": outcome.cache_hit,
        "elapsed_ms": elapsed_ms,
    }


def _prepare_research_params(body: dict, cfg):
    query = str(body.get("query") or "").strip()
    if not query:
        return None, _json_error(400, "invalid_query", "请输入研究问题。")
    if len(query) > 1000:
        return None, _json_error(400, "invalid_query", "问题过长（上限 1000 字符）。")
    args = tools.normalize_research_args(
        body.get("max_sources", 5),
        body.get("max_chars", config.RESEARCH_EVIDENCE_CHARS),
        body.get("max_subqueries", 5),
        body.get("category", "general"),
    )
    params = {
        "query": query,
        "args": args,
        "region": _opt_choice(body.get("region"), REGIONS, "cn-zh"),
        "time_range": _opt_choice(body.get("time_range"), TIME_RANGES, None),
        "include_domains": tools._split_domains(body.get("include_domains")),
        "exclude_domains": tools._split_domains(body.get("exclude_domains")),
    }
    return params, None


def _llm_overrides_from_headers(request: Request) -> dict:
    """从请求头提取浏览器端 LLM 覆盖参数；key 只在内存中透传，不写日志、不入返回值。"""
    key = (request.headers.get("x-llm-key") or "").strip()[:300]
    model = (request.headers.get("x-llm-model") or "").strip()
    if model not in research_engine.DEEPSEEK_MODELS:
        model = ""
    thinking_raw = (request.headers.get("x-llm-thinking") or "").strip().lower()
    out = {}
    if key:
        out["api_key"] = key
    if model:
        out["model"] = model
    if thinking_raw in ("1", "true"):
        out["thinking"] = True
    elif thinking_raw in ("0", "false"):
        out["thinking"] = False
    return out


def _run_research_sync(params: dict, cfg, progress_cb=None, llm_overrides: dict | None = None) -> dict:
    args = params["args"]
    kwargs = dict(
        max_sources=args["max_sources"],
        max_subqueries=args["max_subqueries"],
        evidence_chars=args["max_chars"],
        region=params["region"],
        category=args["category"],
        time_range=params["time_range"],
        include_domains=params["include_domains"],
        exclude_domains=params["exclude_domains"],
    )
    if progress_cb is not None:
        kwargs["progress_cb"] = progress_cb
    if llm_overrides:
        kwargs["llm_options"] = llm_overrides
    started = time.monotonic()
    outcome = research_engine.research(params["query"], **kwargs)
    payload = dataclasses.asdict(outcome)
    payload["markdown"] = research_engine.render(outcome)
    payload["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    payload["llm_configured"] = bool(outcome.llm_model)
    return payload


def _sse_frame(event: str, data) -> bytes:
    payload = json.dumps(data, ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n".encode("utf-8")


async def _sse_stream(request: Request, runner, on_close=None):
    """把同步 worker 的 progress_cb 回调桥接为 SSE 事件流；结束前发送 result 事件。

    runner(push_cb) 在线程池中执行并返回最终结果字典。
    """
    queue: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def push_cb(event: str, data: dict) -> None:
        try:
            loop.call_soon_threadsafe(queue.put_nowait, (event, data))
        except RuntimeError:
            pass  # 客户端断开后 loop 已关闭

    async def pump():
        try:
            task = asyncio.create_task(run_in_threadpool(runner, push_cb))
            try:
                while True:
                    get_task = asyncio.create_task(queue.get())
                    done, _ = await asyncio.wait({get_task, task}, timeout=5.0, return_when=asyncio.FIRST_COMPLETED)
                    if get_task in done:
                        evt, data = get_task.result()
                        yield _sse_frame(evt, data)
                        continue
                    get_task.cancel()
                    if task in done:
                        while not queue.empty():
                            evt, data = queue.get_nowait()
                            yield _sse_frame(evt, data)
                        try:
                            final = task.result()
                            yield _sse_frame("result", final)
                        except Exception:
                            traceback.print_exc(file=sys.stderr)
                            yield _sse_frame("error", {"error": "internal_error", "message": "检索服务内部错误，请稍后重试。"})
                        return
                    # 5s 心跳 + 检查浏览器是否已关闭/取消
                    yield b": keepalive\n\n"
                    try:
                        if await request.is_disconnected():
                            task.cancel()
                            return
                    except Exception:
                        pass
            finally:
                if not task.done():
                    task.cancel()
        finally:
            if on_close is not None:
                try:
                    on_close()
                except Exception:
                    pass

    return StreamingResponse(
        pump(),
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


def _check_engines_config() -> None:
    """校验 science 引擎名并写 stderr（不 import server，避免拖入 FastMCP 注册）。"""
    if config.SEARCH_MODE == "direct":
        return
    names = [n.strip() for n in SCIENCE_ENGINES.split(",") if n.strip()]
    names.append("bing")
    missing = searxng_client.validate_engine_names(names, config.SEARXNG_SETTINGS)
    if missing:
        print(
            f"[web] SearXNG settings 中缺少引擎：{', '.join(missing)}；这些名字会被静默忽略",
            file=sys.stderr,
        )


class WebAuthRateLimitMiddleware:
    """只拦截 /api/* 的纯 ASGI 中间件：可选 token 认证 + 普通/重型分档限流 + 安全错误兜底。"""

    def __init__(
        self,
        app,
        tokens: list[str] | None = None,
        rate_limit_rpm: int = 120,
        heavy_rate_limit_rpm: int = 10,
    ):
        self.app = app
        self.tokens = [t for t in (tokens or []) if t]
        self.rate_limiter = (
            SlidingWindowRateLimiter(rate_limit_rpm) if rate_limit_rpm and rate_limit_rpm > 0 else None
        )
        self.heavy_limiter = (
            SlidingWindowRateLimiter(heavy_rate_limit_rpm)
            if heavy_rate_limit_rpm and heavy_rate_limit_rpm > 0
            else None
        )

    @property
    def auth_required(self) -> bool:
        return bool(self.tokens)

    def _authenticate(self, scope) -> str | None:
        """返回限流租户 key；开启认证且校验失败时返回 None。"""
        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])
        }
        if self.tokens:
            presented = ""
            auth = headers.get("authorization", "")
            if auth.lower().startswith("bearer "):
                presented = auth[7:].strip()
            elif headers.get("x-api-key"):
                presented = headers["x-api-key"].strip()
            for token in self.tokens:
                if presented and hmac.compare_digest(presented, token):
                    return "tok:" + hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
            return None
        client = scope.get("client") or ("unknown", 0)
        return f"ip:{client[0]}"

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if not path.startswith("/api/"):
            await self.app(scope, receive, send)
            return

        tenant = self._authenticate(scope)
        if tenant is None:
            resp = JSONResponse(
                {"error": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="web"'},
            )
            await resp(scope, receive, send)
            return

        limited = (
            self.rate_limiter is not None and not self.rate_limiter.allow(tenant)
        ) or (
            self.heavy_limiter is not None
            and path in ("/api/research", "/api/research/stream", "/api/crawl")
            and not self.heavy_limiter.allow(tenant)
        )
        if limited:
            resp = JSONResponse(
                {"error": "rate_limited", "message": "请求过于频繁，请稍后再试。"},
                status_code=429,
                headers={"Retry-After": "60"},
            )
            await resp(scope, receive, send)
            return

        started = False

        async def tracked_send(message):
            nonlocal started
            if message.get("type") == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracked_send)
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            if not started:
                resp = JSONResponse({"error": "internal_error"}, status_code=500)
                await resp(scope, receive, send)


def _safe_route(handler):
    """路由级异常兜底：记录堆栈到 stderr，向客户端只返回通用 JSON 500（不重新抛出，避免空响应）。"""
    @functools.wraps(handler)
    async def wrapped(request: Request):
        try:
            return await handler(request)
        except Exception:
            traceback.print_exc(file=sys.stderr)
            return _json_error(500, "internal_error")
    return wrapped


def create_web_app(config_module=None) -> Starlette:
    cfg = config_module or config
    tokens = list(getattr(cfg, "WEB_TOKENS", []))
    web_host = getattr(cfg, "WEB_HOST", "127.0.0.1")

    heavy_sem = threading.BoundedSemaphore(max(1, int(cfg.WEB_MAX_CONCURRENT_HEAVY)))

    @asynccontextmanager
    async def lifespan(app):
        app.state.auth_required = bool(tokens)
        # 本地 Windows 下自动拉起/复用 SearXNG（内部受 SEARXNG_AUTOSTART 与 8888 健康探测约束）
        # 绝不调用 client_config.ensure_client_config()，不触碰 MCP 客户端配置
        if getattr(cfg, "SEARCH_MODE", "searxng") != "direct":
            await run_in_threadpool(searxng_runtime.ensure_running)
        try:
            await run_in_threadpool(_check_engines_config)
        except Exception as exc:
            print(f"[web] 引擎配置检查跳过：{exc}", file=sys.stderr)
        if not tokens and web_host not in ("127.0.0.1", "localhost", "::1"):
            print(
                f"[web] 提示：当前监听 {web_host} 且未设置 WEB_TOKENS，内网任何人均可免密使用"
                "（含网页抓取接口）；如需令牌保护请配置 WEB_TOKENS 后重启。",
                file=sys.stderr,
            )
        yield

    # ── 状态 ──

    async def healthz(request: Request):
        return JSONResponse({"status": "ok"})

    async def status(request: Request):
        searxng_ready = await run_in_threadpool(searxng_runtime.is_ready)
        server_llm = research_engine.resolve_llm_settings()
        return JSONResponse({
            "status": "ok",
            "auth_required": bool(tokens),
            "search_mode": getattr(cfg, "SEARCH_MODE", "searxng"),
            "searxng_ready": searxng_ready,
            "searxng_url": cfg.SEARXNG_URL,
            "backends": cfg.SEARCH_BACKENDS,
            "default_max_results": cfg.WEB_DEFAULT_MAX_RESULTS,
            "max_results_limit": cfg.WEB_SEARCH_MAX_RESULTS,
            "llm_configured": bool(server_llm),
            "llm_model": server_llm["model"] if server_llm else "",
            "llm_provider": "deepseek",
        })

    async def api_llm_test(request: Request):
        overrides = _llm_overrides_from_headers(request)
        # 允许请求体补充 key/model（非必需）
        try:
            body = await request.json()
            if isinstance(body, dict):
                if not overrides.get("api_key") and isinstance(body.get("api_key"), str):
                    overrides["api_key"] = body["api_key"].strip()[:300]
                if not overrides.get("model") and body.get("model") in research_engine.DEEPSEEK_MODELS:
                    overrides["model"] = body["model"]
        except Exception:
            pass
        ok, message, model_used = await run_in_threadpool(
            research_engine.test_llm_connection,
            overrides.get("api_key"),
            overrides.get("model"),
            overrides.get("thinking"),
        )
        # 显式断言响应中绝不包含用户传入的 key
        api_key_used = overrides.get("api_key", "")
        if api_key_used and api_key_used in message:
            message = message.replace(api_key_used, "***")
        return JSONResponse({"ok": ok, "message": message, "model": model_used})

    # ── 搜索 ──

    async def api_search(request: Request):
        body, err = await _read_json_object(request)
        if err:
            return err
        params, err = _prepare_search_params(body, cfg)
        if err:
            return err
        payload = await run_in_threadpool(_run_search_sync, params, None)
        return JSONResponse(payload)

    async def api_search_stream(request: Request):
        body, err = await _read_json_object(request)
        if err:
            return err
        params, err = _prepare_search_params(body, cfg)
        if err:
            return err
        return await _sse_stream(request, lambda push: _run_search_sync(params, push))

    async def api_search_multi(request: Request):
        body, err = await _read_json_object(request)
        if err:
            return err
        raw_queries = body.get("queries")
        if isinstance(raw_queries, str):
            raw_queries = raw_queries.splitlines()
        if not isinstance(raw_queries, list):
            return _json_error(400, "invalid_queries", "queries 必须是字符串数组。")
        limit_q = max(1, int(cfg.WEB_MULTI_MAX_QUERIES))
        cleaned = [str(q).strip() for q in raw_queries if str(q).strip()][:limit_q]
        cleaned = [q for q in cleaned if len(q) <= 500]
        if not cleaned:
            return _json_error(400, "invalid_queries", "请至少输入一个有效关键词。")

        region = _opt_choice(body.get("region"), REGIONS, "cn-zh")
        time_range = _opt_choice(body.get("time_range"), TIME_RANGES, None)
        engines = body.get("engines") or None
        if engines:
            engines = str(engines).strip() or None
        if engines and (len(engines) > 200 or not ENGINES_RE.match(engines)):
            return _json_error(400, "invalid_engines", "引擎名格式不合法。")

        args = tools.normalize_multi_args(
            max_results=body.get("max_results", 5),
            engines=engines,
            time_range=time_range,
            rewrite=body.get("rewrite", False),
            include_domains=body.get("include_domains"),
            exclude_domains=body.get("exclude_domains"),
            max_per_domain=body.get("max_per_domain"),
        )
        started = time.monotonic()
        outcomes = await run_in_threadpool(
            searcher.search_multi_outcomes,
            cleaned,
            max_results=args["max_results"],
            region=region,
            engines=args["engines"],
            time_range=args["time_range"],
            rewrite=args["rewrite"],
            include_domains=args["include_domains"],
            exclude_domains=args["exclude_domains"],
            max_per_domain=args["max_per_domain"],
        )
        groups = []
        for q, out in zip(cleaned, outcomes):
            md = (formatting.format_as_context(out.results, heading=f"搜索结果：「{q}」") + formatting.format_warning(out.errors)) if out.results else f"## {q}\n（无结果）"
            groups.append({
                "query": q,
                "results": out.results,
                "count": len(out.results),
                "errors": out.errors,
                "cache_hit": out.cache_hit,
                "llm_markdown": md,
            })
        return JSONResponse({
            "groups": groups,
            "count": sum(g["count"] for g in groups),
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        })

    # ── 抓取与爬取 ──

    async def api_fetch(request: Request):
        body, err = await _read_json_object(request)
        if err:
            return err
        raw_url = body.get("url")
        if isinstance(raw_url, str):
            raw_urls = [raw_url]
        elif isinstance(raw_url, list):
            raw_urls = [str(u) for u in raw_url]
        else:
            raw_urls = []
        urls = []
        for u in raw_urls:
            u = u.strip()
            if not webpage.is_http_url(u):
                return _json_error(400, "invalid_url", f"无效 URL（仅支持 http/https）：{u[:80]}")
            if u not in urls:
                urls.append(u)
        truncated = len(urls) > config.FETCH_MAX_URLS
        urls = urls[: config.FETCH_MAX_URLS]
        if not urls:
            return _json_error(400, "invalid_url", "请输入至少一个 URL。")

        args = tools.normalize_fetch_args(
            body.get("max_chars", config.FETCH_MAX_CHARS),
            body.get("start_index", 0),
            body.get("format", "text"),
        )
        started = time.monotonic()
        items = await run_in_threadpool(
            _fetch_items_sync, urls, args["max_chars"], args["start_index"], args["format"]
        )
        return JSONResponse({
            "items": items,
            "count": len(items),
            "truncated_urls": truncated,
            "max_chars": args["max_chars"],
            "start_index": args["start_index"],
            "format": args["format"],
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        })

    async def api_crawl(request: Request):
        if not heavy_sem.acquire(blocking=False):
            return _json_error(429, "busy", "爬取/研究任务并发已满，请稍后再试。")
        try:
            body, err = await _read_json_object(request)
            if err:
                return err
            url = str(body.get("url") or "").strip()
            if not webpage.is_http_url(url):
                return _json_error(400, "invalid_url", "请输入有效的 http/https 入口 URL。")
            args = tools.normalize_crawl_args(
                body.get("max_pages", 5),
                body.get("max_depth", 1),
                body.get("max_chars", config.FETCH_MAX_CHARS),
                body.get("format", "markdown"),
            )
            started = time.monotonic()
            results = await run_in_threadpool(
                crawler.crawl,
                url,
                max_pages=args["max_pages"],
                max_depth=args["max_depth"],
                max_chars=args["max_chars"],
                format=args["format"],
            )
            items = [{"url": r.get("url", ""), "text": r.get("text", "")} for r in (results or [])]
            return JSONResponse({
                "items": items,
                "count": len(items),
                "max_depth": args["max_depth"],
                "max_pages": args["max_pages"],
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            })
        finally:
            heavy_sem.release()

    # ── 研究 ──

    async def api_research(request: Request):
        body, err = await _read_json_object(request)
        if err:
            return err
        params, err = _prepare_research_params(body, cfg)
        if err:
            return err
        if not heavy_sem.acquire(blocking=False):
            return _json_error(429, "busy", "爬取/研究任务并发已满，请稍后再试。")
        overrides = _llm_overrides_from_headers(request)
        try:
            payload = await run_in_threadpool(_run_research_sync, params, cfg, None, overrides)
            return JSONResponse(payload)
        finally:
            heavy_sem.release()

    async def api_research_stream(request: Request):
        body, err = await _read_json_object(request)
        if err:
            return err
        params, err = _prepare_research_params(body, cfg)
        if err:
            return err
        overrides = _llm_overrides_from_headers(request)
        if not heavy_sem.acquire(blocking=False):
            return _json_error(429, "busy", "爬取/研究任务并发已满，请稍后再试。")
        return await _sse_stream(
            request,
            lambda push: _run_research_sync(params, cfg, push, overrides),
            on_close=heavy_sem.release,
        )

    # ── 静态页面 ──

    async def index(request: Request):
        return FileResponse(
            os.path.join(STATIC_DIR, "index.html"),
            headers={"Cache-Control": "no-cache"},
        )

    routes = [
        Route("/", index, methods=["GET"]),
        Route("/healthz", healthz, methods=["GET"]),
        Route("/api/status", _safe_route(status), methods=["GET"]),
        Route("/api/llm/test", _safe_route(api_llm_test), methods=["POST"]),
        Route("/api/search", _safe_route(api_search), methods=["POST"]),
        Route("/api/search/stream", _safe_route(api_search_stream), methods=["POST"]),
        Route("/api/search/multi", _safe_route(api_search_multi), methods=["POST"]),
        Route("/api/fetch", _safe_route(api_fetch), methods=["POST"]),
        Route("/api/crawl", _safe_route(api_crawl), methods=["POST"]),
        Route("/api/research", _safe_route(api_research), methods=["POST"]),
        Route("/api/research/stream", _safe_route(api_research_stream), methods=["POST"]),
        Mount("/static", app=StaticFiles(directory=STATIC_DIR), name="static"),
    ]
    inner = Starlette(routes=routes, lifespan=lifespan)
    return WebAuthRateLimitMiddleware(
        inner,
        tokens=tokens,
        rate_limit_rpm=cfg.WEB_RATE_LIMIT_RPM,
        heavy_rate_limit_rpm=cfg.WEB_HEAVY_RPM,
    )


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="Relevance-Searcher Web 页面服务")
    parser.add_argument("--host", default=None, help="监听地址（默认取 WEB_HOST）")
    parser.add_argument("--port", type=int, default=None, help="监听端口（默认取 WEB_PORT，兼容 PORT 环境变量）")
    args = parser.parse_args()

    host = args.host or config.WEB_HOST
    env_port = os.getenv("PORT", "").strip()
    default_port = int(env_port) if env_port.isdigit() else config.WEB_PORT
    port = args.port or default_port

    app = create_web_app(config)
    uvicorn_config = uvicorn.Config(app, host=host, port=port, log_level="info")
    print(f"[web] Relevance-Searcher Web 服务启动中：http://{host}:{port}", file=sys.stderr)
    uvicorn.Server(uvicorn_config).run()


if __name__ == "__main__":
    main()
