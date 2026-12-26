# AGENTS.md

相关性搜索 MCP 服务器（stdio，Windows 优先）。详细背景见 `README.md` 与 `.github/copilot-instructions.md`，本文件只记容易踩的坑。

## 命令

在仓库根目录执行，使用 CPython 3.12（`runtime/python/python.exe` 或 PATH 上的 python）：

```bash
python tests/test_units.py                 # 离线单测（32 条，约 0.05s）
python -m unittest discover -s tests -p test_units.py -k test_decode_utf8   # 单条测试
python scripts/check_entry.py              # 入口可导入且恰好注册 5 个工具
python -m unittest discover -s tests -p "test_p*.py"  # P0–P2 离线测试（47 条）
python tests/test_searcher_regression.py   # 联网回归，手动跑，不要放进提交路径
```

JS 子模块（与 Python 运行时无关）：`cd semantic-relevance; npm run build`（或 `npm run dev`）。

## 提交门

- `hooks/` 已通过 `core.hooksPath=hooks` 生效；新克隆用 `pwsh -File scripts/install-git-hooks.ps1`。
- pre-commit 跑离线单测，pre-push 跑 `scripts/check_entry.py`。
- 跳过：`SKIP_UNIT_TESTS=1` / `SKIP_IMPORT_CHECK=1`（或 `--no-verify`）。临时换测试文件用 `UNIT_TEST_FILE=...`。

## 硬约束

- `server.py` 中 `bootstrap.ensure_sys_path()` 必须先于任何第三方 import；embeddable Python 未启用 `site`，`_vendored/` 与 pywin32 子路径/ DLL 目录全靠它注入。
- MCP 走 stdin/stdout：任何模块都不得往 stdout 打印诊断信息，一律用 stderr。启动的 SearXNG 已重定向到 DEVNULL。
- 改工具签名/描述时同步 `server.py`（schema）与 `tools.py`（实现），并保持 5 个工具（`web_search` / `search_multi` / `search_format` / `fetch_page` / `research`）；pre-push 会断言数量。
- `include_domains` 语义为“覆盖默认黑名单”（不是严格白名单），`exclude_domains` 为强制排除；两者实现于 `filters.py` 的 `DomainBlacklist.filter`。
- 环境变量与共享上限只在 `config.py` 读取；工具入参规整只在 `tools.py` 的 `normalize_*`。
- `searcher.py` 只是兼容外观层，新逻辑放 `pipeline.py` / `textutil.py` / `filters.py` / `scoring.py` / `formatting.py`。

## 仓库结构陷阱

- `SearXNGforWindows/`、`semantic-relevance/` 是 submodule，直接在内部改动不会被父仓库记录。SearXNG 定制放 `overlays/searxng/`，用 `pwsh -File scripts/apply-searxng-overlay.ps1` 幂等应用。
- `_vendored/`（cp312 依赖）和 `runtime/` 是生成物、已在 `.gitignore`；重建用 `scripts/bootstrap-vendor.ps1` / `scripts/bootstrap-runtime.ps1`，不要当源码改。
- SearXNG 自带的是 Python **3.11**，不能拿来跑 MCP 服务器（`_vendored` 是 cp312 构建）。
- `run-server.cmd` 先找 `runtime\python.exe`，但便携运行时实际在 `runtime\python\python.exe`；干净检出时会回退到 PATH 上的 python，所以 PATH 里要有 3.12。
- `semantic-relevance/` 只是上游 JS/Vite 包，不是本服务器的评分实现。
- `.gitattributes` 固定行尾：`hooks/*`、`*.sh` 必须 LF，`*.cmd`、`*.ps1` 必须 CRLF。不要批量转换行尾。
