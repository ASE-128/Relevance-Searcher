"""本地 Cookie 池与可选 Playwright 浏览器通行证（供 direct_providers 使用）。

设计要点：
1. CookieStore 只依赖标准库：读取用户提供的本地 Cookie 文件（Netscape cookies.txt
   或浏览器扩展导出的 JSON 数组），并把 Playwright 收获的 Cookie 持久化到本地 JSON 缓存，
   供 httpx 按域名拼 Cookie 请求头复用（例如搜狗浏览器过 JS 验证后的 SNUID 交给 httpx 复用）。
2. BrowserWorker 在独立守护线程内持有唯一的 sync_playwright 实例（避免 greenlet 跨线程
   报错），外部通过线程安全队列提交任务。playwright 仅在 worker 线程内惰性 import，
   未安装 playwright 的环境照常 import 本模块，不影响 HTTP 检索路径。
3. 浏览器优先使用持久化 user_data_dir 保存本地登录态/验证 Cookie；若目录被占用或启动失败，
   自动回退到普通浏览器上下文，并注入本地 Cookie 文件中的 Cookie。
"""

from __future__ import annotations

import atexit
from concurrent.futures import Future
import json
import os
import queue
import sys
import threading
import time

import config

CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36"
)

_STEALTH_INIT_JS = (
    "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
    "Object.defineProperty(navigator, 'languages', {get: () => ['zh-CN', 'zh', 'en-US', 'en']});"
)


def _norm_domain(domain: str) -> str:
    d = (domain or "").strip().lower()
    if d.startswith("http://"):
        d = d[7:]
    elif d.startswith("https://"):
        d = d[8:]
    d = d.split("/", 1)[0]
    return d.lstrip(".")


def domain_matches(cookie_domain: str, host: str) -> bool:
    cd = _norm_domain(cookie_domain)
    h = (host or "").lower().split(":", 1)[0]
    if not cd or not h:
        return False
    return h == cd or h.endswith("." + cd)


def _sanitize_pw_cookie(item: dict) -> dict | None:
    name = str(item.get("name") or "").strip()
    value = item.get("value")
    domain = str(item.get("domain") or "").strip()
    if not name or value is None or not domain:
        return None
    path = str(item.get("path") or "/")
    if not path.startswith("/"):
        path = "/" + path
    out = {
        "name": name,
        "value": str(value),
        "domain": domain,
        "path": path,
        "secure": bool(item.get("secure")),
    }
    exp = item.get("expires")
    try:
        exp_f = float(exp)
        if exp_f > 0:
            out["expires"] = exp_f
    except (TypeError, ValueError):
        pass
    ss = str(item.get("sameSite") or "").strip().lower()
    same_map = {
        "lax": "Lax",
        "strict": "Strict",
        "none": "None",
        "no_restriction": "None",
        "no-restriction": "None",
    }
    if ss in same_map:
        out["sameSite"] = same_map[ss]
    return out


def parse_netscape_cookies(text: str) -> list[dict]:
    """解析 Netscape cookies.txt（#HttpOnly_ 前缀行也识别为 Cookie）。"""
    cookies: list[dict] = []
    for raw in (text or "").splitlines():
        line = raw.rstrip("\r\n")
        if not line.strip():
            continue
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif line.lstrip().startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            parts = line.split()
        if len(parts) < 7:
            continue
        domain, _tail, path, secure, exp, name = parts[:6]
        value = "\t".join(parts[6:]) if "\t" in line else parts[6]
        cookie = {
            "name": name.strip(),
            "value": value,
            "domain": domain.strip(),
            "path": path.strip() or "/",
            "secure": secure.strip().upper() == "TRUE",
        }
        try:
            exp_i = int(float(exp))
            if exp_i > 0:
                cookie["expires"] = exp_i
        except ValueError:
            pass
        if cookie["name"]:
            cookies.append(cookie)
    return cookies


