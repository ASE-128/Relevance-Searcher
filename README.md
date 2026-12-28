# Relevance-Searcher MCP Server

相关性搜索引擎服务，提供三种使用形态：**MCP stdio**（默认，6 个工具）、**MCP Streamable HTTP**（远程模式，需 token 认证）与独立 **Web 页面服务**（`web_server.py`，搜索/研究/批量/爬取四个页面）。

Python 第三方依赖内嵌于 `_vendored/`（cp312 构建），仓库可配便携 CPython 3.12（`runtime/python/python.exe`），无需本机 `pip install`。检索主链路默认走**本地 SearXNG**（`SEARCH_MODE=searxng`），也可切到 `SEARCH_MODE=direct` 使用**进程内直连搜索源**，完全不启动也不依赖 SearXNG 服务；两种模式都可并发并入已配 Key 的博查（Bocha）/ Tavily 商业后端，并共用同一套 RRF、过滤、相关性评分与 `ddgs`（yandex）空结果兜底。

## 目录结构

```
mcp-server-dev/
├── server.py            # MCP 入口：解释器引导 → 注册 6 个工具 → stdio / HTTP 启动（薄壳）
├── http_server.py       # Streamable HTTP 传输（Bearer / X-API-Key 认证、按 token 限流，不拉起本地 SearXNG）
├── web_server.py        # 独立 Web 页面与 REST/SSE 接口（默认 0.0.0.0:8765）
├── web_static/          # Web 前端原生 HTML/CSS/JS（无构建步骤、无圆角/无 emoji/无渐变）
├── bootstrap.py         # sys.path 注入（_vendored、pywin32 子路径与 DLL 目录）
├── config.py            # 唯一读取 os.environ / .env 的模块
├── tools.py             # 6 个工具的参数规整（normalize_*）与编排（不依赖 FastMCP）
├── pipeline.py          # WebSearcher / 检索管线：分组并发、商业后端合并、RRF/词法融合、ddgs 兜底
├── direct_providers.py  # SEARCH_MODE=direct 的直连引擎 Provider 与 DirectSearchClient
├── browser_fetcher.py   # 本地 CookieStore（cookies.txt/JSON/浏览器缓存）与独立线程 Playwright 队列
├── backends.py          # SearchBackend 协议与可选博查 / Tavily 适配器
├── searxng_client.py    # SearXNG JSON API 客户端与 settings.yml 引擎名校验
├── searxng_runtime.py   # Windows 本地 SearXNG 就绪探测与自动拉起
├── client_config.py     # mcp-clients.json 幂等生成（stdio 模式使用）
├── research_engine.py   # research 子查询拆解、来源抓取与引用答案/证据包生成
├── promptguard.py       # 网页不可信内容包裹与提示注入风险标记
├── rerank.py            # 可选 embedding 重排（RESEARCH_RERANK=1 时启用）
├── webpage.py           # 网页正文提取、编码回退、长度/偏移钳制
├── crawler.py           # 同域有界 BFS 爬取
├── fetchguard.py        # 抓取安全守卫（SSRF / 重定向 / 大小 / Content-Type / robots）
├── textutil.py          # 分词 / 查询归一 / 日期抽取 / 去重 / 结果富化
├── filters.py           # 域名黑名单（include_domains 覆盖语义 / exclude_domains 强制排除）与质量预过滤
├── scoring.py           # 查询-结果相关性评分
├── fusion.py            # 纯 RRF 融合实现
├── cache.py             # TTL 内存缓存
├── formatting.py        # LLM Markdown / JSON 渲染与部分源不可用提示
├── observability.py     # stderr JSON 结构化观测（绝不写 stdout）
├── eval_metrics.py      # nDCG@K / MRR / Recall@K 指标函数
├── searcher.py          # 兼容外观层（历史导入路径转发）
├── run-server.cmd       # stdio 启动器
├── run-web.cmd          # Web 页面服务一键启动器
├── Dockerfile           # 远程 HTTP 模式镜像（requirements.txt 不强制含 Playwright）
├── tests/               # 离线单测（unittest discover）+ 联网回归 + fixtures + eval 基线
├── scripts/             # 依赖/运行时重建、入口检查、检索评估与浏览器预热脚本
├── overlays/searxng/    # 对 SearXNG submodule 的定制（settings.yml + 引擎补丁）
├── _vendored/           # 内嵌第三方依赖（不入库，由 requirements-vendor.txt 重建）
├── runtime/             # 便携 CPython 与运行时临时/浏览器 profile/Cookie 缓存目录（不入库）
├── semantic-relevance/  # submodule：上游 JS 语义相关性参考库（非 Python 运行时评分实现）
└── SearXNGforWindows/   # submodule：便携 SearXNG（Python 3.11 独立运行时）
```

SearXNG 位于 `SearXNGforWindows/`（自带 Python **3.11**，与 MCP 的 cp312 解释器分离，禁止混用）。直连模式不依赖它，`searxng` 模式可经 `SEARXNG_URL` 指向任意开启 `json` format 的远端 SearXNG。

## 快速启动

### 方式一：默认 SearXNG 模式（`SEARCH_MODE=searxng`）

```bash
cd mcp-server-dev
python server.py          # Windows 且未检测到 8888 就绪实例时自动拉起本地 SearXNG
```

或指定已有 SearXNG 地址：`SEARXNG_URL=http://<host>:8888 python server.py`。MCP 客户端推荐配 `run-server.cmd` 作为启动命令。注意 `run-server.cmd` 首选 `runtime\python.exe`，而便携包默认解压在 `runtime\python\python.exe`：未在 `runtime\python.exe` 放置解释器时启动器回退到 PATH 上的 `python`，请确保 PATH 的 python 是 CPython 3.12。

### 方式二：无 SearXNG 直连模式（`SEARCH_MODE=direct`）

在根目录 `.env` 写 `SEARCH_MODE=direct`（`config.py` 自动加载且不覆盖真实环境变量），或直接设环境变量启动任意入口：

```powershell
$env:SEARCH_MODE="direct"; python server.py                 # stdio MCP
$env:SEARCH_MODE="direct"; $env:MCP_TRANSPORT="streamable-http"; $env:MCP_HTTP_TOKENS="tok"; python server.py
$env:SEARCH_MODE="direct"; python web_server.py --port 8765  # Web 页面服务（顶部状态灯显示“直连模式”）
```

直连模式不调用 `searxng_runtime.ensure_running()`、不写 `mcp-clients.json` 的 `SEARXNG_URL`（stdio `env` 为空对象）、也不校验 SearXNG `settings.yml`。`runtime\python\python.exe` 可直接跑 `server.py` / `web_server.py`（两者在 `import bootstrap` 前已手动把自身目录插入 `sys.path`）。

## 环境变量

