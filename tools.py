"""MCP 工具的纯逻辑：参数规整 → 检索调用 → 渲染。

不 import FastMCP —— server.py 只把这些函数注册成 MCP 工具，因此它们可以在
没有 MCP 协议栈的情况下被单测直接调用。

参数规整集中在 normalize_*：默认值与上限的唯一来源；工具函数本身只做编排。
"""

from __future__ import annotations

import config
import crawler
import formatting
import research_engine
import webpage
from pipeline import searcher

CATEGORIES = ("general", "science")


def _clamp(value, low: int, high: int, default: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    return min(max(n, low), high)


def _split_domains(value) -> list[str]:
    if value is None:
        return []
    parts = value if isinstance(value, (list, tuple)) else str(value).split(",")
    return [str(p).strip().lower().lstrip(".") for p in parts if str(p).strip()]


def normalize_search_args(
    max_results: int = 8,
    category: str = "general",
    engines: str | None = None,
    time_range: str | None = None,
    dedup: bool = True,
    rewrite: bool = False,
    sort_by: str = "relevance",
    include_domains: str | None = None,
    exclude_domains: str | None = None,
    max_per_domain: int | None = None,
) -> dict:
    """搜索类工具的入参规整（钳制上限、兜底非法枚举）"""
    cat = category if category in CATEGORIES else "general"
    return {
        "max_results": _clamp(max_results, 1, config.SEARCH_MAX_RESULTS, 8),
        "categories": cat,
        "engines": engines or None,
        "time_range": time_range or None,
        "dedup": bool(dedup),
        "rewrite": bool(rewrite),
        "sort_by": "recency" if sort_by == "recency" else "relevance",
        "include_domains": _split_domains(include_domains),
        "exclude_domains": _split_domains(exclude_domains),
        "max_per_domain": _clamp(max_per_domain, 1, 5, config.SEARCH_MAX_PER_DOMAIN),
        "heading": "学术搜索结果" if cat == "science" else "搜索结果",
    }


def normalize_multi_args(
    max_results: int = 5,
    engines: str | None = None,
    time_range: str | None = None,
    rewrite: bool = False,
    include_domains: str | None = None,
    exclude_domains: str | None = None,
    max_per_domain: int | None = None,
) -> dict:
    """多组搜索的入参规整"""
    return {
        "max_results": _clamp(max_results, 1, config.SEARCH_MULTI_MAX_RESULTS, 5),
        "engines": engines or None,
        "time_range": time_range or None,
        "rewrite": bool(rewrite),
        "include_domains": _split_domains(include_domains),
        "exclude_domains": _split_domains(exclude_domains),
        "max_per_domain": _clamp(max_per_domain, 1, 5, config.SEARCH_MAX_PER_DOMAIN),
    }


def web_search(
    query: str,
    max_results: int = 8,
    region: str = "cn-zh",
    category: str = "general",
    engines: str | None = None,
    time_range: str | None = None,
    dedup: bool = True,
    rewrite: bool = False,
    sort_by: str = "relevance",
    include_domains: str | None = None,
    exclude_domains: str | None = None,
    max_per_domain: int | None = None,
) -> str:
    """执行一次网页搜索并返回格式化文本"""
    if not query.strip():
        return "搜索关键词为空。"

    args = normalize_search_args(
        max_results, category, engines, time_range, dedup, rewrite, sort_by,
        include_domains, exclude_domains, max_per_domain,
    )
    outcome = searcher.search_outcome(
        query,
        max_results=args["max_results"],
        region=region,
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

    if not outcome.results:
        detail = "；".join(outcome.errors[:3])
        reason = f"搜索源错误：{detail}" if detail else (
            "可能原因：搜索源无结果，或结果被相关性/质量过滤管线剔除——"
            "可尝试去掉「今天/最新」这类填充词、换更具体的关键词，或放宽 time_range。"
        )
        return f"未找到与「{query}」相关的结果。（{reason}）"

    text = formatting.format_as_context(outcome.results, heading=args["heading"])
    return text + formatting.format_warning(outcome.errors)


def search_multi(
    queries: list[str],
    max_results: int = 5,
    region: str = "cn-zh",
    engines: str | None = None,
    time_range: str | None = None,
    rewrite: bool = False,
    include_domains: str | None = None,
    exclude_domains: str | None = None,
    max_per_domain: int | None = None,
) -> str:
    """并行执行多组搜索并按查询分组渲染"""
    if not queries:
        return "搜索关键词列表为空。"

    args = normalize_multi_args(
        max_results, engines, time_range, rewrite, include_domains, exclude_domains,
        max_per_domain,
    )
    valid_queries = [q for q in queries if q.strip()]
    if not valid_queries:
        return "搜索关键词列表为空。"

    outcomes = searcher.search_multi_outcomes(
        valid_queries,
        max_results=args["max_results"],
        region=region,
        engines=args["engines"],
        time_range=args["time_range"],
        rewrite=args["rewrite"],
        include_domains=args["include_domains"],
        exclude_domains=args["exclude_domains"],
        max_per_domain=args["max_per_domain"],
    )

    output_parts = []
    for q, outcome in zip(valid_queries, outcomes):
        heading = f"搜索结果：「{q}」"
        if outcome.results:
            part = formatting.format_as_context(outcome.results, heading=heading)
            output_parts.append(part + formatting.format_warning(outcome.errors))
        else:
            detail = "；".join(outcome.errors[:3])
            note = f"（{detail}）" if detail else ""
            output_parts.append(f"\n## {heading}\n（无结果）{note}\n")

    return "\n".join(output_parts)


def search_format(
    query: str,
    max_results: int = 8,
    region: str = "cn-zh",
    category: str = "general",
    engines: str | None = None,
    time_range: str | None = None,
    dedup: bool = True,
    rewrite: bool = False,
    sort_by: str = "relevance",
    include_domains: str | None = None,
    exclude_domains: str | None = None,
    max_per_domain: int | None = None,
) -> str:
    """执行一次搜索并返回 JSON 字符串"""
    if not query.strip():
        return "[]"

    args = normalize_search_args(
        max_results, category, engines, time_range, dedup, rewrite, sort_by,
        include_domains, exclude_domains, max_per_domain,
    )
    outcome = searcher.search_outcome(
        query,
        max_results=args["max_results"],
        region=region,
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
    return formatting.format_as_json(outcome.results)


def normalize_fetch_args(
    max_chars: int = config.FETCH_MAX_CHARS,
    start_index: int = 0,
    format: str = "text",
) -> dict:
    """抓取工具入参规整：长度/起点钳制，格式枚举兜底。"""
    return {
        "max_chars": webpage.clamp_max_chars(max_chars),
        "start_index": webpage.clamp_start_index(start_index),
        "format": "markdown" if str(format).lower() == "markdown" else "text",
    }


def fetch(
    url: str | list[str],
    max_chars: int = config.FETCH_MAX_CHARS,
    start_index: int = 0,
    format: str = "text",
) -> str:
    """抓取一个或多个网页；批量时单条失败不影响其他 URL。"""
    single = isinstance(url, str)
    urls = [url] if single else [u for u in (url or []) if str(u).strip()]
    if not urls:
        return "无效 URL：仅支持 http/https 链接。"

    args = normalize_fetch_args(max_chars, start_index, format)
    truncated = len(urls) > config.FETCH_MAX_URLS
    urls = urls[: config.FETCH_MAX_URLS]

    items: list[dict] = []
    for u in urls:
        u = str(u).strip()
        try:
            text = webpage.fetch_page_text(
                u, args["max_chars"], args["start_index"], args["format"]
            )
        except Exception as exc:
            text = f"抓取失败：{type(exc).__name__}: {exc}"
        items.append({"url": u, "text": text})

    if single:
        return items[0]["text"]

    out = formatting.format_fetch_results(items)
    if truncated:
        out += f"\n\n（仅抓取前 {config.FETCH_MAX_URLS} 个 URL）"
    return out


def fetch_page(
    url: str | list[str],
    max_chars: int = config.FETCH_MAX_CHARS,
    start_index: int = 0,
    format: str = "text",
) -> str:
    """Python 侧兼容旧调用名；MCP 工具名为 fetch。"""
    return fetch(url, max_chars, start_index, format)


def normalize_crawl_args(
    max_pages: int = 5,
    max_depth: int = 1,
    max_chars: int = config.FETCH_MAX_CHARS,
    format: str = "markdown",
) -> dict:
    """crawl 入参规整：页数 1-20、深度 1-2、字符上限与格式兜底。"""
    return {
        "max_pages": _clamp(max_pages, 1, 20, 5),
        "max_depth": _clamp(max_depth, 1, 2, 1),
        "max_chars": webpage.clamp_max_chars(max_chars),
        "format": "text" if str(format).lower() == "text" else "markdown",
    }


def crawl(
    url: str,
    max_pages: int = 5,
    max_depth: int = 1,
    max_chars: int = config.FETCH_MAX_CHARS,
    format: str = "markdown",
) -> str:
    """同域有界抓取：从入口 URL 出发按深度抓取最多 max_pages 个页面。"""
    if not url or not str(url).strip():
        return "无效 URL：仅支持 http/https 链接。"
    args = normalize_crawl_args(max_pages, max_depth, max_chars, format)
    results = crawler.crawl(
        str(url).strip(),
        max_pages=args["max_pages"],
        max_depth=args["max_depth"],
        max_chars=args["max_chars"],
        format=args["format"],
    )
    if not results:
        return "未抓取到任何页面。"
    items = []
    for r in results:
        body = r.get("text", "")
        items.append({"url": r.get("url", ""), "text": body})
    out = formatting.format_fetch_results(items)
    return out + (
        f"\n\n（共抓取 {len(results)} 页；深度上限 {args['max_depth']}，"
        f"页数上限 {args['max_pages']}）"
    )


def normalize_research_args(
    max_sources: int = 5,
    max_chars: int = 900,
    max_subqueries: int = 5,
    category: str = "general",
) -> dict:
    """研究工具入参规整：来源数、证据长度、子查询上限。"""
    return {
        "max_sources": _clamp(max_sources, 1, 10, 5),
        "max_chars": _clamp(max_chars, 200, 4000, config.RESEARCH_EVIDENCE_CHARS),
        "max_subqueries": _clamp(max_subqueries, 1, 5, 5),
        "category": category if category in CATEGORIES else "general",
    }


def research(
    query: str,
    max_sources: int = 5,
    max_chars: int = 900,
    region: str = "cn-zh",
    category: str = "general",
    time_range: str | None = None,
    max_subqueries: int = 5,
    include_domains: str | None = None,
    exclude_domains: str | None = None,
) -> str:
    """执行研究式检索：拆解查询、检索并抓取来源，返回答案或证据包。"""
    if not query.strip():
        return "研究查询为空。"

    args = normalize_research_args(max_sources, max_chars, max_subqueries, category)
    outcome = research_engine.research(
        query,
        max_sources=args["max_sources"],
        max_subqueries=args["max_subqueries"],
        evidence_chars=args["max_chars"],
        region=region,
        category=args["category"],
        time_range=time_range or None,
        include_domains=_split_domains(include_domains),
        exclude_domains=_split_domains(exclude_domains),
    )
    return research_engine.render(outcome)