class CookieStore:
    """本地 Cookie 文件 + 浏览器收获 Cookie 的统一存储（线程安全）。"""

    def __init__(self, cookie_file: str | None = None, cache_path: str | None = None):
        self._cookie_file = config.DIRECT_COOKIE_FILE if cookie_file is None else cookie_file
        self._cache_path = config.DIRECT_COOKIE_CACHE if cache_path is None else cache_path
        self._lock = threading.Lock()
        self._file_cookies: list[dict] = []
        self._file_mtime: float | None = None
        self._browser_cookies: dict[tuple[str, str], dict] = {}
        self._load_cache()
        self.reload_if_needed(force=True)

    # ── 磁盘读写 ──

    def _load_cache(self) -> None:
        if not self._cache_path or not os.path.isfile(self._cache_path):
            return
        try:
            with open(self._cache_path, encoding="utf-8") as f:
                data = json.load(f)
            items = data.get("cookies", []) if isinstance(data, dict) else data
            if not isinstance(items, list):
                return
            for raw in items:
                if not isinstance(raw, dict):
                    continue
                c = _sanitize_pw_cookie(raw)
                if c:
                    self._browser_cookies[(c["domain"].lower(), c["name"])] = c
        except Exception:
            pass

    def _save_cache_locked(self) -> None:
        if not self._cache_path:
            return
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self._cache_path)), exist_ok=True)
            payload = {"updated_at": time.time(), "cookies": list(self._browser_cookies.values())}
            tmp = self._cache_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            os.replace(tmp, self._cache_path)
        except OSError:
            pass

    def reload_if_needed(self, force: bool = False) -> None:
        with self._lock:
            path = self._cookie_file
            if not path:
                self._file_cookies = []
                return
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                self._file_cookies = []
                self._file_mtime = None
                return
            if not force and mtime == self._file_mtime:
                return
            try:
                with open(path, encoding="utf-8-sig") as f:
                    content = f.read()
            except OSError:
                return
            parsed: list[dict] = []
            stripped = content.lstrip()
            if path.lower().endswith(".json") or stripped.startswith("["):
                try:
                    data = json.loads(content)
                    if isinstance(data, dict):
                        data = data.get("cookies") or []
                    if isinstance(data, list):
                        for item in data:
                            if isinstance(item, dict):
                                c = _sanitize_pw_cookie(item)
                                if c:
                                    parsed.append(c)
                except Exception:
                    parsed = []
            else:
                for c in parse_netscape_cookies(content):
                    sc = _sanitize_pw_cookie(c)
                    if sc:
                        parsed.append(sc)
            self._file_cookies = parsed
            self._file_mtime = mtime

    # ── 对外查询 / 更新 ──

    def header_for(self, host: str, include_browser: bool = True) -> str:
        self.reload_if_needed()
        with self._lock:
            chosen: dict[str, str] = {}
            if include_browser:
                for c in self._browser_cookies.values():
                    if domain_matches(c.get("domain", ""), host):
                        chosen[c["name"]] = c["value"]
            # 显式本地 Cookie 文件优先级高于浏览器自动收获的同名字段
            for c in self._file_cookies:
                if domain_matches(c.get("domain", ""), host):
                    chosen[c["name"]] = c["value"]
            return "; ".join(f"{k}={v}" for k, v in chosen.items())

    def has_cookies_for(self, host: str, include_browser: bool = True) -> bool:
        return bool(self.header_for(host, include_browser=include_browser))

    def update_browser_cookies(self, cookies: list[dict]) -> None:
        if not cookies:
            return
        with self._lock:
            for item in cookies:
                if not isinstance(item, dict):
                    continue
                c = _sanitize_pw_cookie(item)
                if c:
                    self._browser_cookies[(c["domain"].lower(), c["name"])] = c
            self._save_cache_locked()

    def playwright_cookies(self) -> list[dict]:
        """供 Playwright context.add_cookies 使用的本地文件 Cookie 列表。"""
        self.reload_if_needed()
        with self._lock:
            return [dict(c) for c in self._file_cookies]


# ── Playwright 可执行文件自动发现 ──