所有环境变量与根目录 `.env` 读取都集中在 `config.py`（`.env` 不覆盖真实环境变量）。下表覆盖 `config.py` 全部 76 个环境变量读取点；密钥/Token 默认值列出的“空”指未配置状态（不会展示 `.env` 真实值）。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `SEARXNG_URL` | `http://127.0.0.1:8888` | 本地 SearXNG JSON 接口地址（`direct` 模式默认检索不用） |
| `SEARXNG_TIMEOUT` | `15` | SearXNG HTTP 超时秒数 |
| `SEARXNG_AUTOSTART` | `1` | Windows stdio / Web 启动时是否自动拉起本地 SearXNG（`0` 关闭；`direct` 模式一律不拉起） |
| `SEARXNG_READY_TIMEOUT` | `60` | 等待 SearXNG 就绪秒数 |
| `SEARXNG_HEALTH_TIMEOUT` | `5` | SearXNG `/healthz` 探测超时秒数 |
| `FETCH_TIMEOUT` | `15` | 网页抓取 HTTP 超时秒数 |
| `FETCH_MAX_BYTES` | `空` | 单次抓取响应字节上限 |
| `FETCH_MAX_REDIRECTS` | `5` | 抓取最大重定向次数 |
| `FETCH_RESPECT_ROBOTS` | `1` | 是否遵守 robots.txt（`0` 关闭） |
| `FETCH_ROBOTS_TIMEOUT` | `2` | robots.txt 拉取超时秒数 |
| `SEARCH_CACHE_TTL` | `300` | 检索结果内存缓存有效期秒数 |
| `SEARCH_CACHE_SIZE` | `128` | 检索结果缓存最大条目数 |
| `SEARCH_CONCURRENCY` | `3` | `search_multi` 多查询并发上限 |
| `SEARCH_DEADLINE` | `30` | `search_multi` 单批多查询整体等待时限秒数 |
| `SEARCH_MAX_PER_DOMAIN` | `2` | 默认每域名保留条数（工具入参 `max_per_domain` 默认取此值，范围 1–5） |
| `SEARCH_FUSION` | `rrf` | 融合模式：`rrf`（默认）或 `lexical` |
| `SEARCH_RRF_WEIGHT` | `0.3` | RRF 分与词法分的混合权重（0–1） |
| `SEARCH_MIN_SCORE` | `0.12` | 相关性评分主阈值 |
| `SEARCH_RELAXED_MIN_SCORE` | `0.05` | 主阈值筛空时放宽重试的次阈值 |
| `FETCH_MAX_URLS` | `10` | `fetch` 批量 URL 数上限 |
| `SEARCH_MODE` | `searxng` | 检索主模式：`searxng`（默认，本地/远端 SearXNG JSON）或 `direct`（进程内直连 Provider，脱离 SearXNG） |
| `DIRECT_PROVIDER_TIMEOUT` | `8` | 直连引擎单源超时秒数（`crossref` 未传 `timeout_limit` 时自动放宽到 ≥15s） |
| `DIRECT_MIN_INTERVAL` | `1.0` | 直连引擎对同一目标站点的最小请求间隔秒数（`baidu` ≥2s、`sogou` ≥1.5s） |
| `DIRECT_PROVIDER_COOLDOWN` | `60` | 直连引擎连续失败 3 次后的冷却秒数（60s，短冷却便于自愈） |
| `DIRECT_CAPTCHA_COOLDOWN` | `900` | 直连引擎确认命中验证码且兜底未恢复后的冷却秒数（默认 15 分钟） |
| `DIRECT_BAIDU_RESOLVE` | `1` | 百度结果缺 `mu` 真实链接时是否并发解析 `baidu.com/link`（`0` 关闭） |
| `DIRECT_CROSSREF_MAILTO` | `空` | 可选：直连 Crossref 礼貌池 `mailto` 参数（`crossref` 仅显式 `engines` 点名时调用） |
| `BING_QUOTE_MULTIWORD` | `1` | 直连 Bing 对纯英文多词逐词加双引号（`0` 关闭；对含 CJK/已有引号/含高级算子的查询不加） |
| `DIRECT_COOKIE_FILE` | `空` | 可选：本地 Cookie 文件路径（Netscape `cookies.txt` 或 JSON 数组，按 mtime 自动重载，供 httpx 与 Playwright） |
| `DIRECT_COOKIE_CACHE` | `runtime/browser_cookies.json` | 浏览器自动收获 Cookie 的本地缓存 JSON（百度信任 Cookie 回灌 httpx 的来源之一；搜狗 `SNUID` 不回灌 httpx） |
| `DIRECT_BROWSER_MODE` | `fallback` | Playwright 浏览器兜底：`fallback`（默认，搜狗反爬/百度或 360 验证码时兜底）或 `off`（关闭浏览器） |
| `DIRECT_BROWSER_HEADLESS` | `1` | Playwright 浏览器是否无头运行（`0` 为有头；若窗口被用户关闭，worker 自动重建上下文） |
| `DIRECT_BROWSER_EXECUTABLE` | `空` | 可选：指定浏览器 exe 路径；默认自动选系统 Edge / Chrome / 本机 ms-playwright Chromium |
| `DIRECT_BROWSER_PROFILE` | `runtime/browser_profile` | Playwright 持久化用户数据目录（浏览器自行加密保存 Cookie 与登录态，同目录只允许单实例） |
| `DIRECT_BROWSER_TIMEOUT` | `15` | 浏览器兜底单页加载超时秒数 |
| `DIRECT_BROWSER_MAX_INFLIGHT` | `3` | 浏览器任务同时在途上限（低优先级验证码兜底非阻塞抢占、满即跳过；搜狗取页优先级=1） |
| `SEARCH_BACKENDS` | `searxng` | 商业搜索后端点名列表（如 `bocha,tavily`；只有名字被点名且配了对应 Key 才并发并入） |
| `BOCHA_API_KEY` | `空` | 博查 API Key（未配则自动跳过该后端） |
| `BOCHA_TIMEOUT` | `15` | 博查接口超时秒数 |
| `TAVILY_API_KEY` | `空` | Tavily API Key（未配则自动跳过该后端） |
| `TAVILY_TIMEOUT` | `15` | Tavily 接口超时秒数 |
| `RESEARCH_MAX_SOURCES` | `5` | `research` 默认抓取来源数上限 |
| `RESEARCH_MAX_SUBQUERIES` | `5` | `research` 默认子查询拆解上限 |
| `RESEARCH_FETCH_CONCURRENCY` | `3` | `research` 抓取来源正文的并发数 |
| `RESEARCH_FETCH_MAX_CHARS` | `8000` | `research` 每页抓取正文最大字符数 |
| `RESEARCH_EVIDENCE_CHARS` | `900` | `research` 单条证据最大字符数（与工具 `max_chars` 默认值对应） |
| `RESEARCH_LLM_URL` | `空` | 自定义 OpenAI 兼容 LLM 接口地址；留空且配了 `DEEPSEEK_API_KEY` 时默认走 DeepSeek 官方接口 |
| `RESEARCH_LLM_API_KEY` | `空` | 自定义 `RESEARCH_LLM_URL` 对应的 API Key |
| `RESEARCH_LLM_MODEL` | `空` | 自定义 LLM 模型名（`RESEARCH_LLM_URL` 留空走 DeepSeek 时用 `DEEPSEEK_MODEL`） |
| `RESEARCH_LLM_TIMEOUT` | `60` | LLM 答案生成请求超时秒数 |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | DeepSeek 官方接口基础地址 |
| `DEEPSEEK_API_KEY` | `空` | DeepSeek API Key（建议写根目录 `.env`；配置后 MCP `research` 与 Web 研究默认可生成模型答案） |
| `DEEPSEEK_MODEL` | `deepseek-flash` | DeepSeek 模型：`deepseek-flash`（默认）或 `deepseek-v4-pro`（旧名 `deepseek-chat`/`reasoner` 已退役，禁用） |
| `DEEPSEEK_THINKING` | `0` | DeepSeek V4 思考模式（`0` 默认关闭求速度，`1` 开启 `thinking` 并省略 `temperature`） |
| `RESEARCH_RERANK` | `0` | 是否启用 embedding 重排（`0` 默认关闭；开启需配 `EMBEDDING_API_URL`，失败自动退回原序） |
| `EMBEDDING_API_URL` | `空` | embedding 重排接口地址 |
| `EMBEDDING_API_KEY` | `空` | embedding 接口 API Key |
| `EMBEDDING_MODEL` | `空` | embedding 模型名 |
| `EMBEDDING_TIMEOUT` | `30` | embedding 请求超时秒数 |
| `MCP_TRANSPORT` | `stdio` | MCP 传输方式：`stdio`（默认）或 `streamable-http` |
| `MCP_HTTP_HOST` | `127.0.0.1` | Streamable HTTP 监听地址 |
| `MCP_HTTP_PORT` | `8000` | Streamable HTTP 监听端口 |
| `MCP_HTTP_PATH` | `/mcp` | Streamable HTTP 端点路径（另有免认证 `GET /healthz`） |
| `MCP_HTTP_TOKENS` | `空` | 逗号分隔的 HTTP Bearer / `X-API-Key` token；HTTP 模式未配且未开免认证则拒绝启动 |
| `MCP_HTTP_ALLOW_UNAUTHENTICATED` | `0` | 仅本地调试设 `1` 允许无 token HTTP 启动（默认 `0`） |
| `MCP_HTTP_RATE_LIMIT_RPM` | `60` | 每个 token 独立计算的每分钟请求配额（滑动窗口） |
| `WEB_HOST` | `0.0.0.0` | Web 页面服务监听地址 |
| `WEB_PORT` | `8765` | Web 页面服务监听端口（避开 8888/8000） |
| `WEB_TOKENS` | `空` | 可选：Web API token 列表；默认留空免密（保留按客户端 IP 限流） |
| `WEB_RATE_LIMIT_RPM` | `120` | Web 普通接口每客户端每分钟配额 |
| `WEB_HEAVY_RPM` | `10` | Web 重型接口（research / crawl）每客户端每分钟配额 |
| `WEB_MAX_CONCURRENT_HEAVY` | `2` | Web 重型任务最大并发数（超出返回 `429 busy`） |
| `WEB_DEFAULT_MAX_RESULTS` | `15` | Web 搜索默认返回条数（不影响 MCP 工具默认 8） |
| `WEB_SEARCH_MAX_RESULTS` | `20` | Web 搜索单次最大可选条数 |
| `WEB_MULTI_MAX_QUERIES` | `10` | Web 批量搜索最大查询行数 |
| `WEB_STREAM_SOURCE_TIMEOUT` | `4.5` | Web 流式搜索逐引擎拆分时传给后端的 `timeout_limit` 秒数（SearXNG 服务端截断；直连模式下作为单源 HTTP 时间预算） |

