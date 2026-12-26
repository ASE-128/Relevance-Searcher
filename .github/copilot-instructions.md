# Repository guide

## Build and test

Run commands from the repository root unless noted otherwise.

- Use CPython 3.12: `runtime/python/python.exe` is preferred; a system `python` is also supported on PATH.
- Offline Python unit tests: `python tests/test_units.py`
- One Python test: `python -m unittest discover -s tests -p test_units.py -k test_decode_utf8`
- Run the live search regression: `python tests/test_searcher_regression.py` (manual, network-dependent)
- Entry-point/import check: `python scripts/check_entry.py`
- Start the MCP server in stdio mode: `python server.py`, or `run-server.cmd`
- Build the JavaScript submodule: `cd semantic-relevance && npm run build`
- Run its demo: `cd semantic-relevance && npm run dev` (or `npm run preview`)

The JavaScript package defines no test or lint script. The Python pre-commit hook runs `tests/test_units.py`; the pre-push hook runs `scripts/check_entry.py`. Install the hooks for this clone with `pwsh -File scripts/install-git-hooks.ps1`.

The bundled Python extensions in `_vendored` are built for CPython 3.12. Use the repository's portable Python runtime when available, or a compatible CPython 3.12 installation. SearXNG has its own bundled Python 3.11; do not use it to run the MCP server.

For a clean clone, initialize submodules and apply the repository's SearXNG customizations:

```powershell
git submodule update --init --recursive
pwsh -File scripts/apply-searxng-overlay.ps1
pwsh -File scripts/bootstrap-vendor.ps1
pwsh -File scripts/bootstrap-runtime.ps1
```

## Architecture

- `server.py` is the MCP/stdio entry point. It bootstraps import paths before importing FastMCP or any third-party package, configures MCP clients, starts local SearXNG if needed, and runs FastMCP over stdio.
- `server.py` exposes exactly six tools: `web_search`, `search_multi`, `search_format`, `fetch`, `crawl`, and `research`. Their decorated function signatures and descriptions define the MCP schemas.
- `tools.py` implements the tool-facing flow without depending on FastMCP: validate/normalize arguments, call the search pipeline, and format its output. `webpage.py` handles page fetching and text extraction; `crawler.py` handles bounded same-site crawling (`crawl`); `backends.py` provides optional Bocha/Tavily backends behind `SearchBackend` (off by default); `research_engine.py` orchestrates the `research` tool (query decomposition, source fetching, citations, and untrusted-content wrapping via `promptguard.py`).
- `pipeline.py` owns `WebSearcher` and the process-wide `searcher` instance. It queries SearXNG first, applies deduplication and quality/relevance filtering, and falls back to DuckDuckGo when needed. `searxng_client.py` handles the JSON API; `searxng_runtime.py` probes and starts the local Windows SearXNG bundle.
- Search logic is split by responsibility: `textutil.py` normalizes, tokenizes, deduplicates, and enriches results; `filters.py` blocks low-quality sources and text; `scoring.py` scores and ranks relevance (with separate academic ranking in the pipeline); `formatting.py` renders context text or JSON. `searcher.py` is a compatibility facade for older imports; put new implementation in the focused modules.
- `semantic-relevance/` is a separate JavaScript submodule/package with a Vite demo; it is not the Python server's runtime scoring implementation. `SearXNGforWindows/` is another submodule. Keep project-specific SearXNG settings and engine changes in `overlays/searxng/`, then apply them with `pwsh -File scripts/apply-searxng-overlay.ps1`.
- Search is routed as `SearXNG -> DuckDuckGo (yandex backend) -> no results`. General searches use Chinese or English engine groups; science searches prefer academic engines with Bing as a fallback.

Key configuration lives in `config.py`: `SEARXNG_URL`, `SEARXNG_TIMEOUT`, autostart/health settings, fetch limits, and MCP search limits. Do not add new environment-variable reads outside this module.

## Repository-specific conventions

- Preserve the startup order in `server.py`: `bootstrap.ensure_sys_path()` must run before third-party imports. `bootstrap.py` adds `_vendored`, pywin32 subpaths, and the pywin32 DLL directory for the embeddable CPython runtime.
- MCP stdio is the protocol channel. Do not print startup or diagnostics to stdout in server modules or launchers; use `stderr` and keep spawned SearXNG stdout/stderr detached from the MCP process.
- Keep MCP wrappers in `server.py` aligned with `tools.py` implementations and argument normalization. Changes to tool names, signatures, descriptions, or count must keep `scripts/check_entry.py` valid.
- Use `normalize_*` helpers in `tools.py` for MCP argument defaults and bounds. Shared limits belong in `config.py`, not in tool wrappers or pipeline modules.
- `include_domains` overrides the default domain blacklist (it is not a strict allowlist); `exclude_domains` always removes matching domains.
- Keep pure transformations and filtering independently testable. `tests/test_units.py` is offline; `tests/test_searcher_regression.py` exercises live search and is not a commit-hook gate.
- `_vendored/`, `runtime/`, `mcp-clients.json`, and generated caches are not source. Rebuild `_vendored/` and the portable runtime with the scripts in `scripts/`.
- Submodule-local edits are not durable parent-repository changes. Put SearXNG customizations in `overlays/searxng/` and apply them with the overlay script. Do not mix SearXNG's Python 3.11 runtime with the server's CPython 3.12 runtime.
- Preserve repository line endings: Windows `.cmd`, `.bat`, and `.ps1` files use CRLF; hooks and `*.sh` use LF.
