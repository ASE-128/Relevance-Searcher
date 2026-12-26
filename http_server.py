"""Streamable HTTP 传输：Bearer / X-API-Key 认证、按租户滑动窗口限流与安全错误响应。

只在 MCP_TRANSPORT=streamable-http 时启用；stdio 路径不经过本模块。
所有拒绝/限流/内部错误响应均为不含内部路径与异常栈的通用 JSON。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from collections import deque

WINDOW_SECONDS = 60.0


class SlidingWindowRateLimiter:
    """按租户 key 隔离的内存滑动窗口限流器（线程安全）。"""

    def __init__(self, max_requests: int, window_seconds: float = WINDOW_SECONDS):
        self.max_requests = max(1, int(max_requests))
        self.window_seconds = float(window_seconds)
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else now
        cutoff = ts - self.window_seconds
        with self._lock:
            bucket = self._hits.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                return False
            bucket.append(ts)
            return True


def _json_response(status: int, payload: dict, extra_headers: list[tuple[bytes, bytes]] | None = None):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = [
        (b"content-type", b"application/json; charset=utf-8"),
        (b"content-length", str(len(body)).encode("ascii")),
    ] + (extra_headers or [])

    async def send_response(send):
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    return send_response


class MCPAuthRateLimitMiddleware:
    """纯 ASGI 中间件：保留内层 Starlette 的 lifespan，支持多 token 多租户。"""

    def __init__(
        self,
        app,
        tokens: list[str] | None = None,
        rate_limit_rpm: int = 60,
        allow_unauthenticated: bool = False,
    ):
        self.app = app
        self.tokens = [t for t in (tokens or []) if t]
        self.allow_unauthenticated = bool(allow_unauthenticated)
        self.rate_limiter = (
            SlidingWindowRateLimiter(rate_limit_rpm) if rate_limit_rpm and rate_limit_rpm > 0 else None
        )

    def _tenant(self, scope) -> str | None:
        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])
        }
        presented = ""
        auth = headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            presented = auth[7:].strip()
        elif headers.get("x-api-key"):
            presented = headers["x-api-key"].strip()

        for token in self.tokens:
            if presented and hmac.compare_digest(presented, token):
                return "tok:" + hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]

        if not self.tokens and self.allow_unauthenticated:
            client = scope.get("client") or ("unknown", 0)
            return f"ip:{client[0]}"
        return None

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if scope.get("path") == "/healthz" and scope.get("method") == "GET":
            await _json_response(200, {"status": "ok"})(send)
            return

        tenant = self._tenant(scope)
        if tenant is None:
            await _json_response(
                401,
                {"error": "unauthorized"},
                [(b"www-authenticate", b'Bearer realm="mcp"')],
            )(send)
            return

        if self.rate_limiter is not None and not self.rate_limiter.allow(tenant):
            await _json_response(
                429,
                {"error": "rate_limited"},
                [(b"retry-after", b"60")],
            )(send)
            return

        started = False

        async def tracked_send(message):
            nonlocal started
            if message.get("type") == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracked_send)
        except Exception:
            # 不向客户端暴露异常消息或服务器内部路径；响应未开始时才改写为通用 500
            if not started:
                await _json_response(500, {"error": "internal_error"})(send)


def create_http_app(
    mcp_instance,
    tokens: list[str] | None = None,
    rate_limit_rpm: int = 60,
    allow_unauthenticated: bool = False,
):
    """构建带认证与限流的 FastMCP Streamable HTTP ASGI 应用。"""
    inner = mcp_instance.streamable_http_app()
    return MCPAuthRateLimitMiddleware(
        inner,
        tokens=tokens,
        rate_limit_rpm=rate_limit_rpm,
        allow_unauthenticated=allow_unauthenticated,
    )


def run_http(mcp_instance, config_module) -> None:
    """以 uvicorn 启动 Streamable HTTP 服务；未配置 token 时默认拒绝启动。"""
    import sys
    import uvicorn

    if not config_module.MCP_HTTP_TOKENS and not config_module.MCP_HTTP_ALLOW_UNAUTHENTICATED:
        print(
            "[http] 拒绝启动：请通过 MCP_HTTP_TOKENS 配置至少一个 API token，"
            "或显式设置 MCP_HTTP_ALLOW_UNAUTHENTICATED=1 仅用于本地调试。",
            file=sys.stderr,
        )
        raise SystemExit(2)

    mcp_instance.settings.streamable_http_path = config_module.MCP_HTTP_PATH
    app = create_http_app(
        mcp_instance,
        tokens=config_module.MCP_HTTP_TOKENS,
        rate_limit_rpm=config_module.MCP_HTTP_RATE_LIMIT_RPM,
        allow_unauthenticated=config_module.MCP_HTTP_ALLOW_UNAUTHENTICATED,
    )
    uvicorn_config = uvicorn.Config(
        app,
        host=config_module.MCP_HTTP_HOST,
        port=config_module.MCP_HTTP_PORT,
        log_level=mcp_instance.settings.log_level.lower(),
    )
    uvicorn.Server(uvicorn_config).run()