补充说明：检索主源结果为空时，两种模式都会尝试 `ddgs` 库的 `yandex` 后端兜底（串行锁保护；实测 CN 网络下 `ddgs` 仅 yandex 较可用）。代码中的固定上限常量（如 `SEARCH_MAX_RESULTS=15`、`SEARCH_MULTI_MAX_RESULTS=10`、`FETCH_MAX_CHARS=4000`、上下限 500/20000）不走环境变量。

### 直连模式与 Cookie / Playwright 反反爬（`SEARCH_MODE=direct`）

- **默认分组**：中文 general 为 `baidu,sogou,360search` + `bing` 两组并发；英文 general 为 `bing`；`science` 为 `arxiv,pubmed` + `bing`（`crossref` 较慢，仅在显式 `engines="crossref"` 时调用，超时不低于 15s）。
- **显式 `engines` 参数**：直连模式支持 `baidu`、`sogou`、`360search`（别名 `so360`/`so`/`360`）、`bing`、`arxiv`、`pubmed`、`crossref`；不支持的引擎名（如 `duckduckgo`、`brave`）会被忽略并写 stderr 日志。
- **结果与降级语义**：直连结果字段与 `SearXNGClient` 一致（`engine` 使用真实引擎名），进入同一套 RRF/词法排序与过滤管线。组内部分引擎失败/冷却时返回其余引擎结果；默认分组整组冷却/失败（`DirectCooldownError`/`DirectSearchError`）在管线中静默降级（只写 stderr 日志，不挂“部分搜索源不可用”后缀）；用户显式传 `engines` 点名时才把冷却/失败原因放进 `errors`。
- **本地 Cookie（`browser_fetcher.CookieStore`）**：支持 `DIRECT_COOKIE_FILE`（Netscape `cookies.txt` 含 `#HttpOnly_` 行，或浏览器扩展 JSON 数组，自动按 mtime 重载）与浏览器自动收获缓存 `DIRECT_COOKIE_CACHE`。显式文件 Cookie 在同名时优先。
  - **百度信任 Cookie 闭环**：httpx 每次独立请求并显式拼 `CookieStore` 的 Cookie（不用跨查询 Cookie 罐）。实测浏览器验证后的信任 Cookie（`ZFY`/`PSTM`/`BAIDUID`）作为 `Cookie` 头能稳定通过百度（暖 Cookie 实测约 1s、8–9 条 `mu` 真实直链），而 httpx 自己 302 握手出的 Cookie 复用必跳 `bioc`。若带 Cookie 仍撞 `bioc`，则用持久浏览器上下文加载并把最新 Cookie 回写缓存供下轮使用。
  - **搜狗双通道**：搜狗 httpx 不带浏览器收获的 `SNUID`（实测回灌 `SNUID` 4/4 必中反爬页；无 Cookie 裸请求间隔 ≥1.5s 命中率最高），遇反爬走高优先级浏览器队列（`priority=1`）在浏览器内直接取 HTML 结果。`/link?url=` 是 `window.location.replace("真实URL")` 脚本，正则提取后并发解析。
  - **360**：优先用 `data-mdurl` 真实直链并过滤图片聚合卡；识别 `qcaptcha.so.com` 302 验证码。注意 360 `qcaptcha` 若显示“暂时无法解除访问限制”，属于服务端对当前 IP 的拒绝，手动过验证码也不解封，只能冷却或换可信 Cookie/IP。
