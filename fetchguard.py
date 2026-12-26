"""受限网页抓取：SSRF 防护、重定向复检、大小/类型限制与 robots.txt。"""

from __future__ import annotations

import ipaddress
import socket
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

import config

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,text/plain;q=0.8,*/*;q=0.5",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

_REDIRECTS = {301, 302, 303, 307, 308}
_ROBOTS_AGENT = "Relevance-Searcher"
_ROBOTS_TTL = 3600.0
_robots_lock = threading.Lock()
_robots_cache: dict[str, tuple[float, RobotFileParser | None]] = {}


class FetchBlocked(ValueError):
    """URL 未通过 SSRF/协议校验。"""


@dataclass
class FetchResult:
    ok: bool
    content: bytes = b""
    final_url: str = ""
    content_type: str = ""
    truncated: bool = False
    error: str = ""
    warnings: list[str] = field(default_factory=list)


def _check_ip(raw: str) -> None:
    try:
        ip = ipaddress.ip_address(raw.split("%", 1)[0])
    except ValueError as exc:
        raise FetchBlocked(f"无法解析地址 {raw}") from exc
    if not ip.is_global:
        raise FetchBlocked(f"拒绝非公网地址 {ip}")


def validate_public_url(url: str) -> str:
    """校验协议与解析后的所有 IP，返回原 URL；不通过抛 FetchBlocked。"""
    parts = urlsplit((url or "").strip())
    if parts.scheme not in ("http", "https"):
        raise FetchBlocked("仅支持 http/https 链接")
    if parts.username or parts.password:
        raise FetchBlocked("URL 不允许包含用户名或密码")
    host = parts.hostname
    if not host:
        raise FetchBlocked("URL 缺少主机名")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as exc:
        raise FetchBlocked("URL 端口非法") from exc

    if host.lower() in ("localhost", "localhost.localdomain"):
        raise FetchBlocked("拒绝 localhost")

    try:
        ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        pass
    else:
        _check_ip(host)

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise FetchBlocked(f"域名解析失败：{exc}") from exc
    if not infos:
        raise FetchBlocked("域名没有可用地址")
    for info in infos:
        _check_ip(info[4][0])
    return url


def _robots_for(origin: str) -> tuple[RobotFileParser | None, list[str]]:
    now = time.monotonic()
    with _robots_lock:
        cached = _robots_cache.get(origin)
        if cached and cached[0] > now:
            return cached[1], []

    robots_url = origin + "/robots.txt"
    result = guarded_get(
        robots_url,
        max_bytes=64 * 1024,
        timeout=config.FETCH_ROBOTS_TIMEOUT,
        respect_robots=False,
    )
    parser = None
    warnings: list[str] = []
    if result.ok:
        parser = RobotFileParser()
        parser.parse(result.content.decode("utf-8", errors="replace").splitlines())
    else:
        warnings.append(f"robots.txt 获取失败，按放行处理：{result.error}")

    with _robots_lock:
        _robots_cache[origin] = (now + _ROBOTS_TTL, parser)
    return parser, warnings


def robots_allowed(url: str) -> tuple[bool, list[str]]:
    if not config.FETCH_RESPECT_ROBOTS:
        return True, []
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    parser, warnings = _robots_for(origin)
    if parser is None:
        return True, warnings
    return parser.can_fetch(_ROBOTS_AGENT, url), warnings


def guarded_get(
    url: str,
    *,
    max_bytes: int | None = None,
    timeout: float | None = None,
    respect_robots: bool = True,
) -> FetchResult:
    """带 SSRF/重定向/大小/类型限制的 GET。失败返回 FetchResult(ok=False)。"""
    limit = config.FETCH_MAX_BYTES if max_bytes is None else max(1, int(max_bytes))
    wait = config.FETCH_TIMEOUT if timeout is None else timeout
    warnings: list[str] = []

    try:
        validate_public_url(url)
    except FetchBlocked as exc:
        return FetchResult(ok=False, error=str(exc))

    if respect_robots:
        allowed, robot_warnings = robots_allowed(url)
        warnings.extend(robot_warnings)
        if not allowed:
            return FetchResult(ok=False, error="robots.txt 不允许抓取该页面", warnings=warnings)

    current = url
    try:
        with httpx.Client(
            follow_redirects=False, timeout=wait, trust_env=False
        ) as client:
            for hop in range(config.FETCH_MAX_REDIRECTS + 1):
                try:
                    validate_public_url(current)
                except FetchBlocked as exc:
                    return FetchResult(ok=False, error=str(exc), warnings=warnings)

                with client.stream("GET", current, headers=DEFAULT_HEADERS) as resp:
                    if resp.status_code in _REDIRECTS:
                        if hop >= config.FETCH_MAX_REDIRECTS:
                            return FetchResult(
                                ok=False, error="重定向次数过多", warnings=warnings
                            )
                        location = resp.headers.get("location")
                        if not location:
                            return FetchResult(
                                ok=False, error="重定向缺少 Location", warnings=warnings
                            )
                        next_url = urljoin(current, location)
                        if current.startswith("https://") and next_url.startswith("http://"):
                            return FetchResult(
                                ok=False, error="拒绝 https 降级到 http", warnings=warnings
                            )
                        current = next_url
                        continue

                    if resp.status_code >= 400:
                        return FetchResult(
                            ok=False,
                            error=f"HTTP {resp.status_code}",
                            final_url=current,
                            warnings=warnings,
                        )

                    content_type = (
                        resp.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    )
                    if content_type and content_type not in config.FETCH_ALLOWED_CONTENT_TYPES:
                        return FetchResult(
                            ok=False,
                            error=f"不支持的内容类型：{content_type}",
                            final_url=current,
                            warnings=warnings,
                        )

                    chunks: list[bytes] = []
                    total = 0
                    truncated = False
                    for chunk in resp.iter_bytes():
                        if not chunk:
                            continue
                        remaining = limit - total
                        if len(chunk) > remaining:
                            chunks.append(chunk[:remaining])
                            total = limit
                            truncated = True
                            break
                        chunks.append(chunk)
                        total += len(chunk)
                    return FetchResult(
                        ok=True,
                        content=b"".join(chunks),
                        final_url=str(resp.url),
                        content_type=content_type,
                        truncated=truncated,
                        warnings=warnings,
                    )
    except httpx.TimeoutException:
        return FetchResult(ok=False, error="请求超时", warnings=warnings)
    except httpx.HTTPError as exc:
        return FetchResult(ok=False, error=f"网络错误：{exc}", warnings=warnings)

    return FetchResult(ok=False, error="重定向次数过多", warnings=warnings)
