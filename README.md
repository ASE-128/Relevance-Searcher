# Relevance-Searcher MCP Server

将相关性搜索引擎封装为 **MCP 服务器**，通过 stdio 协议与 MCP 客户端通信。**零外部依赖**——所有第三方包已在 `_vendored/` 内嵌，且**嵌入便携 CPython 3.12**（`runtime/`），无需本机预装 Python。

## 目录结构

```
mcp-server-dev/
├── server.py           # MCP 入口：引导解释器 → 注册 6 个工具 → 启动 stdio（薄壳）
├── bootstrap.py        # 解释器引导：_vendored / pywin32 注入 sys.path（必须先于三方导入）
├── config.py           # 路径与运行参数（os.environ 读取点唯一化）
├── tools.py            # 工具纯逻辑：参数规整 → 检索调用 → 渲染（不依赖 FastMCP）
├── webpage.py          # 网页正文抓取（解码回退 + 正文提取，纯函数可单测）
├── crawler.py          # 同域有界 BFS 抓取（供 crawl 工具）
├── backends.py         # SearchBackend 协议与博查/Tavily 可选适配（默认关闭）
├── searxng_runtime.py  # 本地 SearXNG 生命周期（就绪探测 / 自动拉起）
├── searxng_client.py   # SearXNG JSON API 客户端
├── client_config.py    # mcp-clients.json 生成与幂等回写
├── pipeline.py         # 检索管线编排（WebSearcher + searcher 单例）
├── textutil.py         # 分词 / 查询归一 / 日期抽取 / 去重 / 结果富化
├── filters.py          # 域名黑名单、词典/天气等参考类站点守卫、质量预过滤
├── scoring.py          # 查询-结果相关性评分
├── formatting.py       # 结果渲染（LLM 上下文文本 / JSON）
├── searcher.py         # 兼容外观层：旧导入路径仍可用，实现已拆到上述模块
├── __init__.py         # 包定义
├── __main__.py         # python -m 启动入口
├── run-server.cmd      # 便携启动器（首选 runtime 解释器，缺失则回退 PATH）
├── tests/              # test_units.py（离线单测）+ test_searcher_regression.py（联网回归）
├── scripts/            # 依赖重建与 SearXNG overlay 应用脚本
├── overlays/searxng/   # 本项目对 SearXNG 的定制（settings.yml + 引擎补丁）
├── _vendored/          # 内嵌第三方依赖（不入库，可由锁文件重建）
├── runtime/            # 便携 CPython 3.12 embeddable（不入库，可重建）
├── semantic-relevance/ # submodule：上游语义相关性库
├── SearXNGforWindows/  # submodule：便携 SearXNG（本地定制见 overlays/）
└── mcp-clients.json    # 跨客户端复用的服务注册定义（生成物，不入库）
```

SearXNG 实例位于 `SearXNGforWindows/` 目录（便携版 Python 3.11 环境，含 300+ 引擎配置）。

## 快速启动

**无需本机安装任何依赖**。运行前请确认 SearXNG 可用，或由 `server.py` 自动拉起：

```bash
cd mcp-server-dev
python server.py
```

推荐通过便携启动器 `run-server.cmd` 启动（自动解析项目根、首选 `runtime\python.exe`）：

```cmd
run-server.cmd
```

或指定 SearXNG 地址（可选，不配则自动降级到 DuckDuckGo）：

```bash
SEARXNG_URL=http://127.0.0.1:8888 python server.py
```

## 环境变量