- **Playwright 工程约束**：
  - `playwright`（`1.66.1`）与 `greenlet` 在 `requirements-vendor.txt` 与内嵌 `_vendored/` 中；标准 `pip install -r requirements.txt`（Docker 镜像）不强制安装，代码在未装 Playwright 时自动关闭浏览器兜底、只走 HTTP 直连，不会报错。
  - 浏览器只在独立守护线程内持有唯一 `sync_playwright` 实例，任务走 `PriorityQueue`；低优先级验证码兜底非阻塞抢占在途信号量（默认 `DIRECT_BROWSER_MAX_INFLIGHT=3`），满即跳过。命中验证码 URL（`bioc`/`qcaptcha`/`wappass`/`antispider`/`/captcha/`）立即返回，不做无谓选择器等待。
  - 持久 `user_data_dir` 全进程单实例（`get_browser_worker()`）；浏览器被用户手动关窗时自动重建上下文重试一次；进程退出经 `atexit` 关闭上下文。`TEMP`/`TMP` 在 `sync_playwright().start()` 前重定向到 `runtime/tmp`。
- **手动预热脚本**：`python scripts/browser_warmup.py [--cookie-file cookies.txt] [--wait-seconds N]` 打开有头持久浏览器供人工过验证/登录；每 2s 自动保存 Cookie 到缓存，按回车、直接关窗或 Ctrl+C 均安全退出并从 profile 补读 Cookie。
- **已知网络/IP 限制**：Bing 在部分 IP 上会忽略引号并把多词查询退化为首词结果（HTTP 与 Chromium 实测一致，`global.bing.com` 返回 `b_no`）；学术直连的 arXiv/PubMed 官方 API 稳定（PubMed 内部加 0.4s 间隔防 NCBI 3 req/s 429），不受 SearXNG 学术组超时影响。

## MCP 工具

### 1. `web_search`

单组搜索，返回格式化 Markdown 文本（可直接注入 LLM 上下文）。工具默认与 MCP 入参上限独立于 Web 页面参数。

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `query` | string | — | 搜索关键词（必填） |
| `max_results` | int | 8 | 返回结果数（1–15） |
| `region` | string | `cn-zh` | 区域：`cn-zh` / `us-en` / `wt-wt` |
| `category` | string | `general` | `general`（普通网页）/ `science`（学术搜索） |
| `engines` | string | — | 指定引擎（逗号分隔），指定后不传类别；支持名单见上方“降级链与路由” |
| `time_range` | string | — | `24h` / `7d` / `30d`，按日期过滤（无日期结果保留） |
| `dedup` | bool | `true` | 是否按归一 URL 与标题指纹去重 |
| `rewrite` | bool | `false` | 是否先删“今天/最新/有什么”等填充词做查询归一 |
| `sort_by` | string | `relevance` | `relevance` 或 `recency`（按日期半衰期衰减） |
| `include_domains` | string | — | 允许覆盖默认黑名单的域名（逗号分隔；不是严格白名单） |
| `exclude_domains` | string | — | 强制排除的域名（逗号分隔） |
| `max_per_domain` | int | 2 | 每域名最多保留条数（1–5） |

### 2. `search_multi`

并行执行多组搜索（并发上限 `SEARCH_CONCURRENCY`，整批等待上限 `SEARCH_DEADLINE`），返回按查询分组的格式化结果。

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `queries` | string[] | — | 搜索关键词列表（必填） |
| `max_results` | int | 5 | 每组返回结果数（1–10） |
| `region` | string | `cn-zh` | 区域 |
| `engines` | string | — | 指定引擎（逗号分隔），默认自动分组 |
| `time_range` | string | — | `24h` / `7d` / `30d` |
| `rewrite` | bool | `false` | 是否先做查询归一 |
| `include_domains` | string | — | 允许覆盖黑名单的域名 |
| `exclude_domains` | string | — | 强制排除的域名 |
| `max_per_domain` | int | 2 | 每域名最多保留条数（1–5） |

### 3. `search_format`

搜索并以 JSON 格式返回结果（`[{title, url, snippet, score, domain, date, ...}]`），供程序化使用。

参数与 `web_search` 相同。

### 4. `fetch`

对应 `tools.fetch`（Python 侧旧名 `tools.fetch_page` 保留兼容）。

支持单个或多个 URL；可选择纯文本或 Markdown，并通过 `start_index` 分页。

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `url` | string / string[] | — | HTTP/HTTPS URL 或 URL 列表 |
| `max_chars` | int | 4000 | 最多返回字符数（500-20000） |
| `start_index` | int | 0 | 正文分页起始字符偏移 |
| `format` | string | `text` | `text` 或 `markdown` |

### 5. `crawl`

同域有界爬取：从入口 URL 做 BFS 抓取站内多个页面（仅跟踪同域链接），复用 `fetch` 的 SSRF/robots/大小守卫，单页失败不影响其他页。

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `url` | string | — | 入口网页 HTTP/HTTPS URL（必填） |
| `max_pages` | int | 5 | 最多抓取页数（1-20） |
| `max_depth` | int | 1 | 最大链接深度（1-2） |
| `max_chars` | int | 4000 | 每页最大字符数（500-20000） |
| `format` | string | `markdown` | `markdown` 或 `text` |

### 6. `research`

研究式检索：自动拆解子查询 → 并行搜索 → 抓取来源正文，返回带 `[编号]` 引用的答案或证据包。配置了 `DEEPSEEK_API_KEY` 或 `RESEARCH_LLM_URL`（配套 Key）时生成模型引用答案，否则返回可核验的证据包；引用只对应实际抓取成功的 URL。网页内容一律作为不可信数据包裹（`promptguard.py` 做提示注入标记与告警），可选 `RESEARCH_RERANK` 开启 embedding 重排（失败自动退回原顺序）。

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `query` | string | — | 研究问题（必填） |
| `max_sources` | int | 5 | 最多抓取并引用的来源数（1-10） |
| `max_chars` | int | 900 | 每条证据的最大字符数（200-4000） |
| `region` | string | `cn-zh` | 区域 |
| `category` | string | `general` | `general` 或 `science` |
| `time_range` | string | — | `24h` / `7d` / `30d`，默认不过滤 |
| `max_subqueries` | int | 5 | 子查询上限（1-5） |
| `include_domains` | string | — | 允许覆盖黑名单的域名（逗号分隔） |
| `exclude_domains` | string | — | 强制排除的域名（逗号分隔） |

## 搜索降级链与路由

两种主模式都由 `pipeline.py` 的 `WebSearcher.search_outcome` 统一编排：组间并发请求 → 汇总各组候选 → `rank_candidates` → 非空则写缓存返回；**仅当最终过滤后结果为空**时，再尝试 `ddgs`（yandex 后端，串行锁）兜底 → 仍为空则返回空结果。

- **商业后端并行并入**：只要 `SEARCH_BACKENDS` 点名了 `bocha` / `tavily` 且配了对应 `BOCHA_API_KEY` / `TAVILY_API_KEY`，`enabled_commercial_backends()` 返回的商业源就与引擎组在同一 `ThreadPoolExecutor` 里**并发请求**并进入同一轮 `raw_groups` 做 RRF（不是串行等待主源失败后才触发）。点名但未配 Key 时只写 stderr 提示并跳过。

