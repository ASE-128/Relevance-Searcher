"""有界同域网页爬取（供 crawl 工具调用）：BFS、页数与深度上限、SSRF 守卫复用。

只通过 webpage.fetch_page_text 抓页面（内部已走 fetchguard 的 SSRF/robots/大小限制），
从返回的 Markdown 中提取链接并做 urljoin 与同源过滤；单页失败不中断其余页面。
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlsplit, urlunsplit

import webpage

_MD_LINK = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
_SKIP_EXT = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".css", ".js",
             ".pdf", ".zip", ".mp4", ".mp3", ".ico", ".woff", ".woff2")
_FETCH_ERR_PREFIXES = ("抓取失败", "无效 URL", "未能从")


def normalize_crawl_url(url: str) -> str:
    parts = urlsplit(url.strip())
    netloc = parts.netloc.lower()
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), netloc, path, parts.query, ""))


def extract_links(text: str, base_url: str) -> list[str]:
    links: list[str] = []
    seen: set[str] = set()
    for raw in _MD_LINK.findall(text or ""):
        target = raw.strip().split()[0].strip("<>") if raw.strip() else ""
        if not target:
            continue
        full = urljoin(base_url, target)
        parts = urlsplit(full)
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            continue
        clean = urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", parts.query, ""))
        if parts.path.lower().endswith(_SKIP_EXT):
            continue
        key = normalize_crawl_url(clean)
        if key not in seen:
            seen.add(key)
            links.append(clean)
    return links


def _host_key(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _same_site(url: str, seed_host: str) -> bool:
    h = _host_key(url)
    return bool(h) and (h == seed_host or h.endswith("." + seed_host))


def crawl(
    start_url: str,
    max_pages: int = 5,
    max_depth: int = 1,
    max_chars: int = 4000,
    format: str = "markdown",
    fetcher=None,
) -> list[dict]:
    """从 start_url 做有界 BFS，返回 [{url, depth, text}]，最多 max_pages 页。"""
    fetch = fetcher or (lambda u, mc, fmt: webpage.fetch_page_text(u, mc, format=fmt))
    max_pages = max(1, int(max_pages))
    max_depth = max(1, int(max_depth))
    if not webpage.is_http_url(start_url):
        return [{"url": start_url, "depth": 0, "text": "无效 URL：仅支持 http/https 链接。"}]

    seed_host = _host_key(start_url)
    seen = {normalize_crawl_url(start_url)}
    frontier = [start_url]
    results: list[dict] = []

    for depth in range(max_depth + 1):
        budget = max_pages - len(results)
        if budget <= 0 or not frontier:
            break
        batch = frontier[:budget]
        frontier = []
        next_candidates: list[str] = []

        def fetch_one(u: str) -> tuple[str, str]:
            try:
                text = fetch(u, max_chars, format)
            except Exception as exc:
                text = f"抓取失败：{type(exc).__name__}: {exc}"
            return u, text or ""

        with ThreadPoolExecutor(max_workers=min(3, len(batch))) as ex:
            for u, text in ex.map(fetch_one, batch):
                results.append({"url": u, "depth": depth, "text": text})
                if not text.startswith(_FETCH_ERR_PREFIXES):
                    next_candidates.extend(extract_links(text, u))

        if depth == max_depth or len(results) >= max_pages:
            break
        for link in next_candidates:
            if len(frontier) >= max_pages - len(results):
                break
            key = normalize_crawl_url(link)
            if key in seen or not _same_site(link, seed_host):
                continue
            seen.add(key)
            frontier.append(link)
    return results
