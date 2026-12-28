"""MCP 搜索服务器 — 相关性搜索引擎

本文件只做三件事：引导解释器 → 注册 MCP 工具 → 启动 stdio 服务。
工具逻辑在 tools.py，网页抓取在 webpage.py，SearXNG 生命周期在 searxng_runtime.py。

搜索降级链: SearXNG（可选并入已配置商业后端）→ DuckDuckGo → 空结果

环境变量:
  SEARXNG_URL      本地 SearXNG 地址（默认 http://127.0.0.1:8888）
  SEARXNG_TIMEOUT  超时秒数（默认 15）
  SEARCH_BACKENDS  启用的后端列表（默认 searxng；可追加 bocha / tavily）
  MCP_TRANSPORT    stdio（默认）或 streamable-http；HTTP 认证见 MCP_HTTP_TOKENS
"""

# ── 第 0 步：解释器引导（必须先于任何第三方导入） ──
import os as _os
import sys as _sys

# 便携版 Python（._pth 模式）默认不含脚本所在目录，先手动注入项目根再 import bootstrap
_SCRIPT_DIR = _os.path.dirname(_os.path.abspath(__file__))
if _SCRIPT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPT_DIR)

try:  # 包模式
    from .bootstrap import ensure_sys_path
except ImportError:  # 脚本模式（python server.py / run-server.cmd）
    from bootstrap import ensure_sys_path

ensure_sys_path()

# ── 第三方导入（依赖上面的引导） ──
from mcp.server.fastmcp import FastMCP  # noqa: E402
from mcp.types import ToolAnnotations  # noqa: E402

# ── 项目内部导入 ──
import client_config  # noqa: E402
import config  # noqa: E402
import pipeline  # noqa: E402
import searxng_client  # noqa: E402
import searxng_runtime  # noqa: E402
import tools  # noqa: E402

# ── MCP 服务器 ──
mcp = FastMCP(
    "Relevance-Searcher",
    instructions="""相关性搜索引擎，本地 SearXNG 多引擎聚合（默认 RRF 融合）与 DuckDuckGo 降级链。
支持普通网页搜索 (general)、学术搜索 (science)、正文抓取、同域有界爬取与研究式检索。""",
)


# ── 工具注册（函数签名与文档字符串即 MCP schema，改动需同步 tools.py） ──
# 6 个工具均只读外部数据，不修改本地状态；返回文本由 FastMCP 包装为
# structuredContent={"result": ...} 并按 outputSchema 校验。
_READ_ONLY_EXTERNAL = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)

@mcp.tool(
    name="web_search",
    annotations=_READ_ONLY_EXTERNAL,
    description="搜索互联网获取实时信息。返回格式化文本，包含标题、URL 和摘要。",
)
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
    """执行一次网页搜索

    Args:
        query: 搜索关键词，尽量具体（如加上时间、地区等限定词）
        max_results: 返回结果数量（默认 8，最大 15）
        region: 区域（cn-zh / us-en / wt-wt，默认 cn-zh）
        category: 搜索类别（general 普通网页 / science 学术搜索）
        engines: 指定 SearXNG 引擎，逗号分隔（如 baidu,sogou / bing），默认自动选择
        time_range: 时间范围 24h / 7d / 30d，默认不过滤（无日期的结果保留）
        dedup: 是否按 URL 归一 + 标题指纹去重，默认 True
        rewrite: 是否先做查询归一（删「今天/最新/有什么」等填充词），默认 False
        sort_by: 排序方式 relevance（默认）或 recency（按时间半衰期衰减）
        include_domains: 允许覆盖黑名单的域名（逗号分隔）
        exclude_domains: 排除这些域名（逗号分隔）
        max_per_domain: 每域名最多保留条数（默认 2，范围 1-5）

    Returns:
        格式化搜索结果文本（Markdown 格式，含域名/日期/相关度标签），可直接注入 LLM 上下文
    """
    return tools.web_search(
        query, max_results, region, category, engines, time_range, dedup, rewrite,
        sort_by, include_domains, exclude_domains, max_per_domain,
    )


@mcp.tool(
    name="search_multi",
    annotations=_READ_ONLY_EXTERNAL,
    description="并行执行多组搜索，返回按查询分组的格式化结果。用于多角度、多关键词同时检索。",
)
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
    """并行执行多组搜索

    Args:
        queries: 搜索关键词列表（2-5 个为宜）
        max_results: 每组返回结果数量（默认 5，最大 10）
        region: 区域（cn-zh / us-en / wt-wt，默认 cn-zh）
        engines: 指定 SearXNG 引擎，逗号分隔，默认自动选择
        time_range: 时间范围 24h / 7d / 30d，默认不过滤
        rewrite: 是否先做查询归一，默认 False
        include_domains: 允许覆盖黑名单的域名（逗号分隔）
        exclude_domains: 排除这些域名（逗号分隔）
        max_per_domain: 每域名最多保留条数（默认 2，范围 1-5）

    Returns:
        多组搜索结果（每组以 ## 标题分隔）
    """
    return tools.search_multi(
        queries, max_results, region, engines, time_range, rewrite,
        include_domains, exclude_domains, max_per_domain,
    )