默认引擎组对比：

| 场景 | `SEARCH_MODE=searxng`（默认） | `SEARCH_MODE=direct`（直连） |
| --- | --- | --- |
| 学术 `science` | `crossref,pubmed,semantic_scholar,arxiv` + `bing` | `arxiv,pubmed`（直连官方 API）+ `bing`（`crossref` 点名才调） |
| 中文 `general` | `baidu,sogou,360search` + `bing,duckduckgo,brave` | `baidu,sogou,360search` + `bing`（不请求本机网络不可达的 DDG/Brave） |
| 英文 `general` | `bing,duckduckgo,brave`（一组） | `bing`（一组，支持英文逐词引号 `BING_QUOTE_MULTIWORD`） |
| 显式 `engines` | 原样传给 SearXNG（支持其 settings 里的引擎名） | 支持 `baidu,sogou,360search,bing,arxiv,pubmed,crossref`（含别名 `so`/`so360`/`360`） |

补充约束：

- SearXNG 路径显式传 `engines` 时客户端**不传 `categories`**（SearXNG 两者同传会扩展到整类引擎拖慢响应）；流式 Web 路径拆分单引擎传 `timeout_limit` 同理。
- `quark` 因阿里 X5SEC 反爬重复请求必触发验证，未放入默认中文组；`category` 非 `general`/`science` 值会被 `normalize_search_args` 归回 `general`。
- `search_outcome` 的进程内缓存 key 包含查询、条数、`region`、`categories`、`engines`、时间范围、`dedup`/`rewrite`/`sort_by`、黑白名单和 `max_per_domain`；注意**缓存 key 不含 `SEARCH_MODE`**，同一进程内不要在运行中途来回切模式（正常部署一个进程固定一种模式即可）。

## 过滤管线

```
多源候选并行 → 按真实 engine 分桶 RRF 融合（lexical 模式则保序去重）→ URL 归一 + 标题指纹去重
→ 域名黑名单 → 文本质量预过滤 → 相关性评分过滤/排序 → RRF 与词法分加权混合（_blend_relevance）
→ 域名富化 / 时间过滤与排序 → 每域名条数限制（_diversify）→ 截断输出
```

