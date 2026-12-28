"""集中路径与运行参数：所有 os.environ 读取点收敛在这里。

不 import bootstrap —— 只依赖标准库，任何模块都可以安全导入。
"""

from __future__ import annotations

import os
import re

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _load_dotenv(path: str | None = None) -> None:
    """可选读取项目根目录 .env（KEY=VALUE），不覆盖已存在的真实环境变量。"""
    env_path = path or os.path.join(BASE_DIR, ".env")
    if not os.path.isfile(env_path):
        return
    try:
        with open(env_path, encoding="utf-8-sig") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                    v = v[1:-1]
                if _ENV_KEY_RE.match(k):
                    os.environ.setdefault(k, v)
    except OSError:
        pass


_load_dotenv()

# ── 本地 SearXNG 实例 ──
SEARXNG_DIR = os.path.join(BASE_DIR, "SearXNGforWindows")
SEARXNG_PYTHON = os.path.join(SEARXNG_DIR, "python", "python.exe")
SEARXNG_WEBAPP = os.path.join(
    SEARXNG_DIR, "python", "Lib", "site-packages", "searx", "webapp.py"
)
SEARXNG_SETTINGS = os.path.join(SEARXNG_DIR, "config", "settings.yml")
SEARXNG_URL = os.getenv("SEARXNG_URL", "http://127.0.0.1:8888")
SEARXNG_TIMEOUT = int(os.getenv("SEARXNG_TIMEOUT", "15"))
SEARXNG_AUTOSTART = os.getenv("SEARXNG_AUTOSTART", "1") not in ("0", "false", "False")
SEARXNG_READY_TIMEOUT = int(os.getenv("SEARXNG_READY_TIMEOUT", "60"))
SEARXNG_HEALTH_TIMEOUT = float(os.getenv("SEARXNG_HEALTH_TIMEOUT", "5"))

# ── 网页抓取 ──
FETCH_TIMEOUT = float(os.getenv("FETCH_TIMEOUT", "15"))
FETCH_MAX_CHARS = 4000
FETCH_MAX_CHARS_MIN = 500
FETCH_MAX_CHARS_MAX = 20000
FETCH_MIN_BLOCK_LEN = 8
FETCH_MAX_BYTES = int(os.getenv("FETCH_MAX_BYTES", str(5 * 1024 * 1024)))
FETCH_MAX_REDIRECTS = int(os.getenv("FETCH_MAX_REDIRECTS", "5"))
FETCH_RESPECT_ROBOTS = os.getenv("FETCH_RESPECT_ROBOTS", "1") not in ("0", "false", "False")
FETCH_ROBOTS_TIMEOUT = float(os.getenv("FETCH_ROBOTS_TIMEOUT", "2"))
FETCH_ALLOWED_CONTENT_TYPES = frozenset({
    "text/html",
    "application/xhtml+xml",
    "text/plain",
})

# ── 搜索工具参数上限 ──
SEARCH_MAX_RESULTS = 15
SEARCH_MULTI_MAX_RESULTS = 10
SEARCH_CACHE_TTL = float(os.getenv("SEARCH_CACHE_TTL", "300"))
SEARCH_CACHE_SIZE = int(os.getenv("SEARCH_CACHE_SIZE", "128"))
SEARCH_CONCURRENCY = int(os.getenv("SEARCH_CONCURRENCY", "3"))
SEARCH_DEADLINE = float(os.getenv("SEARCH_DEADLINE", "30"))
SEARCH_MAX_PER_DOMAIN = int(os.getenv("SEARCH_MAX_PER_DOMAIN", "2"))
SEARCH_FUSION = os.getenv("SEARCH_FUSION", "rrf").lower()
SEARCH_RRF_WEIGHT = float(os.getenv("SEARCH_RRF_WEIGHT", "0.3"))
SEARCH_MIN_SCORE = float(os.getenv("SEARCH_MIN_SCORE", "0.12"))
SEARCH_RELAXED_MIN_SCORE = float(os.getenv("SEARCH_RELAXED_MIN_SCORE", "0.05"))
FETCH_MAX_URLS = int(os.getenv("FETCH_MAX_URLS", "10"))

