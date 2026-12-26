"""SearchBackend 协议与可选商业搜索适配器（博查 / Tavily）。

默认只使用本地 SearXNG（零 API Key）；商业后端只有同时满足以下条件才启用：
1. `SEARCH_BACKENDS` 环境变量点名（如 `searxng,bocha`）；
2. 对应 `BOCHA_API_KEY` / `TAVILY_API_KEY` 已在 config.py 配置。
未配 Key 点名时打印 stderr 提示并跳过，回退到默认后端，不影响零 Key 路径。
"""

from __future__ import annotations

import sys
from typing import Protocol, runtime_checkable

import httpx

import config

TIME_RANGE_BOCHA = {"24h": "oneDay", "7d": "oneWeek", "30d": "oneMonth"}
TIME_RANGE_TAVILY = {"24h": "day", "7d": "week", "30d": "month"}


@runtime_checkable
class SearchBackend(Protocol):
    """统一搜索后端协议：返回 [{title, url, snippet, engine, engine_rank, published_at}]。"""

    name: str

    def is_configured(self) -> bool: ...

    def search(
        self,
        query: str,
        max_results: int = 10,
        region: str = "cn-zh",
        time_range: str | None = None,
    ) -> list[dict]: ...

    def health(self) -> bool: ...


class SearXNGBackend:
    name = "searxng"

    def __init__(self):
        from searxng_client import SearXNGClient

        self._client = SearXNGClient()

    def is_configured(self) -> bool:
        return True

    def search(self, query: str, max_results: int = 10, region: str = "cn-zh",
               time_range: str | None = None) -> list[dict]:
        from textutil import _to_searxng_lang

        return self._client.search(
            query, max_results=max_results, language=_to_searxng_lang(region)
        )

    def health(self) -> bool:
        try:
            r = self._client._client.get(f"{self._client.base_url}/healthz", timeout=5)
            return r.status_code < 500
        except Exception:
            return False


class _HttpBackend:
    def __init__(self, client: httpx.Client | None = None):
        self._client = client or httpx.Client(timeout=self.timeout)

    def _post(self, url: str, headers: dict, payload: dict) -> dict:
        resp = self._client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise RuntimeError(f"{self.name} 响应不是 JSON 对象")
        return data

    def health(self) -> bool:
        return self.is_configured()


class BochaBackend(_HttpBackend):
    name = "bocha"
    url = "https://api.bochaai.com/v1/web-search"
    timeout = config.BOCHA_TIMEOUT

    def __init__(self, api_key: str | None = None, client: httpx.Client | None = None):
        self._api_key = (config.BOCHA_API_KEY if api_key is None else api_key).strip()
        super().__init__(client)

    def is_configured(self) -> bool:
        return bool(self._api_key)

    def search(self, query: str, max_results: int = 10, region: str = "cn-zh",
               time_range: str | None = None) -> list[dict]:
        if not self._api_key:
            raise RuntimeError("BOCHA_API_KEY 未配置")
        payload: dict = {
            "query": query,
            "summary": True,
            "count": max(1, min(int(max_results), 50)),
        }
        freshness = TIME_RANGE_BOCHA.get(time_range or "")
        if freshness:
            payload["freshness"] = freshness
        data = self._post(self.url, {"Authorization": f"Bearer {self._api_key}"}, payload)
        if data.get("code") not in (None, 200):
            raise RuntimeError(f"博查返回错误码 {data.get('code')}: {str(data.get('msg', ''))[:120]}")
        web = (data.get("data") or {}).get("webPages") or {}
        rows = []
        for rank, item in enumerate(web.get("value") or []):
            if not isinstance(item, dict) or not item.get("url"):
                continue
            rows.append({
                "title": item.get("name") or "",
                "url": item["url"],
                "snippet": item.get("snippet") or item.get("summary") or "",
                "engine": "bocha",
                "engine_rank": rank,
                "published_at": item.get("datePublished") or "",
            })
            if len(rows) >= max_results:
                break
        return rows


class TavilyBackend(_HttpBackend):
    name = "tavily"
    url = "https://api.tavily.com/search"
    timeout = config.TAVILY_TIMEOUT

    def __init__(self, api_key: str | None = None, client: httpx.Client | None = None):
        self._api_key = (config.TAVILY_API_KEY if api_key is None else api_key).strip()
        super().__init__(client)

    def is_configured(self) -> bool:
        return bool(self._api_key)

    def search(self, query: str, max_results: int = 10, region: str = "cn-zh",
               time_range: str | None = None) -> list[dict]:
        if not self._api_key:
            raise RuntimeError("TAVILY_API_KEY 未配置")
        payload: dict = {
            "api_key": self._api_key,
            "query": query,
            "max_results": max(1, min(int(max_results), 20)),
            "search_depth": "basic",
        }
        days = TIME_RANGE_TAVILY.get(time_range or "")
        if days:
            payload["time_range"] = days
        data = self._post(self.url, {}, payload)
        rows = []
        for rank, item in enumerate(data.get("results") or []):
            if not isinstance(item, dict) or not item.get("url"):
                continue
            rows.append({
                "title": item.get("title") or "",
                "url": item["url"],
                "snippet": item.get("content") or "",
                "engine": "tavily",
                "engine_rank": rank,
                "published_at": item.get("published_date") or "",
            })
            if len(rows) >= max_results:
                break
        return rows


def enabled_commercial_backends(names: str | None = None) -> list[SearchBackend]:
    """按 config.SEARCH_BACKENDS 返回已启用且已配 Key 的商业后端（默认空列表）。"""
    raw = config.SEARCH_BACKENDS if names is None else names
    selected = {n.strip().lower() for n in (raw or "").split(",") if n.strip()}
    out: list[SearchBackend] = []
    for name, cls, env_hint in (
        ("bocha", BochaBackend, "BOCHA_API_KEY"),
        ("tavily", TavilyBackend, "TAVILY_API_KEY"),
    ):
        if name not in selected:
            continue
        backend = cls()
        if backend.is_configured():
            out.append(backend)
        else:
            print(f"[backends] 已点名 {name} 但未配置 {env_hint}，跳过", file=sys.stderr)
    return out
