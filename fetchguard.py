"""SSRF-safe HTTP fetching primitives for webpage extraction."""

from __future__ import annotations

import ipaddress
import socket
import urllib.parse
from dataclasses import dataclass
from urllib.robotparser import RobotFileParser

import httpx

import config
from observability import log_event


@dataclass
class FetchResult:
    ok: bool
    content: bytes = b""
    status: int = 0
    final_url: str = ""
    content_type: str = ""
    truncated: bool = False
    error: str = ""


def is_private_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value)
        return (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        )
    except ValueError:
        return True


def validate_public_url(url: str) -> str | None:
    parsed = urllib.parse.urlparse(url or "")
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return "无效 URL：仅支持 http/https 链接"
    try:
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme.lower() == "https" else 80), type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        return f"URL DNS解析失败：{exc}"
    for family, _, _, _, sockaddr in addresses:
        address = sockaddr[0].split("%", 1)[0]
        if is_private_ip(address):
            return f"已拒绝非公网地址：{address}"
    return None


_ROBOTS: dict[str, RobotFileParser | None] = {}


def robots_allowed(url: str) -> tuple[bool, str]:
    if not config.FETCH_RESPECT_ROBOTS:
        return True, ""
    parsed = urllib.parse.urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    try:
        parser = _ROBOTS.get(origin)
        if parser is None:
            parser = RobotFileParser()
            parser.set_url(f"{origin}/robots.txt")
            parser.read()
            _ROBOTS[origin] = parser
        allowed = parser.can_fetch("*", url)
        return allowed, "" if allowed else "robots.txt 禁止抓取"
    except Exception as exc:
        log_event("robots_check_failed", origin=origin, error_type=type(exc).__name__)
        return True, "robots.txt 获取失败，已按 fail-open 放行"


def guarded_get(url: str) -> FetchResult:
    initial_error = validate_public_url(url)
    if initial_error:
        return FetchResult(ok=False, error=initial_error)

    allowed, warning = robots_allowed(url)
    if not allowed:
        return FetchResult(ok=False, error=warning)

    current = url
    for redirect_count in range(config.FETCH_MAX_REDIRECTS + 1):
        error = validate_public_url(current)
        if error:
            return FetchResult(ok=False, error=error)
        allowed, warning = robots_allowed(current)
        if not allowed:
            return FetchResult(ok=False, error=warning)
        try:
            with httpx.stream(
                "GET",
                current,
                headers={
                    "User-Agent": "Mozilla/5.0",
                    "Accept": "text/html,application/xhtml+xml,text/plain,*/*",
                },
                follow_redirects=False,
                timeout=config.FETCH_TIMEOUT,
            ) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("location")
                    if not location:
                        return FetchResult(ok=False, status=response.status_code, error="重定向缺少 Location")
                    current = urllib.parse.urljoin(current, location)
                    if urllib.parse.urlparse(current).scheme.lower() == "http" and urllib.parse.urlparse(url).scheme.lower() == "https":
                        return FetchResult(ok=False, error="已拒绝 HTTPS 降级到 HTTP")
                    continue
                status = response.status_code
                content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                allowed_types = ("text/html", "application/xhtml+xml", "text/plain")
                if content_type and content_type not in allowed_types:
                    return FetchResult(ok=False, status=status, final_url=current, content_type=content_type,
                                       error=f"不支持的内容类型：{content_type}")
                chunks = []
                size = 0
                truncated = False
                for chunk in response.iter_bytes():
                    remaining = config.FETCH_MAX_BYTES - size
                    if remaining <= 0:
                        truncated = True
                        break
                    chunks.append(chunk[:remaining])
                    size += min(len(chunk), remaining)
                    if size >= config.FETCH_MAX_BYTES:
                        truncated = size > config.FETCH_MAX_BYTES
                        break
                return FetchResult(ok=status < 400, content=b"".join(chunks), status=status,
                                   final_url=current, content_type=content_type,
                                   truncated=truncated,
                                   error="" if status < 400 else f"抓取失败：HTTP {status}")
        except httpx.TimeoutException:
            return FetchResult(ok=False, error="抓取超时")
        except Exception as exc:
            return FetchResult(ok=False, error=f"抓取失败：{exc}")
    return FetchResult(ok=False, error="重定向次数超过限制")