# ── 直连搜索模式（SEARCH_MODE=direct 时不依赖本地 SearXNG 服务，默认仍为 searxng） ──
SEARCH_MODE = os.getenv("SEARCH_MODE", "searxng").strip().lower() or "searxng"
DIRECT_PROVIDER_TIMEOUT = float(os.getenv("DIRECT_PROVIDER_TIMEOUT", "8"))
DIRECT_MIN_INTERVAL = float(os.getenv("DIRECT_MIN_INTERVAL", "1.0"))
DIRECT_PROVIDER_COOLDOWN = float(os.getenv("DIRECT_PROVIDER_COOLDOWN", "60"))
DIRECT_CAPTCHA_COOLDOWN = float(os.getenv("DIRECT_CAPTCHA_COOLDOWN", "900"))
DIRECT_BAIDU_RESOLVE = os.getenv("DIRECT_BAIDU_RESOLVE", "1") not in ("0", "false", "False", "")
DIRECT_CROSSREF_MAILTO = os.getenv("DIRECT_CROSSREF_MAILTO", "").strip()
# Bing 纯英文多词查询自动加双引号（防止按空格拆词；设 0 关闭）
BING_QUOTE_MULTIWORD = os.getenv("BING_QUOTE_MULTIWORD", "1") not in ("0", "false", "False", "")
# 本地 Cookie 文件（Netscape cookies.txt 或 JSON 数组路径）；浏览器收获 Cookie 的本地缓存路径
DIRECT_COOKIE_FILE = os.getenv("DIRECT_COOKIE_FILE", "").strip()
DIRECT_COOKIE_CACHE = os.getenv(
    "DIRECT_COOKIE_CACHE", os.path.join(BASE_DIR, "runtime", "browser_cookies.json")
).strip()
# Playwright 反爬兜底：fallback（默认，仅搜狗首跑/命中验证码时启用浏览器）或 off
DIRECT_BROWSER_MODE = os.getenv("DIRECT_BROWSER_MODE", "fallback").strip().lower() or "fallback"
DIRECT_BROWSER_HEADLESS = os.getenv("DIRECT_BROWSER_HEADLESS", "1") not in ("0", "false", "False", "")
DIRECT_BROWSER_EXECUTABLE = os.getenv("DIRECT_BROWSER_EXECUTABLE", "").strip()
DIRECT_BROWSER_PROFILE = os.getenv(
    "DIRECT_BROWSER_PROFILE", os.path.join(BASE_DIR, "runtime", "browser_profile")
).strip()
DIRECT_BROWSER_TIMEOUT = float(os.getenv("DIRECT_BROWSER_TIMEOUT", "15"))
# 浏览器兜底在途任务上限（非阻塞信号量；队满时新兜底立即跳过，避免排队超时级联）
DIRECT_BROWSER_MAX_INFLIGHT = int(os.getenv("DIRECT_BROWSER_MAX_INFLIGHT", "3"))

# ── 可选商业搜索后端（默认关闭，仅在 SEARCH_BACKENDS 点名且配了 Key 时启用） ──
SEARCH_BACKENDS = os.getenv("SEARCH_BACKENDS", "searxng").strip()
BOCHA_API_KEY = os.getenv("BOCHA_API_KEY", "").strip()
BOCHA_TIMEOUT = float(os.getenv("BOCHA_TIMEOUT", "15"))
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY", "").strip()
TAVILY_TIMEOUT = float(os.getenv("TAVILY_TIMEOUT", "15"))

