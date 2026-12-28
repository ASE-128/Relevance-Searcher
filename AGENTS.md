# AGENTS.md

相关性搜索 MCP 服务器（默认 stdio，Windows 便携优先；P3 增加可选 Streamable HTTP / Docker）。详细背景见 `README.md` 与 `.github/copilot-instructions.md`，本文件只记容易踩的坑。

## 命令

在仓库根目录执行，使用 CPython 3.12（`runtime/python/python.exe` 或 PATH 上的 python）：

```bash
python tests/test_units.py                 # 离线单测（34 条，约 0.05s）
python -m unittest discover -s tests -p test_units.py -k test_decode_utf8   # 单条测试
python scripts/check_entry.py              # 入口可导入且恰好注册目标 6 个工具
python -m unittest discover -s tests -p "test_*.py"   # 全量离线测试（161 条，含 Web 服务 23 条）
python tests/test_searcher_regression.py   # 联网回归，手动跑，不要放进提交路径
python scripts/eval_union_compare.py         # SearXNG 与 direct 并集候选去偏对比（联网手动跑；--reuse-pools 纯离线复算）
```

JS 子模块（与 Python 运行时无关）：`cd semantic-relevance; npm run build`（或 `npm run dev`）。

## 提交门

- `hooks/` 已通过 `core.hooksPath=hooks` 生效；新克隆用 `pwsh -File scripts/install-git-hooks.ps1`。
- pre-commit 跑离线单测，pre-push 跑 `scripts/check_entry.py`。
- 跳过：`SKIP_UNIT_TESTS=1` / `SKIP_IMPORT_CHECK=1`（或 `--no-verify`）。临时换测试文件用 `UNIT_TEST_FILE=...`。

## 硬约束

- `server.py` 中 `bootstrap.ensure_sys_path()` 必须先于任何第三方 import；embeddable Python 未启用 `site`，`_vendored/` 与 pywin32 子路径/ DLL 目录全靠它注入。
- MCP 走 stdin/stdout：任何模块都不得往 stdout 打印诊断信息，一律用 stderr。启动的 SearXNG 已重定向到 DEVNULL。
- 改工具签名/描述时同步 `server.py`（schema）与 `tools.py`（实现），并保持 6 个工具（`web_search` / `search_multi` / `search_format` / `fetch` / `crawl` / `research`）；pre-push 会断言精确工具集合。MCP 的 `fetch` 对应 `tools.fetch`，旧名 `tools.fetch_page` 仅为 Python 兼容别名。
- 检索默认 RRF（`SEARCH_FUSION=rrf`、`SEARCH_RRF_WEIGHT=0.3`），按结果真实 `engine` 分桶融合；`max_per_domain` 已纳入缓存 key，改参数链路时同步 `_cache_key`。
- 商业后端只在 `SEARCH_BACKENDS` 点名且配了 `BOCHA_API_KEY` / `TAVILY_API_KEY` 时启用（实现于 `backends.py`），不得破坏默认零 Key 路径。
- `include_domains` 语义为“覆盖默认黑名单”（不是严格白名单），`exclude_domains` 为强制排除；两者实现于 `filters.py` 的 `DomainBlacklist.filter`。
- 环境变量与共享上限只在 `config.py` 读取；工具入参规整只在 `tools.py` 的 `normalize_*`。
- DeepSeek / LLM：`config.py` 会加载根目录 `.env`（不覆盖真实环境变量；`.env` 已入 `.gitignore`/`.dockerignore`）。`DEEPSEEK_API_KEY` 未配 `RESEARCH_LLM_URL` 时默认走 `https://api.deepseek.com/chat/completions`。现行模型为 `deepseek-flash`（默认）/`deepseek-v4-pro`（旧名 `deepseek-chat`/`deepseek-reasoner` 已于 2026-07 退役，禁用）。思考模式由 `thinking` 开关控制（`llm_options["thinking"]` / `DEEPSEEK_THINKING` / 请求头 `X-LLM-Thinking`），开启时传 `thinking:{"type":"enabled"}` 且不带 `temperature`、需较大 `max_tokens`。`research` 支持可选 `llm_options={"api_key","model","thinking"}`（Web 端经 `X-LLM-*` 请求头传入），**严禁修改全局 config 属性或把 Key 写进响应/日志**。
- HTTP 模式（`MCP_TRANSPORT=streamable-http`）由 `http_server.py` 提供认证（`MCP_HTTP_TOKENS`，Bearer / `X-API-Key`）与按 token 隔离的限流；HTTP 分支不得调用 `client_config.ensure_client_config()` 或 `searxng_runtime.ensure_running()`（容器内无 Windows SearXNG）。stdio 分支保持不变。
- 6 个工具的 `structuredContent` 为 FastMCP 自动包装的 `{"result": text}`，`outputSchema` 与 `annotations` 在 `server.py` 维护；改返回类型或装饰器需跑 `tests/test_p3.py` 的 schema 校验。`server.json` 变更须重新过官方 schema 校验，并与 `Dockerfile` 的 `io.modelcontextprotocol.server.name` label 一致。
- `searcher.py` 只是兼容外观层，新逻辑放 `pipeline.py` / `textutil.py` / `filters.py` / `scoring.py` / `formatting.py`。
- `SEARCH_MODE`（默认 `searxng`）为 `direct` 时，`pipeline` 的默认引擎组改走 `direct_providers.py`（`DirectSearchClient` 接口与 `SearXNGClient.search` 对齐），stdio / Web 不调用 `searxng_runtime.ensure_running()`；直连模式 `engines` 支持 `baidu,sogou,360search,bing,arxiv,pubmed,crossref`，部分引擎失败/冷却不得整组抛错（全失败才抛 `DirectSearchError`，默认组整体冷却抛 `DirectCooldownError` 静默降级）。百度 HTTP 直连每次查询须独立 `httpx` 请求，切勿复用跨查询 Cookie 罐（httpx 自己 302 握手出的 Cookie 必跳 bioc），但**浏览器验证过的信任 Cookie（ZFY/PSTM/BAIDUID）作为显式 `Cookie` 头放进 httpx 实测稳定通过**，故百度 httpx 默认带 `CookieStore` 全量 Cookie、遇 bioc 再走浏览器刷新 Cookie 回灌缓存；用户本地 Cookie 可通过 `DIRECT_COOKIE_FILE` 注入或经 `browser_fetcher.py` / `scripts/browser_warmup.py` 进浏览器上下文；**搜狗 httpx 不要回灌浏览器收获的 `SNUID`**（实测必跳验证码，搜狗 httpx 用无 Cookie 裸请求，反爬时走 priority=1 浏览器队列直接取 HTML）。
- `browser_fetcher.py` 的 `playwright` 必须在 `BrowserWorker` 专属守护线程内惰性 import 与调用（严禁在调用方多线程里共享 `sync_playwright` 句柄，否则 greenlet 跨线程报错），且 `TEMP`/`TMP` 必须在 `sync_playwright().start()` **之前**改好（Node 驱动子进程只在 start 时继承环境快照，否则默认 Temp 目录 EPERM）；持久化 `user_data_dir` 全进程只能开一个实例，统一走 `get_browser_worker()` 单例。

