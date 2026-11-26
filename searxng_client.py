"""SearXNG JSON API 客户端（只负责一次 HTTP 查询）。"""

import httpx
import re

import config
from textutil import _clean_snippet


class SearXNGError(RuntimeError):
    pass


def validate_engine_names(names: list[str] | str, settings_path: str | None = None) -> list[str]:
    import config
    path = settings_path or config.SEARXNG_SETTINGS
    try:
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
    except Exception:
        return []
    available = set()
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("- name:"):
            name = stripped.split(":", 1)[1].strip().strip("\"'")
            if name:
                available.add(name.replace(" ", "_"))
    if isinstance(names, str):
        requested = [name.strip().replace(" ", "_") for name in names.split(",") if name.strip()]
    else:
        requested = [name.strip().replace(" ", "_") for name in names if name.strip()]
    return [name for name in requested if name not in available]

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
    ) -> list[dict]:
        """同步搜索 SearXNG，返回 [{title, url, snippet}]

        可用 engines: baidu, sogou, quark, 360search, bing 等，逗号分隔。
        """
        if not query.strip():
            return []

        params = {
            "q": query,
            "format": "json",
            "language": language,
            "categories": categories,
        }
        if engines:
            params["engines"] = engines

        try:
            resp = self._client.get(f"{self.base_url}/search", params=params)
            resp.raise_for_status()
            data = resp.json()
        except httpx.TimeoutException as exc:
            raise SearXNGError("SearXNG 请求超时") from exc
        except httpx.HTTPStatusError as exc:
            raise SearXNGError(f"SearXNG HTTP {exc.response.status_code}") from exc
        except httpx.HTTPError as exc:
            raise SearXNGError(f"SearXNG 不可达：{exc}") from exc
        except Exception as exc:
            raise SearXNGError(f"SearXNG 响应解析失败：{exc}") from exc

        results = data.get("results", [])
        if not results:
            return []

        mapped = []
        for rank, r in enumerate(results, 1):
            engines = r.get("engines")
            engine = r.get("engine")
            if not engine and isinstance(engines, list) and engines:
                engine = engines[0]
            if not engine and isinstance(engines, str):
                engine = engines
            mapped.append({
                "title": r.get("title", ""),
                "url": r.get("url", ""),
                "snippet": _clean_snippet(r.get("content", "")),
                "engine": engine or "",
                "engine_rank": rank,
                "published_at": r.get("publishedDate") or r.get("published_date") or "",
                "category": r.get("category") or categories,
            })
            if len(mapped) >= max_results:
                break
        return [r for r in mapped if r["url"]]


# ── 文本质量预过滤器（增强版，加入中文特定信号） ──