# ── Research 层 ──
RESEARCH_MAX_SOURCES = int(os.getenv("RESEARCH_MAX_SOURCES", "5"))
RESEARCH_MAX_SUBQUERIES = int(os.getenv("RESEARCH_MAX_SUBQUERIES", "5"))
RESEARCH_FETCH_CONCURRENCY = int(os.getenv("RESEARCH_FETCH_CONCURRENCY", "3"))
RESEARCH_FETCH_MAX_CHARS = int(os.getenv("RESEARCH_FETCH_MAX_CHARS", "8000"))
RESEARCH_EVIDENCE_CHARS = int(os.getenv("RESEARCH_EVIDENCE_CHARS", "900"))
RESEARCH_LLM_URL = os.getenv("RESEARCH_LLM_URL", "").strip()
RESEARCH_LLM_API_KEY = os.getenv("RESEARCH_LLM_API_KEY", "").strip()
RESEARCH_LLM_MODEL = os.getenv("RESEARCH_LLM_MODEL", "").strip()
RESEARCH_LLM_TIMEOUT = float(os.getenv("RESEARCH_LLM_TIMEOUT", "60"))
# DeepSeek 官方默认配置：设置 DEEPSEEK_API_KEY（或写入 .env）即可同时开启 MCP research 与 Web 研究的模型答案
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip() or "https://api.deepseek.com"
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "").strip()
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-flash").strip() or "deepseek-flash"
# V4 系列思考模式默认由 thinking 开关控制；本地研究生成答案默认关闭思考以保证速度，可设 1 开启
DEEPSEEK_THINKING = os.getenv("DEEPSEEK_THINKING", "0") not in ("0", "false", "False", "")
RESEARCH_RERANK = os.getenv("RESEARCH_RERANK", "0") not in ("0", "false", "False", "")
EMBEDDING_API_URL = os.getenv("EMBEDDING_API_URL", "").strip()
EMBEDDING_API_KEY = os.getenv("EMBEDDING_API_KEY", "").strip()
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "").strip()
EMBEDDING_TIMEOUT = float(os.getenv("EMBEDDING_TIMEOUT", "30"))

# ── MCP 传输与远程 HTTP 服务 ──
MCP_TRANSPORT = os.getenv("MCP_TRANSPORT", "stdio").strip().lower()
MCP_HTTP_HOST = os.getenv("MCP_HTTP_HOST", "127.0.0.1").strip()
MCP_HTTP_PORT = int(os.getenv("MCP_HTTP_PORT", "8000"))
MCP_HTTP_PATH = os.getenv("MCP_HTTP_PATH", "/mcp").strip() or "/mcp"
MCP_HTTP_TOKENS = [
    t.strip() for t in os.getenv("MCP_HTTP_TOKENS", "").split(",") if t.strip()
]
MCP_HTTP_ALLOW_UNAUTHENTICATED = os.getenv(
    "MCP_HTTP_ALLOW_UNAUTHENTICATED", "0"
) not in ("0", "false", "False", "")
MCP_HTTP_RATE_LIMIT_RPM = int(os.getenv("MCP_HTTP_RATE_LIMIT_RPM", "60"))

# ── Web 页面服务（独立于 MCP HTTP，默认内网免密） ──
WEB_HOST = os.getenv("WEB_HOST", "0.0.0.0").strip() or "0.0.0.0"
WEB_PORT = int(os.getenv("WEB_PORT", "8765"))
# 逗号分隔 token；默认留空即关闭令牌认证，配置后自动开启 Bearer / X-API-Key 校验
WEB_TOKENS = [t.strip() for t in os.getenv("WEB_TOKENS", "").split(",") if t.strip()]
WEB_RATE_LIMIT_RPM = int(os.getenv("WEB_RATE_LIMIT_RPM", "120"))
WEB_HEAVY_RPM = int(os.getenv("WEB_HEAVY_RPM", "10"))
WEB_MAX_CONCURRENT_HEAVY = int(os.getenv("WEB_MAX_CONCURRENT_HEAVY", "2"))
WEB_DEFAULT_MAX_RESULTS = int(os.getenv("WEB_DEFAULT_MAX_RESULTS", "15"))
WEB_SEARCH_MAX_RESULTS = int(os.getenv("WEB_SEARCH_MAX_RESULTS", "20"))
WEB_MULTI_MAX_QUERIES = int(os.getenv("WEB_MULTI_MAX_QUERIES", "10"))
# 流式逐引擎检索时单引擎 SearXNG 服务端截断秒数（超时引擎到点交回已返回结果，不拖慢快源）
WEB_STREAM_SOURCE_TIMEOUT = float(os.getenv("WEB_STREAM_SOURCE_TIMEOUT", "4.5"))

# ── 客户端配置 ──
SERVER_NAME = "Relevance-Searcher"
CLIENT_CONFIG_PATH = os.path.join(BASE_DIR, "mcp-clients.json")
LAUNCHER_PATH = os.path.join(BASE_DIR, "run-server.cmd")