## 仓库结构陷阱

- `SearXNGforWindows/`、`semantic-relevance/` 是 submodule，直接在内部改动不会被父仓库记录。SearXNG 定制放 `overlays/searxng/`，用 `pwsh -File scripts/apply-searxng-overlay.ps1` 幂等应用。
- `_vendored/`（cp312 依赖）和 `runtime/` 是生成物、已在 `.gitignore`；重建用 `scripts/bootstrap-vendor.ps1` / `scripts/bootstrap-runtime.ps1`，不要当源码改。
- SearXNG 自带的是 Python **3.11**，不能拿来跑 MCP 服务器（`_vendored` 是 cp312 构建）。
- `run-server.cmd` 先找 `runtime\python.exe`，但便携运行时实际在 `runtime\python\python.exe`；干净检出时会回退到 PATH 上的 python，所以 PATH 里要有 3.12。
- 便携 Python（`runtime\python\python.exe`）启用了 `python312._pth`，**不会**把脚本所在目录加入 `sys.path`，因此直接运行 `runtime\python\python.exe web_server.py` 会连 `bootstrap` 都找不到；`web_server.py` 与 `server.py` 已在 `import bootstrap` 前手动把 `__file__` 所在目录插入 `sys.path`（仅依赖 `os`/`sys` 标准库，不要删掉）。测试 `server.py` 时禁止带参数直接运行触发 `main()`（它会写 `mcp-clients.json` 并启动 stdio），改用 `-c "import server"`。
- `semantic-relevance/` 只是上游 JS/Vite 包，不是本服务器的评分实现。
- SearXNG 显式传 `engines` 时不要再传 `categories`：SearXNG 会扩展到整类引擎，把慢源/验证码源拖进来导致每次卡满超时；`searxng_client.py` 已处理。
- 8888 端口若残留多个 SearXNG `webapp.py` 进程（Windows `SO_REUSEADDR` 可同时监听），不同实例的引擎封禁状态会导致同查询结果随机漂移；调试验证前保持单实例。结束 SearXNG 进程时按 `Name -eq "python.exe"` 过滤，别让 PowerShell 匹配到自身命令行。
- 运行 overlay 脚本用 `powershell -ExecutionPolicy Bypass -File scripts/apply-searxng-overlay.ps1`；脚本已带 UTF-8 BOM，勿去 BOM 或转无 BOM（PS 5.1 会把中文当 GBK 解析报错）。
- Web 页面服务是独立入口 `web_server.py`（默认 `0.0.0.0:8765`，见 `WEB_PORT`），不要把它塞进 `server.py` 的 `MCP_TRANSPORT` 分支或 `http_server.py`：前者受 P3 测试约束不得拉起 Windows SearXNG，后者中间件会拦截所有非 `/healthz` 路径。Web 默认免 `WEB_TOKENS`（按 IP 限流保留），绝不能调用 `client_config.ensure_client_config()`。前端不可信文本只准走 `textContent`（严禁 `innerHTML` 拼接）。Web 前端约束为无圆角/无 emoji/无渐变（CSS 有全局 `border-radius: 0 !important` 兜底）且主字体为衬线，页面保持少提示文案（完成态自动隐藏进度面板）。流式接口 `/api/search/stream` 与 `/api/research/stream` 靠 `search_outcome` / `research` 的可选 `progress_cb` 驱动（流式搜索拆单引擎并传 `timeout_limit`），默认不传回调的路径必须保持不变。
- `.gitattributes` 固定行尾：`hooks/*`、`*.sh` 必须 LF，`*.cmd`、`*.ps1` 必须 CRLF。不要批量转换行尾。