| 变量                     | 默认值                     | 说明                        |
| ---------------------- | ----------------------- | ------------------------- |
| `SEARXNG_URL`          | `http://127.0.0.1:8888` | 本地 SearXNG 实例地址             |
| `SEARXNG_TIMEOUT`      | `15`                    | 搜索超时秒数                     |
| `SEARXNG_AUTOSTART`    | `1`                     | MCP 启动时是否自动拉起 SearXNG（`0` 关闭） |
| `SEARXNG_READY_TIMEOUT`| `60`                    | 等待 SearXNG 就绪秒数             |
| `SEARCH_CACHE_TTL` | `300` | 搜索缓存有效期（秒） |
| `SEARCH_CACHE_SIZE` | `128` | 搜索缓存条目上限 |
| `SEARCH_CONCURRENCY` | `3` | 多查询并发上限 |
| `SEARCH_DEADLINE` | `30` | 单组多查询等待时限（秒） |
| `FETCH_MAX_BYTES` | `5242880` | 单次抓取响应上限 |
| `FETCH_MAX_REDIRECTS` | `5` | 抓取重定向上限 |
| `FETCH_RESPECT_ROBOTS` | `1` | 是否遵守 robots.txt（`0` 关闭） |
| `RESEARCH_MAX_SOURCES` | `5` | `research` 默认抓取来源上限 |
| `RESEARCH_MAX_SUBQUERIES` | `5` | `research` 默认子查询拆解上限 |
| `RESEARCH_LLM_URL` | 空 | `research` 的答案生成 LLM 地址；留空时返回证据包 |
| `RESEARCH_RERANK` | `0` | 是否启用 embedding 重排（需配置 `EMBEDDING_API_URL`） |
| `SEARCH_FUSION` | `rrf` | 融合模式（默认 `rrf`，设 `lexical` 退回纯词法） |
| `SEARCH_RRF_WEIGHT` | `0.3` | RRF 与词法分的混合权重（0.3 为当前基线不降点） |
| `SEARCH_BACKENDS` | `searxng` | 后端列表，可追加 `bocha` / `tavily`（需配 Key，默认关闭） |
| `BOCHA_API_KEY` / `TAVILY_API_KEY` | 空 | 博查 / Tavily API Key，未配置时对应后端自动跳过 |
| `MCP_TRANSPORT` | `stdio` | 设为 `streamable-http` 启动远程 HTTP 模式；默认 stdio 行为完全不变 |
| `MCP_HTTP_HOST` / `MCP_HTTP_PORT` | `127.0.0.1` / `8000` | HTTP 监听地址与端口（容器内设 `0.0.0.0`） |
| `MCP_HTTP_PATH` | `/mcp` | Streamable HTTP 端点路径；另有免认证健康检查 `GET /healthz` |
| `MCP_HTTP_TOKENS` | 空 | 逗号分隔的 API token；每个 token 视为独立租户，支持 `Authorization: Bearer` 或 `X-API-Key` |
| `MCP_HTTP_RATE_LIMIT_RPM` | `60` | 每租户每分钟请求上限（按 60s 滑动窗口，各 token 配额隔离） |
| `MCP_HTTP_ALLOW_UNAUTHENTICATED` | `0` | 仅本地调试可设 `1` 跳过 token；生产/容器必须配置 `MCP_HTTP_TOKENS` |

不配置 SearXNG 时自动降级到 DuckDuckGo（CN 网络下仅 yandex 后端可用）。

## MCP 工具

### 1. `web_search`

单组搜索，返回格式化 Markdown 文本（可直接注入 LLM 上下文）。

| 参数            | 类型     | 默认值       | 说明                                |
| ------------- | ------ | --------- | --------------------------------- |
| `query`       | string | —         | 搜索关键词（必填）                         |
| `max_results` | int    | 8         | 返回结果数（1-15）                       |
| `region`      | string | `cn-zh`   | 区域：`cn-zh` / `us-en` / `wt-wt`      |
| `category`    | string | `general` | 类别：`general`（普通网页）/ `science`（学术搜索） |
| `include_domains` | string | — | 允许覆盖黑名单的域名（逗号分隔） |
| `exclude_domains` | string | — | 逗号分隔强制排除的域名 |
| `max_per_domain` | int | 2 | 每域名最多保留条数（1-5） |

### 2. `search_multi`

并行多组搜索，返回多组格式化结果。

| 参数            | 类型       | 默认值     | 说明            |
| ------------- | -------- | ------- | ------------- |
| `queries`     | string[] | —       | 搜索关键词列表（必填）   |
| `max_results` | int      | 5       | 每组返回结果数（1-10） |
| `region`      | string   | `cn-zh` | 区域            |
| `include_domains` | string | — | 允许覆盖黑名单的域名（逗号分隔） |
| `exclude_domains` | string | — | 强制排除的域名 |
| `max_per_domain` | int | 2 | 每域名最多保留条数（1-5） |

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

研究式检索：自动拆解子查询 → 并行搜索 → 抓取来源正文，返回带 `[编号]` 引用的答案或证据包。配置了 `RESEARCH_LLM_URL` / `RESEARCH_LLM_MODEL` 时生成引用答案，否则返回可核验的证据包；引用只对应实际抓取成功的 URL。网页内容一律作为不可信数据包裹（`promptguard.py` 做提示注入标记与告警），可选 `RESEARCH_RERANK` 开启 embedding 重排（失败自动退回原顺序）。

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

