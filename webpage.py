"""网页正文抓取：受限 HTTP 取回 + 编码识别 + 正文提取。

分成两层：
  - 纯函数 decode_html / extract_text：不联网，可单测
  - fetch_page_text：负责 IO，把异常转成给模型看的错误文案
网络层（SSRF/重定向/大小/robots）在 fetchguard.py。
"""

from __future__ import annotations

import re

import markdownify
from bs4 import BeautifulSoup

import config
import fetchguard

# 抓取时需要剔除的噪音区块（导航/广告/评论等）
SKIP_SELECTORS = (
    "script,style,noscript,nav,header,footer,aside,form,iframe,svg,canvas",
    ".nav,.menu,.sidebar,.ad,.ads,.advert,.advertisement,.comment,.comments,"
    ".footer,.header,.share,.related",
    "#nav,#menu,#sidebar,#footer,#header,#comments,#related",
)

_TEXT_TAGS = ["p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "pre", "blockquote", "td", "figcaption"]


def clamp_max_chars(value: int) -> int:
    """钳制返回正文长度：500 ~ 20000 字符"""
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = config.FETCH_MAX_CHARS
    return min(max(n, config.FETCH_MAX_CHARS_MIN), config.FETCH_MAX_CHARS_MAX)


def clamp_start_index(value: int) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def decode_html(content: bytes) -> str:
    """按常见编码顺序解码，兼顾中文站（gbk）与 utf-8"""
    for enc in ("utf-8", "gbk", "gb2312", "big5"):
        try:
            return content.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return content.decode("utf-8", errors="replace")


def is_http_url(url: str) -> bool:
    return bool(re.match(r"https?://", url or "", re.I))


def _clean_soup(html: str) -> BeautifulSoup:
    soup = BeautifulSoup(html, "html.parser")
    for node in soup.select(", ".join(SKIP_SELECTORS)):
        node.decompose()
    return soup


def _paginate(out: str, max_chars: int, start_index: int) -> str:
    """按字符起点切片并截断；分页区间不重叠。"""
    start = clamp_start_index(start_index)
    if start:
        if start >= len(out):
            return f"起始位置 {start} 超出正文长度（共 {len(out)} 字符）。"
        out = out[start:]
    max_chars = clamp_max_chars(max_chars)
    if len(out) > max_chars:
        out = out[:max_chars] + "…[截断]"
    return out


def extract_text(
    html: str,
    url: str,
    max_chars: int = config.FETCH_MAX_CHARS,
    start_index: int = 0,
) -> str:
    """从 HTML 提取正文纯文本（纯函数，不联网）"""
    soup = _clean_soup(html)
    if soup.title and soup.title.get_text(strip=True):
        title = soup.title.get_text(strip=True)
    else:
        title = url

    parts = []
    for el in soup.find_all(_TEXT_TAGS):
        text = el.get_text(" ", strip=True)
        if len(text) >= config.FETCH_MIN_BLOCK_LEN:
            parts.append(text)

    body = "\n".join(parts)
    if not body:
        return f"未能从 {url} 提取到正文。"

    out = f"标题：{title}\n来源：{url}\n\n{body}"
    return _paginate(out, max_chars, start_index)


def extract_markdown(
    html: str,
    url: str,
    max_chars: int = config.FETCH_MAX_CHARS,
    start_index: int = 0,
) -> str:
    """从 HTML 提取 Markdown（保留链接、列表、表格、代码块）。"""
    soup = _clean_soup(html)
    title = (
        soup.title.get_text(strip=True)
        if soup.title and soup.title.get_text(strip=True)
        else url
    )
    root = soup.body or soup
    body = markdownify.markdownify(str(root), heading_style="ATX").strip()
    body = re.sub(r"\n{3,}", "\n\n", body)
    if not body:
        return f"未能从 {url} 提取到正文。"

    out = f"# {title}\n\n来源：{url}\n\n{body}"
    return _paginate(out, max_chars, start_index)


def fetch_page_text(
    url: str,
    max_chars: int = config.FETCH_MAX_CHARS,
    start_index: int = 0,
    format: str = "text",
) -> str:
    """抓取网页并提取正文；format=markdown 时保留结构。"""
    if not is_http_url(url):
        return "无效 URL：仅支持 http/https 链接。"

    result = fetchguard.guarded_get(url)
    if not result.ok:
        return f"抓取失败：{result.error}"

    html = decode_html(result.content)
    final_url = result.final_url or url
    extractor = extract_markdown if str(format).lower() == "markdown" else extract_text
    out = extractor(html, final_url, max_chars, start_index)
    if result.truncated:
        out += "\n…[响应超过大小上限，已截断]"
    if result.warnings:
        out += "\n（提示：" + "；".join(result.warnings) + "）"
    return out