def find_browser_executable() -> str:
    """按 配置路径 -> 系统 Edge/Chrome -> 本机 ms-playwright 缓存 Chromium 顺序查找。"""
    candidates: list[str] = []
    if config.DIRECT_BROWSER_EXECUTABLE:
        candidates.append(config.DIRECT_BROWSER_EXECUTABLE)
    program_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    local_appdata = os.environ.get("LOCALAPPDATA", "")
    candidates.extend([
        os.path.join(program_files_x86, "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(program_files, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(program_files_x86, "Google", "Chrome", "Application", "chrome.exe"),
    ])
    if local_appdata:
        pw_dir = os.path.join(local_appdata, "ms-playwright")
        try:
            for entry in sorted(os.listdir(pw_dir), reverse=True):
                if entry.startswith("chromium-") and entry[len("chromium-"):].isdigit():
                    candidates.append(os.path.join(pw_dir, entry, "chrome-win64", "chrome.exe"))
                    candidates.append(os.path.join(pw_dir, entry, "chrome-win", "chrome.exe"))
        except OSError:
            pass
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return ""


def playwright_available() -> bool:
    import importlib.util

    return importlib.util.find_spec("playwright") is not None


# ── 独立线程 Playwright Worker ──


class BrowserWorker:
    """在单一后台线程中运行 sync_playwright，外部通过任务队列提交页面加载。"""

    def __init__(self):
        self._jobs: queue.PriorityQueue = queue.PriorityQueue()
        self._seq_lock = threading.Lock()
        self._seq = 0
        self._thread: threading.Thread | None = None
        self._start_lock = threading.Lock()
        self._closed = False
        self._fatal_error: Exception | None = None
        self._inflight_sem = threading.BoundedSemaphore(max(1, int(config.DIRECT_BROWSER_MAX_INFLIGHT)))

    def _ensure_started(self) -> None:
        with self._start_lock:
            if self._fatal_error is not None:
                raise RuntimeError(f"Playwright 浏览器不可用：{self._fatal_error}")
            if self._closed:
                raise RuntimeError("BrowserWorker 已关闭")
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._run, name="direct-browser-worker", daemon=True
            )
            self._thread.start()

    def _launch_context(self, p):
        """在 worker 线程内启动持久上下文；失败时回退普通上下文。返回 (context, browser)。"""
        exe = find_browser_executable()
        headless = config.DIRECT_BROWSER_HEADLESS
        timeout_ms = int(config.DIRECT_BROWSER_TIMEOUT * 1000)
        profile_dir = os.path.abspath(config.DIRECT_BROWSER_PROFILE)
        os.makedirs(profile_dir, exist_ok=True)

        # Playwright Node 驱动在默认 TEMP 无权限时建临时目录 EPERM，启动阶段临时改 TEMP/TMP
        orig_temp, orig_tmp = os.environ.get("TEMP"), os.environ.get("TMP")
        tmp_dir = os.path.join(config.BASE_DIR, "runtime", "tmp")
        try:
            os.makedirs(tmp_dir, exist_ok=True)
            os.environ["TEMP"] = tmp_dir
            os.environ["TMP"] = tmp_dir
        except OSError:
            tmp_dir = ""

        launch_kwargs: dict = {
            "headless": headless,
            "user_agent": CHROME_UA,
            "locale": "zh-CN",
            "viewport": {"width": 1366, "height": 850},
            "args": ["--disable-blink-features=AutomationControlled"],
            "ignore_default_args": ["--enable-automation"],
            "timeout": max(timeout_ms, 20000),
        }
        if exe:
            launch_kwargs["executable_path"] = exe

        context = None
        browser = None
        try:
            ctx_kwargs = {k: v for k, v in launch_kwargs.items() if k != "headless"}
            context = p.chromium.launch_persistent_context(
                user_data_dir=profile_dir, headless=headless, **ctx_kwargs
            )
            print(f"[browser] 持久上下文已启动 headless={headless} exe={exe or 'default'}", file=sys.stderr)
            return context, None
        except Exception as exc:
            print(f"[browser] 持久上下文启动失败，回退普通上下文：{type(exc).__name__} {str(exc)[:120]}", file=sys.stderr)
            try:
                browser = p.chromium.launch(
                    headless=headless,
                    args=["--disable-blink-features=AutomationControlled"],
                    executable_path=exe or None,
                    timeout=max(timeout_ms, 20000),
                )
                ctx_kwargs = {k: v for k, v in launch_kwargs.items() if k not in ("headless", "timeout", "args", "ignore_default_args")}
                context = browser.new_context(**ctx_kwargs)
                return context, browser
            except Exception:
                if browser is not None:
                    try:
                        browser.close()
                    except Exception:
                        pass
                raise
        finally:
            if orig_temp is None:
                os.environ.pop("TEMP", None)
            else:
                os.environ["TEMP"] = orig_temp
            if orig_tmp is None:
                os.environ.pop("TMP", None)
            else:
                os.environ["TMP"] = orig_tmp

    def _run(self) -> None:
        context = None
        browser = None
        pw = None
        cookie_store: CookieStore | None = None
        # 必须在 sync_playwright().start() 之前改 TEMP/TMP：Node 驱动子进程在 start 时继承环境快照
        orig_temp, orig_tmp = os.environ.get("TEMP"), os.environ.get("TMP")
        tmp_dir = os.path.join(config.BASE_DIR, "runtime", "tmp")
        try:
            os.makedirs(tmp_dir, exist_ok=True)
            os.environ["TEMP"] = tmp_dir
            os.environ["TMP"] = tmp_dir
        except OSError:
            pass
        try:
            try:
                from playwright.sync_api import sync_playwright
            except ImportError:
                self._drain_all(RuntimeError("未安装 playwright 包（pip install playwright）"))
                return
            pw = sync_playwright().start()

            def _boot_context():
                ctx, br = self._launch_context(pw)
                ctx.add_init_script(_STEALTH_INIT_JS)
                try:
                    store0 = CookieStore()
                    local_c = store0.playwright_cookies()
                    if local_c:
                        try:
                            ctx.add_cookies(local_c)
                        except Exception:
                            pass
                except Exception:
                    pass
                return ctx, br

            context, browser = _boot_context()
            cookie_store = CookieStore()

            while True:
                item = self._jobs.get()
                fn = item[2]
                if fn is None:
                    break
                _, _, _, args, kwargs, fut = item
                if fut.set_running_or_notify_cancel():
                    try:
                        fut.set_result(fn(context, *args, **kwargs))
                    except Exception as exc:
                        # 浏览器窗口被外部手动关闭（TargetClosedError）时自动重建一次上下文再重试
                        if "TargetClosedError" in type(exc).__name__ and not self._closed:
                            try:
                                try:
                                    if context is not None:
                                        context.close()
                                except Exception:
                                    pass
                                context, browser = _boot_context()
                                fut.set_result(fn(context, *args, **kwargs))
                                continue
                            except Exception as exc2:
                                exc = exc2
                        fut.set_exception(exc)
        except Exception as exc:
            self._fatal_error = exc
            self._drain_all(exc)
        finally:
            if orig_temp is None:
                os.environ.pop("TEMP", None)
            else:
                os.environ["TEMP"] = orig_temp
            if orig_tmp is None:
                os.environ.pop("TMP", None)
            else:
                os.environ["TMP"] = orig_tmp
            try:
                if context is not None:
                    context.close()
            except Exception:
                pass
            try:
                if browser is not None:
                    browser.close()
            except Exception:
                pass
            try:
                if pw is not None:
                    pw.stop()
            except Exception:
                pass

    def _drain_all(self, exc: Exception) -> None:
        while True:
            try:
                job = self._jobs.get_nowait()
            except queue.Empty:
                return
            if job is not None and len(job) == 6:
                fut = job[5]
                if fut is not None:
                    fut.set_exception(exc)

    _CAPTCHA_URL_MARKERS = ("bioc", "qcaptcha", "wappass", "antispider", "/captcha/")

    @staticmethod
    def _page_job(context, cookie_store, url, wait_selector=None, timeout_ms=None, settle_ms=500):
        if cookie_store is not None:
            try:
                local_cookies = cookie_store.playwright_cookies()
                if local_cookies:
                    context.add_cookies(local_cookies)
            except Exception:
                pass
        page = context.new_page()
        timeout = int(min(timeout_ms or config.DIRECT_BROWSER_TIMEOUT * 1000, 10000))
        resp = None
        try:
            try:
                resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout)
            except Exception:
                # goto 超时后 DOM 往往已渲染，继续读取内容而不是整任务失败
                pass
            final_url_now = page.url or ""
            is_captcha_page = any(m in final_url_now for m in BrowserWorker._CAPTCHA_URL_MARKERS)
            if not is_captcha_page and wait_selector:
                try:
                    page.wait_for_selector(wait_selector, timeout=min(2000, timeout))
                except Exception:
                    pass
            if is_captcha_page:
                page.wait_for_timeout(200)
            elif settle_ms > 0:
                page.wait_for_timeout(min(int(settle_ms), 600))
            html = page.content()
            final_url = page.url
            status = resp.status if resp is not None else 0
        finally:
            try:
                page.close()
            except Exception:
                pass
        if cookie_store is not None:
            try:
                cookie_store.update_browser_cookies(context.cookies())
            except Exception:
                pass
        return {"url": final_url, "html": html, "status": status}

    def fetch_page(
        self,
        url: str,
        wait_selector: str | None = None,
        timeout_ms: int | None = None,
        settle_ms: int = 900,
        cookie_store: CookieStore | None = None,
        priority: int = 10,
    ) -> dict:
        """在工作线程内加载页面并返回 {url, html, status}（线程安全）。

        priority=1（高优先级，如搜狗真实取页）允许短暂阻塞等待信号量并插队到队首；
        priority>=10（低优先级，如百度/360 验证码兜底尝试）非阻塞抢占，队满立即放弃。
        """
        if priority < 10:
            acquired = self._inflight_sem.acquire(timeout=8.0)
        else:
            acquired = self._inflight_sem.acquire(blocking=False)
        if not acquired:
            raise RuntimeError("浏览器兜底队列繁忙，跳过本次兜底")
        try:
            self._ensure_started()
            fut: Future = Future()
            with self._seq_lock:
                self._seq += 1
                seq = self._seq
            self._jobs.put((priority, seq, self._page_job, (cookie_store, url), {
                "wait_selector": wait_selector,
                "timeout_ms": timeout_ms,
                "settle_ms": min(int(settle_ms), 600),
            }, fut))
            timeout_s = (timeout_ms or config.DIRECT_BROWSER_TIMEOUT * 1000) / 1000.0
            return fut.result(timeout=timeout_s + 8.0)
        finally:
            self._inflight_sem.release()

    def close(self) -> None:
        with self._start_lock:
            if self._closed:
                return
            self._closed = True
        self._jobs.put((999999, -1, None, None, None, None))
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=8.0)


_WORKER_LOCK = threading.Lock()
_WORKER: BrowserWorker | None = None
_ATEXIT_REGISTERED = False


def get_browser_worker() -> BrowserWorker:
    """进程级单例（保证同一 persistent user_data_dir 只被一个浏览器实例占用）。"""
    global _WORKER, _ATEXIT_REGISTERED
    with _WORKER_LOCK:
        if _WORKER is None or _WORKER._closed:
            _WORKER = BrowserWorker()
            if not _ATEXIT_REGISTERED:
                atexit.register(shutdown_browser_worker)
                _ATEXIT_REGISTERED = True
        return _WORKER


def shutdown_browser_worker() -> None:
    global _WORKER
    with _WORKER_LOCK:
        worker, _WORKER = _WORKER, None
    if worker is not None:
        worker.close()