```
SearXNG（本地元搜索，可经 SEARCH_BACKENDS 并入已配置商业源） → DuckDuckGo（yandex 后端） → 空结果
```

按查询类型路由引擎组：

| 场景            | 引擎组                                                        | 说明                          |
| ------------- | ---------------------------------------------------------- | --------------------------- |
| 学术 `science` | `crossref,pubmed,semantic_scholar,arxiv` + `bing` | 学术库需在 settings 中 `disabled: false`；baidu/sogou 无 science 类别 |
| 中文 general   | `baidu,sogou,360search` + `bing,duckduckgo,brave` | 两组并发请求；quark 因 X5SEC 反爬被排除 |
| 英文 general   | `bing,duckduckgo,brave` | 两组以上候选按真实 `engine` 分桶做默认 RRF 融合（权重 0.3） |

> 显式指定 `engines` 时客户端不再传 `categories`（SearXNG 两者同传会扩展到整类引擎并拖慢响应）。

## 过滤管线

```
SearXNG 多引擎并行 → URL 去重 → 域名黑名单 → 文本质量预过滤 → 相关性评分排序 → 截断输出
```

- **域名黑名单**：屏蔽 30+ 低质域名（游戏下载、字典爬虫、SEO 导航等）。
- **文本质量预过滤**（借鉴 opc_data_filtering + 中文信号）：乱码、低熵重复、n-gram 重复、链接堆砌、格式异常、SEO 密度、关键词堆砌等，中英文阈值分开。
- **相关性评分**（参考 [semantic-relevance](https://github.com/m4n1shg/semantic-relevance)）：标题 55% + 摘要 35% + URL 10%，含内容类型不匹配扣分与保底分；general 门槛 0.12，筛空后以 0.05 放宽重试一次。
- **学术排序**（`_rank_academic`）：学术源域名 +0.28、教程站 −0.20，双门槛（学术 ≥0.06 / 非学术 ≥0.16）。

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

> 参考 `mcp-clients.json`（根目录）获取跨客户端复用的标准定义。目录移动时仅需修改 `args` 中的启动器路径。

### 远程接入（Streamable HTTP，P3）

HTTP 模式不会修改本地 `mcp-clients.json`、也不会拉起 Windows 版 SearXNG；通过 `SEARXNG_URL` 指向可达的 SearXNG（需开启 `json` format）。stdio 默认路径完全不变。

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

### Docker（P3）

镜像默认以 Streamable HTTP 启动，并通过 `SEARXNG_URL` 连接外部 SearXNG（容器内不会启动 Windows SearXNG）：

```bash
docker build -t relevance-searcher:2.0.0 .
docker run --rm -p 8000:8000 \
  -e MCP_HTTP_TOKENS="your-secret-token" \
  -e SEARXNG_URL="http://host.docker.internal:8888" \
  relevance-searcher:2.0.0

# 容器内入口契约检查
docker run --rm relevance-searcher:2.0.0 python scripts/check_entry.py
```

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

```bash
python scripts/eval_nightly.py --baseline tests/eval/ci_baseline.json --output nightly-report.json
# 仅在确认基线环境变更后有意刷新基线：
python scripts/eval_nightly.py --write-baseline tests/eval/ci_baseline.json
```

`.github/workflows/p3-ci.yml` 在 push/PR 时跑离线单测、`check_entry.py`、`server.json` 官方 schema 校验、Docker 构建及容器内 HTTP 401 冒烟；每晚（UTC 18:17 / 北京时间 02:17）与手动触发时启动带 JSON API 的 SearXNG 容器执行评估门禁并上传报告。注意：golden set 标注基于真实候选池，nDCG 对 SearXNG 引擎组合与地区网络敏感；`tests/eval/ci_baseline.json` 记录于本机 SearXNG 环境，CI 若使用不同引擎/网络环境应先在同等环境重算基线或用 `vars.EVAL_MAX_P95_MS` 调整延迟目标。

## 工作原理

- `server.py` 启动时：
  1. `bootstrap.ensure_sys_path()` 把 `_vendored/` 及 pywin32 子路径插入 `sys.path`（零依赖运行的前提，必须先于任何三方导入）。
  2. `searxng_runtime.ensure_running()` 探测并拉起本地 SearXNG（`/healthz` 可达即跳过）。
  3. 以 stdio 模式运行 FastMCP，注册 `web_search` / `search_multi` / `search_format` / `fetch` / `crawl` / `research` 六个工具。
     `web_search` 额外支持 `engines` / `time_range` / `dedup` / `rewrite` / `sort_by`，默认值与旧行为一致。
- `pipeline.py` 实现多引擎并行搜索 + 三级过滤管线 + 学术排序；`tools.py` 只做参数规整与渲染，`searcher.py` 保留为兼容外观层。
- SearXNG 使用捆绑 Python **3.11**（与 `_vendored` 的 3.12 不同），两者解释器分离，勿混用。

## 更多资料

- `tests/test_searcher_regression.py` — 回归基准：过滤管线断言 + 4 组真实查询（词典类/天气类结果与同题重复必须为 0）。
- `scripts/` — `bootstrap-vendor.ps1`（重建 `_vendored`）、`bootstrap-runtime.ps1`（重建便携 Python）、`apply-searxng-overlay.ps1`（把 SearXNG 定制应用回 submodule）。
- `overlays/searxng/` — 本项目对 SearXNG 的全部定制（`config/settings.yml` + 引擎补丁），上游更新不会覆盖它。

## 版本管理与依赖重建

本仓库只追踪「属于本项目的东西」：第三方依赖要么用 submodule 钉住上游 commit，要么用脚本离线重建。

| 路径 | 处理方式 |
|------|----------|
| `searcher.py` / `server.py` / `tests/` / `scripts/` / `run-server.cmd` | 入库 |
| `semantic-relevance/` | submodule（上游 `M4n1shG/semantic-relevance`） |
| `SearXNGforWindows/` | submodule（上游 `mbaozi/SearXNGforWindows`），本地定制放在 `overlays/searxng/` |
| `_vendored/` | 不入库，用 `requirements-vendor.txt` + `scripts/bootstrap-vendor.ps1` 重建 |
| `runtime/` | 不入库，用 `scripts/bootstrap-runtime.ps1` 重建（缺失时 `run-server.cmd` 回退 PATH 上的 python 3.12） |
| `mcp-clients.json` / `__pycache__/` / `*.log` / `*.bak` | 生成物，已在 `.gitignore` 中排除 |

> 为什么 SearXNG 的定制不放在 submodule 里：submodule 只记录上游 commit 指针，在它内部做的修改属于「游离的脏工作区」，不会被父仓库记录。因此本仓库把定制抽成 overlay（整份 `settings.yml` + 引擎补丁），部署后用幂等脚本重新应用。

首次克隆后：

```powershell
git submodule update --init --recursive
pwsh -File scripts/apply-searxng-overlay.ps1   # 把 SearXNG 定制应用回 submodule（幂等）
pwsh -File scripts/bootstrap-vendor.ps1        # 可选：重建 _vendored（42 个包）
pwsh -File scripts/bootstrap-runtime.ps1       # 可选：重建便携 CPython 3.12.3
python tests/test_searcher_regression.py       # 回归基准，必须全绿再提交
```

## 提交前门（Git 钩子）

`hooks/` 通过 `core.hooksPath` 生效（随仓库版本化，不往 `.git/hooks` 里拷文件）：

| 钩子 | 做什么 | 跳过方式 |
|------|--------|----------|
| `hooks/pre-commit` | 跑 `tests/test_units.py`（32 条离线断言，约 0.02s、零网络），失败即阻止提交 | `git commit --no-verify` 或 `SKIP_UNIT_TESTS=1 git commit ...` |
| `hooks/pre-push` | 跑 `scripts/check_entry.py`：确认 `server` 可导入且仍注册目标 6 个工具，防止拆分/改名把入口弄断 | `git push --no-verify` 或 `SKIP_IMPORT_CHECK=1 git push` |

安装（一次即可，仅影响本仓库）：

```powershell
pwsh -File scripts/install-git-hooks.ps1              # 等价于 git config core.hooksPath hooks
pwsh -File scripts/install-git-hooks.ps1 -Uninstall    # 卸载，回到 .git/hooks
```

需要联网的 `tests/test_searcher_regression.py` **不进钩子**，手动运行即可 —— 它的耗时可随网络波动，塞进提交路径只会逼人天天 `--no-verify`。
调试钩子时可用 `UNIT_TEST_FILE=...` 指向别的测试文件。
