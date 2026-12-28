#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""本地浏览器 Cookie / 反爬预热工具。

在本地持久化 profile 目录（默认 runtime/browser_profile）打开有头浏览器标签页，
用户手动完成验证码或登录后按回车（或直接关闭浏览器窗口也可以）：
  - 浏览器运行期间每 2 秒自动把 Cookie 同步到本地缓存（默认 runtime/browser_cookies.json）；
  - 关闭窗口、按回车、Ctrl+C 都会安全退出并尽量保留已写入的 Cookie，不再抛 TargetClosedError。

用法：
  python scripts/browser_warmup.py
  python scripts/browser_warmup.py --cookie-file my-cookies.txt
  python scripts/browser_warmup.py --wait-seconds 60   # 非交互：固定等 60 秒后自动保存退出
"""

from __future__ import annotations

import argparse
import os
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import bootstrap  # noqa: F401,E402
import config  # noqa: E402
from browser_fetcher import CHROME_UA, CookieStore, find_browser_executable  # noqa: E402

DEFAULT_URLS = [
    "https://www.baidu.com/s?wd=%E4%BA%BA%E5%B7%A5%E6%99%BA%E8%83%BD",
    "https://www.sogou.com/web?query=%E4%BA%BA%E5%B7%A5%E6%99%BA%E8%83%BD",
    "https://www.so.com/s?q=%E4%BA%BA%E5%B7%A5%E6%99%BA%E8%83%BD",
    "https://www.bing.com/",
]


def _enter_pressed() -> bool:
    """非阻塞检测 stdin 是否按下回车；Windows 用 msvcrt，其他平台用 select。"""
    if os.name == "nt":
        import msvcrt

        hit = False
        while msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("\r", "\n"):
                hit = True
        return hit
    import select

    if not sys.stdin.isatty():
        return False
    ready, _, _ = select.select([sys.stdin], [], [], 0)
    return bool(ready and sys.stdin.readline() in ("\n", "\r\n"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", default=config.DIRECT_BROWSER_PROFILE, help="浏览器 user_data_dir 目录")
    parser.add_argument("--cookie-file", default=config.DIRECT_COOKIE_FILE, help="可选：导入本地 cookies.txt / JSON")
    parser.add_argument("--urls", nargs="*", default=DEFAULT_URLS)
    parser.add_argument("--wait-seconds", type=float, default=0, help="非交互模式固定等待秒数后自动退出（>0 时不检测键盘）")
    args = parser.parse_args()

    from playwright.sync_api import sync_playwright

    profile_dir = os.path.abspath(args.profile)
    os.makedirs(profile_dir, exist_ok=True)
    exe = find_browser_executable()
    cookie_store = CookieStore(cookie_file=args.cookie_file)

    def _safe_sync(ctx) -> bool:
        """同步一次 Cookie；浏览器已关闭返回 False。任何异常都不向外抛。"""
        try:
            cookie_store.update_browser_cookies(ctx.cookies())
            return True
        except Exception as exc:
            if "TargetClosed" in type(exc).__name__:
                return False
            return True

    orig_temp, orig_tmp = os.environ.get("TEMP"), os.environ.get("TMP")
    tmp_dir = os.path.join(config.BASE_DIR, "runtime", "tmp")
    os.makedirs(tmp_dir, exist_ok=True)
    os.environ["TEMP"] = tmp_dir
    os.environ["TMP"] = tmp_dir
    try:
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                user_data_dir=profile_dir,
                headless=False,
                executable_path=exe or None,
                args=["--disable-blink-features=AutomationControlled"],
                ignore_default_args=["--enable-automation"],
                user_agent=CHROME_UA,
                locale="zh-CN",
                viewport={"width": 1366, "height": 850},
            )
            try:
                ctx.add_init_script(
                    "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
                )
                local_cookies = cookie_store.playwright_cookies()
                if local_cookies:
                    try:
                        ctx.add_cookies(local_cookies)
                    except Exception:
                        pass
                    print(f"[warmup] 已加载本地 Cookie 文件 {len(local_cookies)} 条")
                first = True
                for url in args.urls:
                    try:
                        page = ctx.pages[0] if first and ctx.pages else ctx.new_page()
                        first = False
                        page.goto(url, wait_until="domcontentloaded", timeout=20000)
                    except Exception as exc:
                        print(f"[warmup] 打开页面失败 {url}: {type(exc).__name__}", file=sys.stderr)
                print("[warmup] 请在浏览器窗口里完成验证码/登录。")
                print("[warmup] 按回车或关闭浏览器窗口都会自动保存 Cookie（运行中每 2 秒也在自动保存）。")

                start = time.monotonic()
                last_save = 0.0
                deadline = start + args.wait_seconds if args.wait_seconds and args.wait_seconds > 0 else None
                while True:
                    now = time.monotonic()
                    if deadline is not None and now >= deadline:
                        break
                    if deadline is None and _enter_pressed():
                        break
                    if now - last_save >= 2.0:
                        if not _safe_sync(ctx):
                            print("[warmup] 检测到浏览器窗口已关闭。")
                            break
                        last_save = now
                    time.sleep(0.3)

                _safe_sync(ctx)
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass

        # 浏览器关闭后，持久 profile 里的 Cookie 已由浏览器写盘，再从 profile 补读一次最稳妥
        with sync_playwright() as p2:
            ctx2 = p2.chromium.launch_persistent_context(
                user_data_dir=profile_dir, executable_path=exe or None, headless=True,
                args=["--disable-blink-features=AutomationControlled"],
                user_agent=CHROME_UA, locale="zh-CN",
            )
            try:
                cookie_store.update_browser_cookies(ctx2.cookies())
            except Exception:
                pass
            finally:
                ctx2.close()

        domains_summary: dict[str, int] = {}
        # 通过 CookieStore 缓存统计各域名 Cookie 数（不打印任何 Cookie 值）
        with cookie_store._lock:
            all_c = list(cookie_store._browser_cookies.values())
        for c in all_c:
            dom = str(c.get("domain", ""))
            domains_summary[dom] = domains_summary.get(dom, 0) + 1
        print(f"[warmup] 已保存 Cookie 的域名分布：{domains_summary}")
        print(f"[warmup] 缓存文件：{config.DIRECT_COOKIE_CACHE}")
    except KeyboardInterrupt:
        print("\n[warmup] 用户中断，已尽量保留此前自动保存的 Cookie。")
    finally:
        if orig_temp is None:
            os.environ.pop("TEMP", None)
        else:
            os.environ["TEMP"] = orig_temp
        if orig_tmp is None:
            os.environ.pop("TMP", None)
        else:
            os.environ["TMP"] = orig_tmp
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