- **域名黑名单**：屏蔽 30+ 低质域名（游戏下载、字典爬虫、SEO 导航等）；`include_domains` 的语义是**覆盖默认黑名单放行这些域**（不是只搜白名单），`exclude_domains` 为强制排除。
- **文本质量预过滤**：乱码、低熵重复、n-gram 重复、链接堆砌、格式异常、SEO 密度、关键词堆砌等，中英文阈值分开。
- **相关性评分**（参考 [semantic-relevance](https://github.com/m4n1shg/semantic-relevance)）：标题 55% + 摘要 35% + URL 10%，含内容类型不匹配扣分与保底分；general 主门槛 `SEARCH_MIN_SCORE`（0.12），筛空后以 `SEARCH_RELAXED_MIN_SCORE`（0.05）放宽重试一次。
- **RRF 与词法混合**：`_blend_relevance` 按 `SEARCH_RRF_WEIGHT`（默认 0.3）混合归一化 RRF 分与词法相关度，重算最终 `score`。
- **学术排序**（`_rank_academic`）：学术域加分（+0.28）、教程站扣分（−0.20），双门槛（学术 ≥0.06 / 非学术 ≥0.16），不走 `_blend_relevance`。

## 嵌入 Python（runtime/）

项目自带便携 CPython 3.12（官方 embeddable 版），解压于 `runtime/python/`。

- **为什么嵌入**：`_vendored/` 内第三方依赖是 **cp312 构建**，用系统 Python 时版本不匹配会导致加载失败；嵌入后可保证任意机器零安装即可运行。
- **版本守卫**：`run-server.cmd` 校验解释器为 CPython 3.12，否则告警。
- **注意**：embeddable 版 `python312._pth` 默认不启用 `site`，因此 **必须** 依赖 `server.py` 手动把 `_vendored/` 与 pywin32 子路径插入 `sys.path`（含 DLL 目录 bootstrap）。请勿删除该逻辑。

## run-server.cmd 便携启动器

`run-server.cmd` 为 MCP 客户端推荐入口，具备以下特性：

- 用 `%~dp0` 解析项目根目录 → **与 CWD 无关、可移植**。
- **Python 解析顺序**：`runtime\python.exe`（项目内嵌）→ 系统 PATH 上的 python。
- **版本守卫**：非 CPython 3.12 时输出告警（cp312 依赖要求）。
- **铁律**：脚本**绝不写 stdout**（破坏 MCP stdio 协议），所有提示/错误走 stderr。

## 注册到 MCP 客户端

### 推荐（便携启动器）

```json
{
  "mcpServers": {
    "Relevance-Searcher": {
      "type": "stdio",
      "command": "cmd.exe",
      "args": ["/c", "d:\\mcp-server-dev\\run-server.cmd"],
      "env": {
        "SEARXNG_URL": "http://127.0.0.1:8888"
      }
    }
  }
}
```

### 任何 MCP 兼容客户端（stdio）

```bash
python d:\mcp-server-dev\server.py
```

> 参考 `mcp-clients.json`（根目录）获取跨客户端复用的标准定义。目录移动时仅需修改 `args` 中的启动器路径。 `client_config.py` 在 `searxng` 模式下写入 `env.SEARXNG_URL`，`direct` 模式下写空 `env`（手动配置直连时写 `"env": {"SEARCH_MODE": "direct"}` 即可）。

### 远程接入（Streamable HTTP，P3）

HTTP 模式不会修改本地 `mcp-clients.json`、也不会拉起 Windows 版 SearXNG。默认 `searxng` 模式下通过 `SEARXNG_URL` 连接外部 SearXNG（需开启 `json` format）；若设 `SEARCH_MODE=direct`，HTTP 模式直接走进程内直连源，**完全不需要外部 SearXNG 实例**。stdio 默认路径行为保持不变。

启动服务端（未配置 `MCP_HTTP_TOKENS` 时默认拒绝启动，防止无认证暴露）：

```bash
# Linux/macOS
export MCP_TRANSPORT=streamable-http MCP_HTTP_TOKENS="token-alice,token-bob" SEARXNG_URL="http://127.0.0.1:8888"
python server.py

# Windows PowerShell
$env:MCP_TRANSPORT="streamable-http"; $env:MCP_HTTP_TOKENS="token-alice,token-bob"; python server.py
```

客户端连接 `http://<host>:8000/mcp`（Claude Code / Cursor / Kimi 等支持远程 MCP 的配置形如）：

```json
{
  "mcpServers": {
    "Relevance-Searcher": {
      "type": "streamable-http",
      "url": "http://127.0.0.1:8000/mcp",
      "headers": { "Authorization": "Bearer token-alice" }
    }
  }
}
```

安全与限流约定：

- 缺失或无效 token 一律返回 `401 {"error":"unauthorized"}`（带 `WWW-Authenticate: Bearer`），不泄露服务器路径。
- 每个有效 token 独立计算 `MCP_HTTP_RATE_LIMIT_RPM` 配额，超限返回 `429 {"error":"rate_limited"}`；`GET /healthz` 免认证且不计配额，供健康检查使用。
- 内部未处理异常对外只返回通用 `500 {"error":"internal_error"}`，不返回异常栈或文件路径。
- 认证模型当前采用静态 API Key（对应总纲 Open question 2 的多人小团队/自托管场景）；公网暴露建议再套一层 HTTPS 反向代理。若需 OAuth 2.1，可后续在 FastMCP `token_verifier` 接入。

#### 结构化输出与工具注解

6 个工具的 `outputSchema` 均为 `{"type":"object","properties":{"result":{"type":"string"}},"required":["result"]}`；MCP 客户端调用结果同时包含文本 `content` 和 `structuredContent: {"result": "..."}`。`search_format` 的 `result` 字符串本身仍是结果 JSON 数组。所有工具都声明 `readOnlyHint=true`、`destructiveHint=false`、`idempotentHint=true`、`openWorldHint=true`。

### Web 页面服务（浏览器直接使用）

独立于 MCP stdio / Streamable HTTP 的 Web 入口（`web_server.py`），零新增后端与前端构建依赖（复用 Starlette/uvicorn + 原生 HTML/CSS/JS），提供四个页面：

- **搜索**：普通网页 / 学术搜索、区域、时间范围、排序、域名过滤、指定引擎；默认返回 15 条（可选 10/15/20）；每张结果卡片支持「抓取正文」抽屉阅读与分页，一键复制 LLM Markdown / JSON。
- **研究**：复用 `research_engine` 的子查询拆解与引用抓取，展示可跳转的 `[n]` 引用、注入风险警告；未配置 `RESEARCH_LLM_URL` 时展示证据包模式；支持复制/导出 Markdown。
- **批量搜索**：多行关键词并行检索、按查询分组展示。
- **抓取 / 爬取**：多 URL 正文提取与同域 BFS 有界爬取，全部复用 `fetchguard` 的 SSRF / 大小 / robots 守卫。

本地启动（Windows 一键脚本或直接 Python 3.12，支持 `--host` / `--port` 参数）：

```cmd
run-web.cmd
runtime\python\python.exe web_server.py --port 8765
```

也可通过 npm 脚本启动（无需 `npm install`，脚本直接转调 `python web_server.py` 并透传 `--host`/`--port`）：

```bash
npm run dev -- --host 0.0.0.0 --port 8765
```

启动后浏览器打开 `http://<主机IP>:8765/`。默认 `searxng` 模式下本机 Windows 启动会自动探测并拉起 SearXNG（复用 8888 实例）；设 `SEARCH_MODE=direct` 时不拉起 SearXNG，顶部状态灯显示“直连模式”（`GET /api/status` 返回 `search_mode` 字段）。`web_server.py` 支持 `--host` / `--port`（也兼容 `PORT` 环境变量），并且自身在 `import bootstrap` 前已注入脚本目录，故 `runtime\python\python.exe web_server.py` 可直接运行。**任何模式都绝不调用** `client_config.ensure_client_config()` 修改 `mcp-clients.json`。默认免令牌（内网场景），保留按客户端 IP 的滑动窗口限流；后续需要令牌保护时设置 `WEB_TOKENS` 重启即可，前端会弹出令牌输入框并仅存入 `sessionStorage`。

DeepSeek 模型答案配置（研究页默认由 DeepSeek 生成带 `[编号]` 引用的答案，未配置时退回证据包）：

- 方式一（全局 / MCP 同步生效）：复制 `.env.example` 为项目根目录 `.env` 并填写 `DEEPSEEK_API_KEY=sk-...`（或设置同名环境变量），重启服务。`.env` 已加入 `.gitignore` 和 `.dockerignore`，不会提交或打进镜像。配置接口为 `https://api.deepseek.com`，默认模型 `deepseek-flash`（DeepSeek-V4.1 Flash，快且低耗；可选 `deepseek-v4-pro`）。思考模式通过 `DEEPSEEK_THINKING` 或弹窗「思考模式」开关控制，默认关闭以快速生成，开启时传 `thinking: {"type":"enabled"}` 并自动省略 `temperature`、放大 `max_tokens`。旧别名 `deepseek-chat` / `deepseek-reasoner` 已于 2026-07 退役，不再使用。
- 方式二（仅浏览器本地使用，不写服务端文件）：点击页面右上角「LLM 设置」（或状态指示灯），粘贴 API Key 并选择模型，点「测试连接」可立即验证 Key 是否有效。Key 仅存在该浏览器 `localStorage`，随研究请求通过 `X-LLM-Key` 请求头传给本服务转发至 DeepSeek，服务端不保存、不回传、不打印。

对外 REST 接口（前缀 `/api/`）：`GET /api/status`、`POST /api/search`、`POST /api/search/stream`（SSE 流式搜索）、`POST /api/search/multi`、`POST /api/fetch`、`POST /api/crawl`、`POST /api/research`、`POST /api/research/stream`（SSE 流式研究），以及免认证健康检查 `GET /healthz`。

流式体验说明：
- **搜索流 `/api/search/stream`**：把默认引擎组拆成单引擎并发请求，并传 `timeout_limit`（默认 `WEB_STREAM_SOURCE_TIMEOUT=4.5` 秒）：SearXNG 模式作为服务端截断秒数；直连模式作为单引擎 HTTP 时间预算（预算小于 6s 时跳过浏览器兜底以保护流式速度）。哪个引擎先返回就先基于已返回候选做一次轻量融合并通过 `partial` 事件推送结果卡片；其余来源完成时持续发 `backend_done` 更新状态，最后推送 `result` 终版结果。前端支持随时「中止」并保留已接收的预览结果。
- **研究流 `/api/research/stream`**：依次推送 `subqueries`（拆解完成即显示）、`searched`、`fetch_start` / `source_fetched`（逐页抓取进度日志）、`citations_ready`（LLM 生成前先渲染引用证据列表）、`llm_start` 与 `result`。
- 不传 `progress_cb` 的 `search_outcome` 与 `research` 默认行为完全不变，MCP 工具与原有评测基线路径不受影响。

容器内运行 Web 页面服务（覆盖默认 CMD；指定 `WEB_PORT=8000` 可直接复用镜像自带的 `/healthz` 健康检查）：

```bash
# 无 SearXNG 自包含运行（推荐，容器直连公网搜索源即可）
docker run --rm -p 8765:8000 \
  -e WEB_PORT=8000 -e SEARCH_MODE=direct \
  relevance-searcher:2.0.0 python web_server.py

# 连接宿主机/外部 SearXNG 运行
docker run --rm -p 8765:8000 \
  -e WEB_PORT=8000 -e SEARCH_MODE=searxng -e SEARXNG_URL="http://host.docker.internal:8888" \
  relevance-searcher:2.0.0 python web_server.py
```

### Docker（P3）

镜像默认以 Streamable HTTP 启动，并在 `Dockerfile` 里预设 `SEARXNG_AUTOSTART=0`、`SEARXNG_URL=http://host.docker.internal:8888`：

```bash
docker build -t relevance-searcher:2.0.0 .

# 方式 1：直连模式（无需外部 SearXNG sidecar，单容器自包含）
docker run --rm -p 8000:8000 \
  -e MCP_HTTP_TOKENS="your-secret-token" \
  -e SEARCH_MODE=direct \
  relevance-searcher:2.0.0

# 方式 2：连接外部 SearXNG（Linux 宿主机建议加 --add-host=host.docker.internal:host-gateway，
# 或将 SEARXNG_URL 指向容器网络可达的地址）
docker run --rm -p 8000:8000 \
  -e MCP_HTTP_TOKENS="your-secret-token" \
  -e SEARXNG_URL="http://host.docker.internal:8888" \
  relevance-searcher:2.0.0

# 容器内入口契约检查
docker run --rm relevance-searcher:2.0.0 python scripts/check_entry.py
```

注意：镜像内用 `requirements.txt` 安装依赖，**不含 Playwright 包**；`direct` 模式下所有 HTTP 直连源（百度/360/搜狗无 Cookie HTTP、Bing、arXiv/PubMed/Crossref）正常工作，浏览器自动兜底因 `playwright` 未安装而自动跳过（也可显式传 `-e DIRECT_BROWSER_MODE=off`）。若坚持在容器里用浏览器兜底，需自行扩展镜像安装 Playwright 及 Chromium 二进制。

### MCP Registry 元数据

根目录 `server.json` 遵循官方 `2025-12-11` schema（`io.github.ase-128/relevance-searcher`，OCI 包 `ghcr.io/ase-128/relevance-searcher:2.0.0`，`streamable-http` 传输，`MCP_HTTP_TOKENS` 标记为 secret 环境变量），`Dockerfile` 已带匹配的 `io.modelcontextprotocol.server.name` label。离线校验可使用固化 schema `tests/fixtures/server-2025-12-11.schema.json`。

正式上架前需先把镜像推送到公开 GHCR，并用官方 `mcp-publisher` 完成 GitHub 命名空间认证后发布：

```bash
mcp-publisher validate server.json
mcp-publisher login github
mcp-publisher publish
```

### 评估门禁与夜间 CI（P3）

`scripts/eval_nightly.py` 跑 50 条 golden queries 的生产 `searcher.search_sync` 路径，计算 nDCG@10 / MRR / Recall@20 与单查询端到端延迟 p95。门禁规则：nDCG@10 相对基线下降**超过 5%**（恰好 5% 通过），或 p95 超过目标（默认 15000 ms）时退出码为 1。

定时与手动触发的区别：
- `workflow_dispatch`（手动触发）严格执行质量与延迟门禁，可通过输入参数 `max_ndcg_drop` / `max_p95_ms` 或仓库变量 `EVAL_MAX_NDCG_DROP` 调整阈值。
- `schedule`（每天定时）跑的是未变更的同一 commit，但真实搜索引擎在云端机房的返回结果会波动（曾出现基线 0.2961 降到 0.2199、相对波动 25.7% 而代码零改动）。因此定时任务默认传 `--report-only`：**把门禁结果完整写入 `nightly-report.json`、生成 GitHub Step Summary 指标表并上传 artifact，但不以退出码判红 workflow**。需要恢复定时严格门禁时，在仓库 Settings → Secrets and variables → Actions → Variables 设置 `EVAL_SCHEDULE_ENFORCE=1`，并建议先用 GitHub 云端环境重算同池基线或设置 `EVAL_MAX_NDCG_DROP`。
- 容器冒烟检查（MCP `/mcp` 401 与 Web `/` 首页）失败时会自动打印 `docker logs`，并用 `curl --retry --retry-all-errors` 容忍 docker-proxy 启动初期的瞬时连接重置。

```bash
python scripts/eval_nightly.py --baseline tests/eval/ci_baseline.json --output nightly-report.json
# 仅在确认基线环境变更后有意刷新基线：
python scripts/eval_nightly.py --write-baseline tests/eval/ci_baseline.json
```

`.github/workflows/p3-ci.yml` 在 push/PR 时跑离线单测、`check_entry.py`、`server.json` 官方 schema 校验、Docker 构建及容器内 HTTP 401 冒烟；每晚（UTC 18:17 / 北京时间 02:17）与手动触发时启动带 JSON API 的 SearXNG 容器执行评估门禁并上传报告。注意：golden set 标注基于真实候选池，nDCG 对 SearXNG 引擎组合与地区网络敏感；`tests/eval/ci_baseline.json` 记录于本机 SearXNG 环境，CI 若使用不同引擎/网络环境应先在同等环境重算基线或用 `vars.EVAL_MAX_P95_MS` 调整延迟目标。

### 直连对比与并集去偏评测脚本（手动联网运行，不进 CI/提交门）

- `scripts/eval_direct_compare.py`：在 `tests/eval/golden_queries.jsonl` 上跑 `--modes searxng,direct` 对比（关闭缓存与 ddgs 兜底，记录 nDCG@10 / MRR / Recall@20 / `domain_hit@10` / 原始候选数 / 空结果数 / p50/p95 延迟及 `raw_by_engine`）。
  - 注意：该 golden 的 `graded_urls` 标注规则是 `auto_pool_relevance_v1`，**候选来自 SearXNG 池**，会偏向 SearXNG 命中的精确 URL（直连独有优质 URL 不得分）。交叉来源对比请优先结合 `domain_hit@10` 与下述并集标注脚本。
- `scripts/eval_union_compare.py`：两种模式各抓一次原始候选并缓存，从 **SearXNG ∪ 直连候选并集** 用同一 `RelevanceScorer` 规则自动打 3/2/1 级标注（`union_pool_relevance_v1`），消除“只从单一来源池挑标注”的偏袒；额外给出 `candidate_graded_recall`（候选池对标注 URL 的覆盖率，区分“上游没抓到”和“排序没排上来”）。注意自动标注仍基于词法打分器、非人工复核。
  ```bash
  # 联网采集候选并生成标注与报告（默认全部写入 dist/ 下，不改动 tests/eval/ 现有基线）
  python scripts/eval_union_compare.py --concurrency 2
  # 复用已缓存候选池纯离线重算（可改 --fusion rrf / lexical 或调整排序阈值后秒级对比）
  python scripts/eval_union_compare.py --reuse-pools --fusion rrf
  ```

最近一次本机实测快照（2026-12-28，50 条 golden 查询，中文本机网络 + 已预热百度信任 Cookie；搜狗当时仍处 IP `/captcha/` 冷却未产出，SearXNG 使用本机 8888 默认配置；自动标注非人工复核，仅供相对参考）：

| 并集标注指标 | SearXNG 模式 | 直连模式 |
| --- | --- | --- |
| nDCG@10 | 0.4712 | **0.6852** |
| MRR | 0.6512 | **0.7513** |
| Recall@20 | 0.4433 | **0.6405** |
| candidate_graded_recall（候选池标注覆盖率） | 0.5600 | **0.9483** |
| domain_hit@10 | 0.88 | **1.00** |
| 平均原始候选 / 最终结果数 | 17.16 / 7.48 | **29.74 / 10.02** |
| 空结果查询数 | 4 | **0** |
| p95 延迟 | 10.38s | **4.42s** |

直连原始候选来源（并集采集轮）：Bing 497、arXiv 450、PubMed 300、360search 117、百度 123（百度中途出现 2 次验证码并自动冷却降级）；SearXNG 同轮为 Bing 497、arXiv 130、PubMed 120、crossref 57、360search 49、搜狗 5。报告与缓存文件默认落在 `dist/`（`union_compare_report.json` / `union_golden_auto.jsonl` / `union_pools_cache.json`）。

## 工作原理

- `server.py` 启动顺序：
  1. 在导入任何第三方库前把脚本目录插入 `sys.path` 并执行 `bootstrap.ensure_sys_path()`（注入 `_vendored/` 与 pywin32 子路径及 DLL 目录）。
  2. 导入 FastMCP、`client_config`、`pipeline`、`searxng_runtime` 等模块并注册 `web_search` / `search_multi` / `search_format` / `fetch` / `crawl` / `research` 6 个工具（名称与 schema 由 `scripts/check_entry.py` 与 `tests/test_p3.py` 约束）。
  3. `main()` 按 `MCP_TRANSPORT` 分流：
     - `streamable-http`（含 `http`）：只做引擎配置告警检查并启动 `http_server`（不碰 `mcp-clients.json`、不拉本地 SearXNG）。
     - `stdio`（默认）：调用 `client_config.ensure_client_config()` 生成/校验 `mcp-clients.json`；`SEARCH_MODE != "direct"` 时调用 `searxng_runtime.ensure_running()`；`_warn_engine_config()`（仅 `searxng` 模式读 `settings.yml` 校验 science 引擎名）后运行 `mcp.run(transport="stdio")`。
- 诊断信息一律写 `stderr`（MCP stdio 的 stdout 只能走协议），本地拉起的 SearXNG stdout/stderr 重定向到 DEVNULL；8888 端口若残留多个 SearXNG 实例会因 `SO_REUSEADDR` 同时监听导致结果随机漂移，调试前保持单实例。
- 检索调用链：`tools.py`（参数规整与格式化）→ `pipeline.searcher` 单例（`SearXNGClient` 或 `DirectSearchClient` + 商业后端 + `ddgs` 兜底 + 过滤排序缓存）→ `tools.py` 附加部分源警告文本。`tools.py` 不依赖 FastMCP，可离线直接单测。

## 更多资料

- `python -m unittest discover -s tests -p "test_*.py"` — 全量离线测试（161 条，含直连 Provider、Cookie/浏览器调度、并集评测、Web 服务与 P0–P3 测试，全部 mock 不联网）。
- `python tests/test_units.py` — pre-commit 钩子执行的快速离线单测（34 条，约 0.02s）。
- `tests/test_searcher_regression.py` — 联网回归基准：过滤管线断言 + 4 组真实查询（词典类/天气类结果与同题重复必须为 0），手动跑。
- `scripts/` — `bootstrap-vendor.ps1`（重建 `_vendored`）、`bootstrap-runtime.ps1`（重建便携 Python）、`apply-searxng-overlay.ps1`（应用 SearXNG overlay）、`browser_warmup.py`（本地 Cookie 预热）、`eval_direct_compare.py` / `eval_union_compare.py`（对比评测）。
- `overlays/searxng/` — 本项目对 SearXNG 的全部定制（`config/settings.yml` + 引擎补丁），上游更新不会覆盖它。

## 版本管理与依赖重建

本仓库只追踪「属于本项目的东西」：第三方依赖要么用 submodule 钉住上游 commit，要么用脚本离线重建。

| 路径 | 处理方式 |
|------|----------|
| `searcher.py` / `server.py` / `tests/` / `scripts/` / `run-server.cmd` | 入库 |
| `semantic-relevance/` | submodule（上游 `M4n1shG/semantic-relevance`） |
| `SearXNGforWindows/` | submodule（上游 `mbaozi/SearXNGforWindows`），本地定制放在 `overlays/searxng/` |
| `_vendored/` | 不入库，用 `requirements-vendor.txt`（46 个锁定包，含 Playwright/greenlet）+ `scripts/bootstrap-vendor.ps1` 重建 |
| `runtime/` | 不入库，用 `scripts/bootstrap-runtime.ps1` 重建（缺失时 `run-server.cmd` 回退 PATH 上的 python 3.12） |
| `mcp-clients.json` / `__pycache__/` / `*.log` / `*.bak` | 生成物，已在 `.gitignore` 中排除 |

> 为什么 SearXNG 的定制不放在 submodule 里：submodule 只记录上游 commit 指针，在它内部做的修改属于「游离的脏工作区」，不会被父仓库记录。因此本仓库把定制抽成 overlay（整份 `settings.yml` + 引擎补丁），部署后用幂等脚本重新应用。

首次克隆后：

```powershell
git submodule update --init --recursive        # 仅 searxng 模式需要 SearXNGforWindows；纯 direct 模式可跳过子模块与 overlay
pwsh -File scripts/apply-searxng-overlay.ps1   # searxng 模式应用本地定制（幂等脚本需保留 UTF-8 BOM）
pwsh -File scripts/bootstrap-vendor.ps1        # 可选：按 requirements-vendor.txt 重建 _vendored
pwsh -File scripts/bootstrap-runtime.ps1       # 可选：重建便携 CPython 3.12.3 到 runtime/python
python -m unittest discover -s tests -p "test_*.py"   # 离线全量测试（提交前应全绿）
python tests/test_searcher_regression.py       # 联网回归（手动跑，不进钩子）
```

## 提交前门（Git 钩子）

`hooks/` 通过 `core.hooksPath` 生效（随仓库版本化，不往 `.git/hooks` 里拷文件）：

| 钩子 | 做什么 | 跳过方式 |
|------|--------|----------|
| `hooks/pre-commit` | 跑 `tests/test_units.py`（34 条离线单测，约 0.02s、零网络），失败即阻止提交 | `git commit --no-verify` 或 `SKIP_UNIT_TESTS=1 git commit ...` |
| `hooks/pre-push` | 跑 `scripts/check_entry.py`：确认 `server` 可导入且仍注册目标 6 个工具，防止拆分/改名把入口弄断 | `git push --no-verify` 或 `SKIP_IMPORT_CHECK=1 git push` |

安装（一次即可，仅影响本仓库）：

```powershell
pwsh -File scripts/install-git-hooks.ps1              # 等价于 git config core.hooksPath hooks
pwsh -File scripts/install-git-hooks.ps1 -Uninstall    # 卸载，回到 .git/hooks
```

需要联网的 `tests/test_searcher_regression.py` **不进钩子**，手动运行即可 —— 它的耗时可随网络波动，塞进提交路径只会逼人天天 `--no-verify`。
调试钩子时可用 `UNIT_TEST_FILE=...` 指向别的测试文件。
