"""直连搜索 Provider（不依赖 SearXNG 服务）与兼容客户端。

提供与 SearXNGClient.search 相同签名的 DirectSearchClient，供 pipeline 在
SEARCH_MODE=direct 时替换默认检索后端；结果字段与 SearXNGClient 保持一致
（title / url / snippet / engine / engine_rank / published_at / score）。

默认支持的引擎（沿用 SearXNG 引擎名，兼容 engines 入参与前端标签映射）：
  baidu（HTML + mu 真实链接）、sogou（浏览器 Cookie 通行证 + httpx 快速复用）、
  360search（HTML + data-mdurl）、bing（HTML，RSS 兜底，英文多词自动引号）、
  arxiv（Atom API）、pubmed（eutils esearch + efetch）、crossref（开放 API，较慢，仅点名时启用）。
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import re
import threading
import time
from urllib.parse import parse_qs, quote, urlparse
import xml.etree.ElementTree as ET

import httpx
from bs4 import BeautifulSoup

import config
from browser_fetcher import CookieStore, get_browser_worker, playwright_available
from observability import log_event, query_hash
from textutil import _clean_snippet

CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36"
)

# 引擎别名 -> 标准引擎名（沿用 SearXNG 的 360search 命名，前端映射无需改）
ENGINE_ALIASES = {
    "so": "360search",
    "so360": "360search",
    "360": "360search",
    "360_search": "360search",
    "so_com": "360search",
}

SUPPORTED_ENGINES = ("baidu", "sogou", "360search", "bing", "arxiv", "pubmed", "crossref")

_CJK_CHAR_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_SOGOU_REPLACE_RE = re.compile(r"window\.location\.replace\(\s*['\"]([^'\"]+)['\"]", re.I)
_SOGOU_META_URL_RE = re.compile(r"URL\s*=\s*['\"]?([^'\">\s]+)", re.I)

# Bing RSS / Crossref / arXiv XML 命名空间
_ATOM_NS = "{http://www.w3.org/2005/Atom}"


class DirectSearchError(RuntimeError):
    """直连搜索整组失败或没有可用引擎。"""


class DirectCaptchaError(RuntimeError):
    """命中目标搜索引擎的验证码 / 反爬安全页。"""


class DirectCooldownError(DirectSearchError):
    """组内所有引擎均处于本地冷却期（非网络崩溃），默认分组应静默跳过。"""


# ── 纯解析函数（离线可单测） ──


def format_bing_query(query: str, language: str = "zh-CN") -> str:
    """英文多词检索词自动加双引号，避免 Bing 把空格拆成单词分别检索。

    采用逐词加引号（如 "retrieval" "augmented" "generation"）：强制每个词都参与匹配，
    但不像整句引号那样要求严格相邻短语，避免长技术词组召回被过度收窄。
    仅对纯英文/拉丁词（无 CJK 字符）、含空白且不含高级搜索算子的查询生效；BING_QUOTE_MULTIWORD=0 关闭。
    """
    q = (query or "").strip()
    if not config.BING_QUOTE_MULTIWORD:
        return q
    if not q or '"' in q or not re.search(r"\s", q) or not re.search(r"[A-Za-z]", q):
        return q
    if _CJK_CHAR_RE.search(q):
        return q
    lowered = q.lower()
    if any(op in lowered for op in ("site:", "inurl:", "intitle:", "filetype:", " or ", " and ", " -")):
        return q
    tokens = [t for t in q.split() if t]
    return " ".join(f'"{t.strip(chr(34))}"' for t in tokens)


def unwrap_bing_url(raw_url: str) -> str:
    """解开 Bing /ck/a?...&u=a1... 跳转链接；非跳转链接原样返回。"""
    url = (raw_url or "").strip()
    if not url:
        return ""
    parsed = urlparse(url)
    if "/ck/a" in parsed.path:
        u_vals = parse_qs(parsed.query).get("u") or []
        if u_vals and len(u_vals[0]) > 2:
            token = u_vals[0][2:]
            try:
                decoded = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode("utf-8")
                return decoded
            except Exception:
                return ""
    return url


def _is_external_url(url: str) -> bool:
    if not url or not url.startswith(("http://", "https://")):
        return False
    host = (urlparse(url).hostname or "").lower()
    return bool(host) and host != "www.bing.com" and host != "bing.com"


def parse_bing_html(text: str, max_results: int = 20) -> list[dict]:
    soup = BeautifulSoup(text, "lxml")
    rows: list[dict] = []
    seen: set[str] = set()
    for li in soup.select("li.b_algo"):
        a = li.select_one("h2 a")
        if not a:
            continue
        url = unwrap_bing_url(a.get("href") or "")
        if not _is_external_url(url) or url in seen:
            continue
        seen.add(url)
        title = a.get_text(" ", strip=True)
        snip_el = li.select_one(".b_caption p") or li.select_one(".b_caption") or li.select_one("p")
        snippet = _clean_snippet(snip_el.get_text(" ", strip=True)) if snip_el else ""
        rows.append({
            "title": title,
            "url": url,
            "snippet": snippet,
            "engine": "bing",
            "published_at": "",
            "score": None,
        })
        if len(rows) >= max_results:
            break
    return rows


def parse_bing_rss(text: str, max_results: int = 20) -> list[dict]:
    root = ET.fromstring(text)
    rows: list[dict] = []
    for item in root.findall(".//item"):
        link = (item.findtext("link") or "").strip()
        title = (item.findtext("title") or "").strip()
        if not _is_external_url(link) or not title:
            continue
        rows.append({
            "title": title,
            "url": link,
            "snippet": _clean_snippet(item.findtext("description") or ""),
            "engine": "bing",
            "published_at": (item.findtext("pubDate") or "").strip(),
            "score": None,
        })
        if len(rows) >= max_results:
            break
    return rows


def is_baidu_captcha(final_url: str, html_text: str) -> bool:
    host = (urlparse(final_url).hostname or "").lower()
    if "bioc" in host or "wappass" in host:
        return True
    soup = BeautifulSoup(html_text[:8000], "lxml")
    title = soup.title.string.strip() if soup.title and soup.title.string else ""
    return "安全验证" in title or "安全验证码" in title


def _baidu_mu_is_usable(mu: str) -> bool:
    if not mu or not mu.startswith(("http://", "https://")):
        return False
    lowered = mu.lower()
    if "nourl" in lowered or "recommend_list" in lowered or "bioc" in lowered:
        return False
    host = (urlparse(mu).hostname or "").lower()
    # baidu.com/link 需要二次跳转解析；www.baidu.com/baidu.php 是广告跳转
    if host in ("www.baidu.com", "baidu.com") and ("/link" in mu or "baidu.php" in mu):
        return False
    return True


def _baidu_snippet(container) -> str:
    for selector in (".c-abstract", "[class*='content-right']", ".c-span9 .c-color-text"):
        el = container.select_one(selector)
        if el:
            txt = _clean_snippet(el.get_text(" ", strip=True))
            if txt:
                return txt
    # 兜底：挑容器内最长的非标题文本块
    candidates: list[str] = []
    for el in container.select("p, span, div"):
        if el.find(["p", "div"]):
            continue
        txt = _clean_snippet(el.get_text(" ", strip=True))
        if len(txt) >= 25 and len(txt) <= 600:
            candidates.append(txt)
    return max(candidates, key=len) if candidates else ""


def parse_baidu_html(text: str, max_results: int = 20) -> tuple[list[dict], list[tuple[int, str]]]:
    """解析百度 HTML。

    Returns:
        (rows, pending_links)：rows 为已拿到真实 URL 的结果；
        pending_links 为 (插入位置, baidu.com/link URL)，供调用方并发解析后回填。
    """
    soup = BeautifulSoup(text, "lxml")
    rows: list[dict] = []
    pending: list[tuple[int, str]] = []
    seen: set[str] = set()

    for container in soup.select("div.c-container"):
        if len(rows) >= max_results * 2:
            break
        a = container.select_one("h3 a")
        if not a:
            continue
        href = (a.get("href") or "").strip()
        # 过滤竞价广告跳转链接与纯推荐位模块
        if "baidu.php?url=" in href:
            continue
        tpl = str(container.get("tpl") or "").lower()
        if "recommend_list" in tpl or "right_citation" in tpl:
            continue
        mu = (container.get("mu") or "").strip()
        if _baidu_mu_is_usable(mu):
            url = mu
        elif "baidu.com/link" in href or href.startswith("/link?url="):
            link_url = href if href.startswith("http") else f"https://www.baidu.com{href if href.startswith('/') else '/' + href}"
            pos = len(rows)
            # 占位，解析成功后替换 URL；解析失败时整条丢弃
            url = ""
            pending.append((pos, link_url))
        else:
            continue

        title = a.get_text(" ", strip=True)
        if not title or (url and url in seen):
            continue
        if url:
            seen.add(url)
        rows.append({
            "title": title,
            "url": url,
            "snippet": _baidu_snippet(container),
            "engine": "baidu",
            "published_at": "",
            "score": None,
        })

    # 只保留前 max_results 个候选槽位，避免为过滤后的结果解析过多链接
    rows = rows[:max_results]
    pending = [(pos, link) for pos, link in pending if pos < len(rows)]
    return rows, pending


def parse_so360_html(text: str, max_results: int = 20) -> list[dict]:
    soup = BeautifulSoup(text, "lxml")
    rows: list[dict] = []
    seen: set[str] = set()
    for li in soup.select("li.res-list"):
        a = li.select_one("h3 a")
        if not a:
            continue
        mdurl = (a.get("data-mdurl") or "").strip()
        href = (a.get("href") or "").strip()
        if mdurl.startswith(("http://", "https://")):
            url = mdurl
        elif href.startswith(("http://", "https://")) and "so.com/link" not in href and "so.com/ad" not in href:
            url = href
        else:
            continue
        # 跳过 360 自家跳转/广告链接（无 data-mdurl 时）与图片聚合卡（非网页结果、无正文摘要）
        url_host = (urlparse(url).hostname or "").lower()
        if url_host in ("so.com", "www.so.com") or url_host == "image.so.com":
            continue
        if url in seen:
            continue
        seen.add(url)
        title = a.get_text(" ", strip=True)
        if not title:
            continue
        snip_el = (
            li.select_one(".res-desc")
            or li.select_one(".res-list-summary")
            or li.select_one("[class*='res-desc']")
            or li.select_one("p")
        )
        snippet = _clean_snippet(snip_el.get_text(" ", strip=True)) if snip_el else ""
        rows.append({
            "title": title,
            "url": url,
            "snippet": snippet,
            "engine": "360search",
            "published_at": "",
            "score": None,
        })
        if len(rows) >= max_results:
            break
    return rows


def parse_arxiv_atom(text: str, max_results: int = 20) -> list[dict]:
    root = ET.fromstring(text)
    rows: list[dict] = []
    for entry in root.findall(f"{_ATOM_NS}entry"):
        url = (entry.findtext(f"{_ATOM_NS}id") or "").strip()
        title = " ".join((entry.findtext(f"{_ATOM_NS}title") or "").split())
        if not url or not title:
            continue
        published = (entry.findtext(f"{_ATOM_NS}published") or "").strip()[:10]
        rows.append({
            "title": title,
            "url": url,
            "snippet": _clean_snippet(entry.findtext(f"{_ATOM_NS}summary") or ""),
            "engine": "arxiv",
            "published_at": published,
            "score": None,
        })
        if len(rows) >= max_results:
            break
    return rows


def parse_pubmed_efetch(xml_text: str, max_results: int = 20) -> list[dict]:
    root = ET.fromstring(xml_text)
    rows: list[dict] = []
    for art in root.findall(".//PubmedArticle"):
        pmid = (art.findtext(".//MedlineCitation/PMID") or "").strip()
        title_el = art.find(".//ArticleTitle")
        title = " ".join("".join(title_el.itertext()).split()) if title_el is not None else ""
        if not pmid or not title:
            continue
        abs_parts = []
        for ab in art.findall(".//Abstract/AbstractText"):
            txt = " ".join("".join(ab.itertext()).split())
            if txt:
                abs_parts.append(txt)
        pubdate = art.find(".//Article/Journal/JournalIssue/PubDate")
        date_str = ""
        if pubdate is not None:
            year = (pubdate.findtext("Year") or "").strip()
            if not year:
                year = (pubdate.findtext("MedlineDate") or "").strip()[:4]
            month = (pubdate.findtext("Month") or "01").strip()
            day = (pubdate.findtext("Day") or "01").strip()
            if year.isdigit():
                month_num = {
                    "Jan": "01", "Feb": "02", "Mar": "03", "Apr": "04", "May": "05", "Jun": "06",
                    "Jul": "07", "Aug": "08", "Sep": "09", "Oct": "10", "Nov": "11", "Dec": "12",
                }.get(month[:3], month.zfill(2) if month.isdigit() else "01")
                date_str = f"{year}-{month_num}-{day.zfill(2) if day.isdigit() else '01'}"
        rows.append({
            "title": title,
            "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            "snippet": _clean_snippet(" ".join(abs_parts)),
            "engine": "pubmed",
            "published_at": date_str,
            "score": None,
        })
        if len(rows) >= max_results:
            break
    return rows


def parse_crossref_json(data: dict, max_results: int = 20) -> list[dict]:
    items = (data.get("message") or {}).get("items") or []
    rows: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url = (item.get("URL") or "").strip()
        titles = item.get("title") or []
        title = str(titles[0]).strip() if titles else ""
        if not url or not title:
            continue
        raw_abs = str(item.get("abstract") or "")
        abstract = BeautifulSoup(raw_abs, "lxml").get_text(" ", strip=True) if "<" in raw_abs else raw_abs
        date_str = ""
        for key in ("published", "published-print", "issued"):
            parts = ((item.get(key) or {}).get("date-parts") or [[]])[0]
            if parts and parts[0]:
                y = int(parts[0])
                m = int(parts[1]) if len(parts) > 1 and parts[1] else 1
                d = int(parts[2]) if len(parts) > 2 and parts[2] else 1
                date_str = f"{y:04d}-{m:02d}-{d:02d}"
                break
        rows.append({
            "title": title,
            "url": url,
            "snippet": _clean_snippet(abstract),
            "engine": "crossref",
            "published_at": date_str,
            "score": None,
        })
        if len(rows) >= max_results:
            break
    return rows


# ── 限速与冷却状态（进程内，线程安全） ──


class _PolitenessGate:
    """按目标域名控制最小请求间隔；按引擎维护连续失败冷却与验证码冷却。"""

    def __init__(self):
        self._state_lock = threading.Lock()
        self._host_locks: dict[str, threading.Lock] = {}
        self._last_hit: dict[str, float] = {}
        self._fail_streak: dict[str, int] = {}
        self._cooldown_until: dict[str, float] = {}

    def throttle(self, host: str, min_interval: float) -> None:
        if min_interval <= 0:
            return
        with self._state_lock:
            lock = self._host_locks.setdefault(host, threading.Lock())
        with lock:
            wait = min_interval - (time.monotonic() - self._last_hit.get(host, 0.0))
            if wait > 0:
                time.sleep(wait)
            self._last_hit[host] = time.monotonic()

    def cooldown_remaining(self, engine: str) -> float:
        with self._state_lock:
            return max(0.0, self._cooldown_until.get(engine, 0.0) - time.monotonic())

    def on_success(self, engine: str) -> None:
        with self._state_lock:
            self._fail_streak[engine] = 0

    def on_failure(self, engine: str) -> None:
        with self._state_lock:
            streak = self._fail_streak.get(engine, 0) + 1
            self._fail_streak[engine] = streak
            if streak >= 3:
                self._cooldown_until[engine] = time.monotonic() + config.DIRECT_PROVIDER_COOLDOWN
                self._fail_streak[engine] = 0

    def on_captcha(self, engine: str) -> None:
        with self._state_lock:
            self._cooldown_until[engine] = time.monotonic() + config.DIRECT_CAPTCHA_COOLDOWN
            self._fail_streak[engine] = 0


# ── 各 Provider 的 HTTP 抓取实现 ──


def is_sogou_antibot(final_url: str, text: str) -> bool:
    host = (urlparse(final_url).hostname or "").lower()
    if "antispider" in host:
        return True
    soup = BeautifulSoup(text[:12000], "lxml")
    title = soup.title.string.strip() if soup.title and soup.title.string else ""
    has_results = any(v.select_one("h3 a") for v in soup.select(".vrwrap"))
    return not has_results and (title == "搜狗搜索" or len(text) < 15000)


def parse_sogou_html(text: str, max_results: int = 20) -> tuple[list[dict], list[tuple[int, str]]]:
    """解析搜狗 HTML：返回 (rows, pending_links)；只取 h3 标题链接，自动跳过相关搜索推荐块。"""
    soup = BeautifulSoup(text, "lxml")
    rows: list[dict] = []
    pending: list[tuple[int, str]] = []
    seen: set[str] = set()

    for vr in soup.select(".vrwrap"):
        if len(rows) >= max_results:
            break
        a = vr.select_one("h3 a")
        if not a:
            continue
        href = (a.get("href") or "").strip()
        if not href or href.startswith("?"):
            continue
        title = a.get_text(" ", strip=True)
        if not title:
            continue

        url = ""
        if href.startswith(("http://", "https://")):
            host = (urlparse(href).hostname or "").lower()
            if not host.endswith("sogou.com"):
                url = href
        elif "/link?url=" in href or href.startswith("/link"):
            pos = len(rows)
            link_url = href if href.startswith("http") else f"https://www.sogou.com{href if href.startswith('/') else '/' + href}"
            pending.append((pos, link_url))

        if url and (url in seen or "sogou.com" in (urlparse(url).hostname or "")):
            continue
        if url:
            seen.add(url)

        snip_el = vr.select_one(".fz-mid") or vr.select_one(".str-text-info") or vr.select_one("[class*='summary']")
        snippet = _clean_snippet(snip_el.get_text(" ", strip=True)) if snip_el else ""
        if not snippet:
            for el in vr.select("p, div, span"):
                if el.find(["p", "div"]) or el.find_parent("h3"):
                    continue
                txt = _clean_snippet(el.get_text(" ", strip=True))
                if 25 <= len(txt) <= 500:
                    snippet = txt if len(txt) > len(snippet) else snippet

        rows.append({
            "title": title,
            "url": url,
            "snippet": snippet,
            "engine": "sogou",
            "published_at": "",
            "score": None,
        })

    pending = [(pos, link) for pos, link in pending if pos < len(rows)]
    return rows, pending


def extract_sogou_target(link_html: str, location_header: str = "") -> str:
    """从搜狗 /link 返回的 JS 跳转脚本（或 302 Location）里提取目标真实 URL。"""
    if location_header and location_header.startswith("http"):
        return location_header
    m = _SOGOU_REPLACE_RE.search(link_html or "")
    if not m:
        m = _SOGOU_META_URL_RE.search(link_html or "")
    url = (m.group(1) or "").strip() if m else ""
    if url.startswith(("http://", "https://")):
        return url
    return ""


class _BaseProvider:
    name = ""
    host = ""
    min_interval = 1.0
    cookie_store: CookieStore | None = None
    browser_getter = None  # callable -> BrowserWorker | None

    def __init__(self, timeout: float):
        self.timeout = timeout

    def _browser_fetch(self, url: str, wait_selector: str | None, budget: float, priority: int = 10) -> dict | None:
        """浏览器兜底加载页面；未启用或超时预算太小（流式 4.5s 档）时不启用浏览器。"""
        if self.browser_getter is None or budget < 6.0:
            return None
        try:
            worker = self.browser_getter()
            if worker is None:
                return None
            timeout_ms = int(min(max(budget, 10.0), 16.0) * 1000)
            return worker.fetch_page(
                url, wait_selector=wait_selector, timeout_ms=timeout_ms,
                settle_ms=500, cookie_store=self.cookie_store, priority=priority,
            )
        except Exception as exc:
            log_event("direct_browser_fallback_error", error=type(exc).__name__, detail=str(exc)[:120])
            return None

    def fetch(self, query: str, max_results: int, language: str, budget: float) -> list[dict]:  # pragma: no cover
        raise NotImplementedError


class BingDirectProvider(_BaseProvider):
    name = "bing"
    host = "cn.bing.com"

    def fetch(self, query: str, max_results: int, language: str, budget: float) -> list[dict]:
        zh = language.lower().startswith("zh")
        mkt = "zh-CN" if zh else ("en-US" if language.lower().startswith("en") else language)
        bing_q = format_bing_query(query, language)
        params = {
            "q": bing_q,
            "mkt": mkt,
            "setlang": "zh-hans" if zh else "en",
        }
        headers = {
            "User-Agent": CHROME_UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8" if zh else "en-US,en;q=0.9",
        }
        cookie_hdr = self.cookie_store.header_for("bing.com") if self.cookie_store else ""
        if cookie_hdr:
            headers["Cookie"] = cookie_hdr
        host = "cn.bing.com" if zh else "www.bing.com"
        timeout = max(1.5, budget)
        resp = httpx.get(
            f"https://{host}/search", params=params, headers=headers,
            timeout=timeout, follow_redirects=True,
        )
        resp.raise_for_status()
        rows = parse_bing_html(resp.text, max_results=max_results)
        if rows:
            return rows
        # HTML 结构异常或被降级为空时，退回 Bing RSS（XML 结构稳定）
        rss_resp = httpx.get(
            "https://www.bing.com/search",
            params={"q": bing_q, "format": "rss", "mkt": mkt},
            headers=headers, timeout=timeout, follow_redirects=True,
        )
        rss_resp.raise_for_status()
        return parse_bing_rss(rss_resp.text, max_results=max_results)


class BaiduDirectProvider(_BaseProvider):
    name = "baidu"
    host = "www.baidu.com"
    min_interval = 2.0

    def __init__(self, timeout: float):
        super().__init__(timeout)
        # 百度跳转链接 -> 目标 URL 的小型进程内缓存
        self._link_cache: dict[str, str] = {}
        self._cache_lock = threading.Lock()

    def _resolve_links(self, links: list[str], budget: float, cookie_hdr: str = "") -> dict[str, str]:
        resolved: dict[str, str] = {}
        to_fetch: list[str] = []
        with self._cache_lock:
            for link in links:
                if link in self._link_cache:
                    resolved[link] = self._link_cache[link]
                else:
                    to_fetch.append(link)
        if not to_fetch:
            return resolved

        headers = {
            "User-Agent": CHROME_UA,
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
        if cookie_hdr:
            headers["Cookie"] = cookie_hdr
        per_link_timeout = max(1.5, min(5.0, budget))

        def _one(link: str) -> tuple[str, str]:
            try:
                # 全新客户端、不跨请求复用 Cookie，避免百度会话风控串联
                with httpx.Client(headers=headers, follow_redirects=True, timeout=per_link_timeout) as client:
                    r = client.get(link)
                final = str(r.url)
                host = (urlparse(final).hostname or "").lower()
                if r.status_code < 400 and "bioc" not in host and "/link?url=" not in final:
                    return link, final
            except Exception:
                pass
            return link, ""

        with ThreadPoolExecutor(max_workers=min(6, len(to_fetch))) as pool:
            for link, final in pool.map(_one, to_fetch):
                if final:
                    resolved[link] = final
                    with self._cache_lock:
                        if len(self._link_cache) >= 512:
                            oldest = next(iter(self._link_cache))
                            self._link_cache.pop(oldest, None)
                        self._link_cache[link] = final
        return resolved

    def _rows_from_html(self, html_text: str, max_results: int, budget: float,
                        cookie_hdr: str = "") -> list[dict]:
        rows, pending = parse_baidu_html(html_text, max_results=max_results)
        if pending and config.DIRECT_BAIDU_RESOLVE:
            links = list(dict.fromkeys(link for _, link in pending))
            resolved = self._resolve_links(links, max(2.0, budget * 0.5), cookie_hdr=cookie_hdr)
            for pos, link in pending:
                if pos < len(rows):
                    rows[pos]["url"] = resolved.get(link, "")
        cleaned = []
        seen: set[str] = set()
        for r in rows:
            if r["url"] and r["url"] not in seen:
                seen.add(r["url"])
                cleaned.append(r)
            if len(cleaned) >= max_results:
                break
        return cleaned

    def _browser_fallback(self, query: str, max_results: int, budget: float) -> list[dict] | None:
        url = f"https://www.baidu.com/s?wd={quote(query)}"
        data = self._browser_fetch(url, wait_selector="div.c-container h3 a", budget=budget)
        if not data or is_baidu_captcha(data.get("url", ""), data.get("html", "")):
            return None
        rows = self._rows_from_html(data.get("html", ""), max_results, budget)
        return rows or None

    def fetch(self, query: str, max_results: int, language: str, budget: float) -> list[dict]:
        headers = {
            "User-Agent": CHROME_UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
        # 实测：浏览器验证过的信任 Cookie（ZFY/PSTM/BAIDUID 等）放在独立 Cookie 头里 3/3 全通；
        # 只有 httpx 自己 302 握手拿到的不信任 Cookie 复用才会毒化。因此每次独立 httpx 请求，
        # 显式拼 CookieStore 里的最新 Cookie（含刚由浏览器刷新的 Cookie），不启用跨请求 Cookie 罐。
        cookie_hdr = self.cookie_store.header_for("www.baidu.com", include_browser=True) if self.cookie_store else ""
        if cookie_hdr:
            headers["Cookie"] = cookie_hdr
        timeout = max(1.5, budget)
        resp = httpx.get(
            "https://www.baidu.com/s",
            params={"wd": query},
            headers=headers, timeout=timeout, follow_redirects=True,
        )
        resp.raise_for_status()
        if is_baidu_captcha(str(resp.url), resp.text):
            browser_rows = self._browser_fallback(query, max_results, budget)
            if browser_rows:
                return browser_rows
            raise DirectCaptchaError("baidu 命中安全验证码页")
        return self._rows_from_html(resp.text, max_results, budget, cookie_hdr=cookie_hdr)


class So360DirectProvider(_BaseProvider):
    name = "360search"
    host = "www.so.com"

    def fetch(self, query: str, max_results: int, language: str, budget: float) -> list[dict]:
        headers = {
            "User-Agent": CHROME_UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Referer": "https://www.so.com/",
        }
        cookie_hdr = self.cookie_store.header_for("www.so.com") if self.cookie_store else ""
        if cookie_hdr:
            headers["Cookie"] = cookie_hdr
        timeout = max(1.5, budget)
        resp = httpx.get(
            "https://www.so.com/s", params={"q": query}, headers=headers,
            timeout=timeout, follow_redirects=True,
        )
        resp.raise_for_status()
        # 360 风控会 302 到 qcaptcha.so.com（跟随过去是 200 空页），必须按最终 URL 识别
        final_url = str(resp.url)
        soup = BeautifulSoup(resp.text[:8000], "lxml")
        title = soup.title.string.strip() if soup.title and soup.title.string else ""
        captcha_hit = (
            "qcaptcha" in (urlparse(final_url).hostname or "")
            or "src=captcha" in final_url
            or ("验证" in title and not soup.select("li.res-list"))
        )
        if captcha_hit:
            data = self._browser_fetch(
                f"https://www.so.com/s?q={quote(query)}", wait_selector="li.res-list", budget=budget
            )
            if data:
                brow_rows = parse_so360_html(data.get("html", ""), max_results=max_results)
                brow_host = urlparse(data.get("url", "")).hostname or ""
                if brow_rows and "qcaptcha" not in brow_host:
                    return brow_rows
            raise DirectCaptchaError("360search 跳转 qcaptcha 验证码")
        return parse_so360_html(resp.text, max_results=max_results)


class SogouDirectProvider(_BaseProvider):
    """搜狗：优先用浏览器收获的 SNUID 走快速 httpx；遇反爬页时用 Playwright 过 JS 验证并回收 Cookie。"""

    name = "sogou"
    host = "www.sogou.com"
    min_interval = 1.5

    def __init__(self, timeout: float):
        super().__init__(timeout)
        self._link_cache: dict[str, str] = {}
        self._cache_lock = threading.Lock()

    def _cookie_header(self) -> str:
        # 实测：带浏览器收获的 SNUID 走裸 httpx 几乎必跳 4.6KB 反爬页（0/4），
        # 不带 Cookie 的裸请求命中率高（3/4）；Cookie 只留在浏览器上下文里使用，
        # httpx 仅附加用户通过 DIRECT_COOKIE_FILE 显式提供的 Cookie。
        return self.cookie_store.header_for("www.sogou.com", include_browser=False) if self.cookie_store else ""

    def _resolve_links(self, links: list[str], cookie_hdr: str, budget: float) -> dict[str, str]:
        resolved: dict[str, str] = {}
        to_fetch: list[str] = []
        with self._cache_lock:
            for link in links:
                if link in self._link_cache:
                    resolved[link] = self._link_cache[link]
                else:
                    to_fetch.append(link)
        if not to_fetch:
            return resolved

        headers = {"User-Agent": CHROME_UA, "Referer": "https://www.sogou.com/"}
        if cookie_hdr:
            headers["Cookie"] = cookie_hdr
        per_timeout = max(2.0, min(5.0, budget * 0.5))

        def _one(link: str) -> tuple[str, str]:
            try:
                r = httpx.get(link, headers=headers, timeout=per_timeout, follow_redirects=False)
                target = extract_sogou_target(r.text, r.headers.get("location", ""))
                if target:
                    return link, target
            except Exception:
                pass
            return link, ""

        with ThreadPoolExecutor(max_workers=min(8, len(to_fetch))) as pool:
            for link, target in pool.map(_one, to_fetch):
                if target:
                    resolved[link] = target
                    with self._cache_lock:
                        if len(self._link_cache) >= 512:
                            oldest = next(iter(self._link_cache))
                            self._link_cache.pop(oldest, None)
                        self._link_cache[link] = target
        return resolved

    def _rows_from_html(self, html_text: str, max_results: int, budget: float) -> list[dict]:
        rows, pending = parse_sogou_html(html_text, max_results=max_results)
        if pending:
            links = list(dict.fromkeys(link for _, link in pending))
            resolved = self._resolve_links(links, self._cookie_header(), budget)
            for pos, link in pending:
                if pos < len(rows):
                    rows[pos]["url"] = resolved.get(link, "")
        cleaned: list[dict] = []
        seen: set[str] = set()
        for r in rows:
            u = r["url"]
            if u and u.startswith(("http://", "https://")) and u not in seen and "sogou.com/link" not in u:
                seen.add(u)
                cleaned.append(r)
            if len(cleaned) >= max_results:
                break
        return cleaned

    def fetch(self, query: str, max_results: int, language: str, budget: float) -> list[dict]:
        headers = {
            "User-Agent": CHROME_UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Referer": "https://www.sogou.com/",
        }
        cookie_hdr = self._cookie_header()
        if cookie_hdr:
            headers["Cookie"] = cookie_hdr
        timeout = max(1.5, min(self.timeout, budget))
        resp = httpx.get(
            "https://www.sogou.com/web", params={"query": query},
            headers=headers, timeout=timeout, follow_redirects=True,
        )
        resp.raise_for_status()
        if not is_sogou_antibot(str(resp.url), resp.text):
            rows = self._rows_from_html(resp.text, max_results, budget)
            if rows:
                return rows

        # HTTP 被 JS 反爬拦截：交给 Playwright 过 JS 验证并直接取浏览器内结果（高优先级队列）
        data = self._browser_fetch(
            f"https://www.sogou.com/web?query={quote(query)}",
            wait_selector=".vrwrap h3 a",
            budget=budget,
            priority=1,
        )
        if data:
            rows = self._rows_from_html(data.get("html", ""), max_results, budget)
            if rows:
                return rows
        raise RuntimeError("sogou HTTP 与浏览器兜底均未返回有效结果")


class ArxivDirectProvider(_BaseProvider):
    name = "arxiv"
    host = "export.arxiv.org"

    def fetch(self, query: str, max_results: int, language: str, budget: float) -> list[dict]:
        timeout = max(2.0, budget)
        resp = httpx.get(
            "https://export.arxiv.org/api/query",
            params={"search_query": f"all:{query}", "start": 0, "max_results": min(max_results, 30)},
            headers={"User-Agent": f"Relevance-Searcher/1.0 ({CHROME_UA})"},
            timeout=timeout, follow_redirects=True,
        )
        resp.raise_for_status()
        return parse_arxiv_atom(resp.text, max_results=max_results)


class PubMedDirectProvider(_BaseProvider):
    name = "pubmed"
    host = "eutils.ncbi.nlm.nih.gov"

    def fetch(self, query: str, max_results: int, language: str, budget: float) -> list[dict]:
        deadline = time.monotonic() + max(2.0, budget)
        base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
        headers = {"User-Agent": "Relevance-Searcher/1.0"}
        r1 = httpx.get(
            f"{base}/esearch.fcgi",
            params={"db": "pubmed", "term": query, "retmode": "json", "retmax": min(max_results, 20)},
            headers=headers, timeout=max(1.5, deadline - time.monotonic()), follow_redirects=True,
        )
        r1.raise_for_status()
        ids = (r1.json().get("esearchresult") or {}).get("idlist") or []
        if not ids:
            return []
        # NCBI 未配 API Key 时限 3 req/s：esearch 与 efetch 之间留出间隔，避免并发 429
        time.sleep(0.4)
        r2 = httpx.get(
            f"{base}/efetch.fcgi",
            params={"db": "pubmed", "id": ",".join(ids), "retmode": "xml"},
            headers=headers, timeout=max(1.5, deadline - time.monotonic()), follow_redirects=True,
        )
        r2.raise_for_status()
        return parse_pubmed_efetch(r2.text, max_results=max_results)


class CrossrefDirectProvider(_BaseProvider):
    name = "crossref"
    host = "api.crossref.org"

    def fetch(self, query: str, max_results: int, language: str, budget: float) -> list[dict]:
        # Crossref 常态耗时 7~13s；未显式传 timeout_limit 时由 _run_engine 放宽预算
        timeout = max(2.0, budget)
        params: dict = {"query": query, "rows": min(max_results, 20)}
        headers = {"User-Agent": "Relevance-Searcher/1.0"}
        if config.DIRECT_CROSSREF_MAILTO:
            params["mailto"] = config.DIRECT_CROSSREF_MAILTO
            headers["User-Agent"] = f"Relevance-Searcher/1.0 (mailto:{config.DIRECT_CROSSREF_MAILTO})"
        resp = httpx.get(
            "https://api.crossref.org/works",
            params=params, headers=headers, timeout=timeout, follow_redirects=True,
        )
        resp.raise_for_status()
        return parse_crossref_json(resp.json(), max_results=max_results)


def default_groups_for(language: str, categories: str) -> list[str]:
    """直连模式下的默认引擎分组（与 pipeline._engine_groups 对应）。"""
    if categories == "science":
        return ["arxiv,pubmed", "bing"]
    if language.lower().startswith("zh"):
        return ["baidu,sogou,360search", "bing"]
    return ["bing"]


class DirectSearchClient:
    """与 SearXNGClient.search 接口兼容的直连聚合客户端。"""

    def __init__(self, timeout: float | None = None, gate: _PolitenessGate | None = None,
                 cookie_store: CookieStore | None = None):
        self.timeout = timeout if timeout is not None else config.DIRECT_PROVIDER_TIMEOUT
        self._gate = gate or _PolitenessGate()
        self.cookie_store = cookie_store or CookieStore()
        self._browser_lock = threading.Lock()
        self._browser_tried = False
        self._browser_worker = None
        self._providers: dict[str, _BaseProvider] = {
            "baidu": BaiduDirectProvider(self.timeout),
            "sogou": SogouDirectProvider(self.timeout),
            "360search": So360DirectProvider(self.timeout),
            "bing": BingDirectProvider(self.timeout),
            "arxiv": ArxivDirectProvider(self.timeout),
            "pubmed": PubMedDirectProvider(self.timeout),
            "crossref": CrossrefDirectProvider(self.timeout),
        }
        for provider in self._providers.values():
            provider.cookie_store = self.cookie_store
            provider.browser_getter = self._get_browser

    def _get_browser(self):
        """返回浏览器工作器（DIRECT_BROWSER_MODE=off 或未安装 playwright 时返回 None）。"""
        if config.DIRECT_BROWSER_MODE == "off":
            return None
        if not playwright_available():
            return None
        with self._browser_lock:
            if not self._browser_tried:
                self._browser_tried = True
                try:
                    self._browser_worker = get_browser_worker()
                except Exception as exc:
                    log_event("direct_browser_init_error", error=type(exc).__name__, detail=str(exc)[:120])
                    self._browser_worker = None
            return self._browser_worker

    def _canonical_names(self, engines: str | None, language: str, categories: str) -> list[str]:
        if not engines:
            groups = default_groups_for(language, categories)
            raw_names = [n for g in groups for n in g.split(",")]
        else:
            raw_names = [n.strip() for n in str(engines).split(",") if n.strip()]
        out: list[str] = []
        unsupported: list[str] = []
        for raw in raw_names:
            key = ENGINE_ALIASES.get(raw.lower(), raw.lower())
            if key in self._providers:
                if key not in out:
                    out.append(key)
            else:
                unsupported.append(raw)
        if unsupported:
            log_event("direct_unsupported_engine", engine=",".join(unsupported[:10]))
        return out

    def _run_engine(
        self, name: str, query: str, max_results: int, language: str, budget: float
    ) -> tuple[str, list[dict], str | None, bool]:
        """Returns (engine, rows, error_msg, succeeded)。

        succeeded=True 表示引擎正常返回（哪怕 0 条），区别于异常/冷却跳过。
        """
        remaining_cd = self._gate.cooldown_remaining(name)
        if remaining_cd > 0:
            return name, [], f"{name} 冷却中（剩余 {int(remaining_cd)}s）", False

        provider = self._providers[name]
        host = urlparse(provider.host).hostname or provider.host
        min_interval = max(config.DIRECT_MIN_INTERVAL, float(getattr(provider, "min_interval", 0.0) or 0.0))
        self._gate.throttle(host, min_interval)
        started = time.monotonic()
        try:
            rows = provider.fetch(query, max_results, language, budget)
            self._gate.on_success(name)
            for rank, r in enumerate(rows):
                r["engine"] = name
                r["engine_rank"] = rank
            log_event("direct_engine_ok", query=query_hash(query), engine=name,
                      count=len(rows), elapsed_ms=int((time.monotonic() - started) * 1000))
            return name, rows, None, True
        except DirectCaptchaError as exc:
            self._gate.on_captcha(name)
            log_event("direct_engine_captcha", query=query_hash(query), engine=name, detail=str(exc))
            return name, [], f"{name} 触发验证码（冷却 {int(config.DIRECT_CAPTCHA_COOLDOWN)}s）", False
        except Exception as exc:
            self._gate.on_failure(name)
            log_event("direct_engine_error", query=query_hash(query), engine=name,
                      error=type(exc).__name__, detail=str(exc)[:160])
            return name, [], f"{name} {type(exc).__name__}: {str(exc)[:80]}", False

    def search(
        self,
        query: str,
        max_results: int = 8,
        language: str = "zh-CN",
        categories: str = "general",
        engines: str | None = None,
        timeout_limit: float | None = None,
    ) -> list[dict]:
        """并发查询组内直连引擎并合并；引擎名/字段与 SearXNGClient 对齐。

        组内单个引擎失败或冷却时不抛错（返回其余引擎结果），与 SearXNG 部分引擎失败
        静默降级行为一致；仅当组内没有任何引擎成功返回时才抛 DirectSearchError。
        """
        if not query or not query.strip():
            return []
        targets = self._canonical_names(engines, language, categories)
        if not targets:
            raise DirectSearchError(
                f"直连模式无支持的引擎（engines={engines!r}）；可用：{', '.join(SUPPORTED_ENGINES)}"
            )

        budget = float(timeout_limit) if timeout_limit is not None else self.timeout
        budget = max(1.5, budget)

        slots: list[tuple[str, list[dict], str | None, bool]] = []
        with ThreadPoolExecutor(max_workers=min(4, len(targets))) as pool:
            futures = []
            for n in targets:
                eng_budget = max(budget, 15.0) if n == "crossref" and timeout_limit is None else budget
                futures.append(pool.submit(self._run_engine, n, query, max_results, language, eng_budget))
            for fut in futures:
                slots.append(fut.result())

        merged: list[dict] = []
        errors: list[str] = []
        any_success = False
        cooldown_skips = 0
        for name, rows, err, ok in slots:
            if ok:
                any_success = True
                merged.extend(rows)
            elif err and "冷却" in err:
                cooldown_skips += 1
            if err:
                errors.append(err)

        if not any_success:
            if cooldown_skips == len(targets):
                raise DirectCooldownError("；".join(errors) or "直连引擎冷却中")
            raise DirectSearchError("；".join(errors) or "直连引擎全部不可用")
        return merged[: max(max_results * 2, max_results)]