@mcp.tool(
    name="search_format",
    annotations=_READ_ONLY_EXTERNAL,
    description="将搜索结果原始数据格式化为 JSON 字符串，供程序化使用。",
)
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
    """执行搜索并以 JSON 格式返回原始结果

    Args:
        query: 搜索关键词
        max_results: 返回结果数量（默认 8，最大 15）
        region: 区域（cn-zh / us-en / wt-wt，默认 cn-zh）
        category: 搜索类别（general / science）
        engines: 指定 SearXNG 引擎，逗号分隔，默认自动选择
        time_range: 时间范围 24h / 7d / 30d，默认不过滤
        dedup: 是否去重，默认 True
        rewrite: 是否先做查询归一，默认 False
        sort_by: relevance（默认）或 recency
        include_domains: 允许覆盖黑名单的域名（逗号分隔）
        exclude_domains: 排除这些域名（逗号分隔）
        max_per_domain: 每域名最多保留条数（默认 2，范围 1-5）

    Returns:
        JSON 格式的搜索结果 [{title, url, snippet, score, domain, date, engine, engine_rank, published_at}, ...]
    """
    return tools.search_format(
        query, max_results, region, category, engines, time_range, dedup, rewrite,
        sort_by, include_domains, exclude_domains, max_per_domain,
    )


@mcp.tool(
    name="fetch",
    annotations=_READ_ONLY_EXTERNAL,
    description="根据一个或多个 URL 抓取网页并提取正文，供 LLM 直接阅读网页内容（通常配合 web_search 返回的链接使用）。",
)
def fetch(
    url: str | list[str],
    max_chars: int = 4000,
    start_index: int = 0,
    format: str = "text",
) -> str:
    """抓取指定网页并提取正文

    Args:
        url: 网页完整 URL（http/https），或 URL 列表（批量抓取，单条失败不影响其他）
        max_chars: 每个 URL 返回正文的最大字符数（默认 4000，最大 20000）
        start_index: 正文起始字符偏移，用于分页（默认 0）
        format: text（默认纯文本）或 markdown（保留标题/链接/列表/表格/代码块）

    Returns:
        网页标题 + 正文，或错误提示；批量时为逐 URL 分节的结果
    """
    return tools.fetch(url, max_chars, start_index, format)


@mcp.tool(
    name="crawl",
    annotations=_READ_ONLY_EXTERNAL,
    description="从入口 URL 出发按同域限制抓取多个网页（BFS 有界深度/页数），复用抓取安全守卫，适合阅读站内文档或专栏。",
)
def crawl(
    url: str,
    max_pages: int = 5,
    max_depth: int = 1,
    max_chars: int = 4000,
    format: str = "markdown",
) -> str:
    """同域有界爬取网页正文

    Args:
        url: 入口网页完整 URL（http/https），仅跟踪同域链接（不含跨站外链）
        max_pages: 最多抓取页数（默认 5，范围 1-20）
        max_depth: 最大链接深度（默认 1，范围 1-2）
        max_chars: 每个页面返回正文的最大字符数（默认 4000，最大 20000）
        format: markdown（默认，保留标题/链接/列表）或 text（纯文本）

    Returns:
        逐 URL 分节的正文结果与页数统计；单页失败不影响其他页
    """
    return tools.crawl(url, max_pages, max_depth, max_chars, format)


@mcp.tool(
    name="research",
    annotations=_READ_ONLY_EXTERNAL,
    description="研究式检索：拆解问题、并行搜索并抓取多个来源，返回带 [编号] 引用的答案或证据包。",
)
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
    """执行研究式检索

    Args:
        query: 研究问题（可包含多个意图，会自动拆成 2-5 个子查询）
        max_sources: 最多抓取并引用的来源数（默认 5，最大 10）
        max_chars: 每条证据的最大字符数（默认 900，最大 4000）
        region: 区域（cn-zh / us-en / wt-wt）
        category: general 或 science
        time_range: 24h / 7d / 30d，默认不过滤
        max_subqueries: 子查询上限（默认 5）
        include_domains: 允许覆盖黑名单的域名（逗号分隔）
        exclude_domains: 排除这些域名（逗号分隔）

    Returns:
        带引用编号的答案；未配置 LLM 时返回可核验的证据包。所有网页内容均按不可信数据包裹。
    """
    return tools.research(
        query, max_sources, max_chars, region, category, time_range,
        max_subqueries, include_domains, exclude_domains,
    )


# ── 启动入口 ──

def _warn_engine_config() -> None:
    """启动时校验 science 引擎名，避免 SearXNG 静默忽略拼错的名字。"""
    import sys

    if config.SEARCH_MODE == "direct":
        return
    names = [n.strip() for n in pipeline.SCIENCE_ENGINES.split(",") if n.strip()]
    names.append("bing")
    missing = searxng_client.validate_engine_names(names, config.SEARXNG_SETTINGS)
    if missing:
        print(
            f"[bootstrap] SearXNG settings 中缺少引擎：{', '.join(missing)}；"
            "这些名字会被静默忽略",
            file=sys.stderr,
        )


def main() -> None:
    """按 MCP_TRANSPORT 启动：默认 stdio（行为不变），或 streamable-http。"""
    transport = config.MCP_TRANSPORT
    if transport in ("streamable-http", "http"):
        import http_server

        _warn_engine_config()
        http_server.run_http(mcp, config)
        return
    if transport != "stdio":
        import sys

        print(f"[bootstrap] 未知 MCP_TRANSPORT={transport}，回退 stdio", file=sys.stderr)
    client_config.ensure_client_config()
    if config.SEARCH_MODE != "direct":
        searxng_runtime.ensure_running()
    _warn_engine_config()
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
