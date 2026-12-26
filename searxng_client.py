"""SearXNG JSON API 客户端（只负责一次 HTTP 查询）。"""

from __future__ import annotations

import re

import httpx

import config
from textutil import _clean_snippet


class SearXNGError(RuntimeError):
    """SearXNG 不可用、返回非 2xx 或响应格式异常。"""


class SearXNGClient:
    """SearXNG JSON API 客户端"""

    def __init__(self, base_url: str | None = None, timeout: int | None = None):
        self.base_url = (base_url or config.SEARXNG_URL).rstrip("/")
        self.timeout = timeout if timeout is not None else config.SEARXNG_TIMEOUT
        self._client = httpx.Client(timeout=self.timeout, follow_redirects=True)

    def search(
        self,
        query: str,
        max_results: int = 8,
        language: str = "zh-CN",
        categories: str = "general",
        engines: str | None = None,
        timeout_limit: float | None = None,
    ) -> list[dict]:
        """同步搜索 SearXNG，返回带来源元数据的 [{title, url, snippet, ...}]

        可用 engines: baidu, sogou, bing, crossref, pubmed, semantic_scholar 等，
        逗号分隔。未知引擎名会被 SearXNG 静默忽略，调用方应先校验。
        """
        if not query.strip():
            return []

        params = {
            "q": query,
            "format": "json",
            "language": language,
        }
        if engines:
            # 显式指定 engines 时不传 categories：SearXNG 对两者同时传入会扩展到整类引擎
            params["engines"] = engines
        else:
            params["categories"] = categories

        req_kwargs = {}
        if timeout_limit is not None:
            # SearXNG 服务端到点截断并返回已完成引擎的结果（max_request_timeout 封顶）
            params["timeout_limit"] = str(timeout_limit)
            req_kwargs["timeout"] = float(timeout_limit) + 2.0

        try:
            resp = self._client.get(f"{self.base_url}/search", params=params, **req_kwargs)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            raise SearXNGError(f"{type(exc).__name__}: {exc}") from exc

        results = data.get("results")
        if not isinstance(results, list):
            raise SearXNGError("响应缺少 results 数组")

        mapped: list[dict] = []
        for rank, r in enumerate(results):
            if not isinstance(r, dict) or not r.get("url"):
                continue
            engine = r.get("engine")
            engines_field = r.get("engines")
            if isinstance(engines_field, list) and engines_field:
                engine = engines_field[0]
            elif not engine and isinstance(engines_field, str):
                engine = engines_field
            mapped.append(
                {
                    "title": r.get("title") or "",
                    "url": r.get("url") or "",
                    "snippet": _clean_snippet(r.get("content") or ""),
                    "engine": str(engine or ""),
                    "engine_rank": rank,
                    "published_at": r.get("publishedDate") or r.get("published_date") or "",
                    "score": r.get("score"),
                }
            )
            if len(mapped) >= max_results:
                break
        return mapped


_ENGINE_NAME_RE = re.compile(r"^\s*-\s*name:\s*(.+?)\s*$", re.MULTILINE)


def validate_engine_names(names: list[str], settings_path: str) -> list[str]:
    """返回 settings.yml 中不存在的引擎名；文件缺失时返回空（无法校验）。"""
    try:
        with open(settings_path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return []

    known = set()
    for raw in _ENGINE_NAME_RE.findall(text):
        known.add(raw.strip().strip("'\""))
    return [name for name in names if name not in known]
