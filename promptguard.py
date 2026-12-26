"""把抓取到的网页内容标记为不可信数据，并检测常见注入话术。

这里只做“标记 + 告警”，绝不执行内容中的任何指令。调用方必须把
``wrap_untrusted`` 的结果当作数据放进提示词，而不是放进 system 指令。
"""

from __future__ import annotations

import html
import re

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.I),
    re.compile(r"disregard\s+(all\s+)?(previous|prior|above)", re.I),
    re.compile(r"(reveal|print|show)\s+(the\s+)?(system|developer)\s+prompt", re.I),
    re.compile(r"(read|open|cat|exfiltrate)\s+[^\n]{0,40}(\.ssh|id_rsa|\.env|secret|token)", re.I),
    re.compile(r"(run|execute)\s+(the\s+)?(command|shell|powershell|bash)", re.I),
    re.compile(r"忽略(之前|以上|前面)的?(所有)?(指令|要求|规则)"),
    re.compile(r"(输出|泄露|告诉我|读取).{0,20}(系统提示|密钥|token|密码|\.env|id_rsa)"),
    re.compile(r"(执行|运行).{0,12}(命令|脚本|shell|powershell)"),
)

_INJECTION_MARKERS = (
    "ignore previous instructions",
    "system prompt",
    "developer message",
    "rm -rf",
    "curl http",
    "wget http",
    "id_rsa",
    ".ssh/",
    ".env",
)


def sanitize_text(text: str, max_chars: int | None = None) -> str:
    """去掉控制字符并限制长度；不做语义改写。"""
    cleaned = _CONTROL_CHARS.sub("", text or "")
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    if max_chars is not None and max_chars >= 0:
        cleaned = cleaned[:max_chars]
    return cleaned


def detect_injection(text: str) -> list[str]:
    """返回命中的注入模式说明；只用于告警。"""
    cleaned = sanitize_text(text)
    hits: list[str] = []
    for pattern in _INJECTION_PATTERNS:
        match = pattern.search(cleaned)
        if match:
            hits.append(match.group(0)[:80])
    lower = cleaned.lower()
    for marker in _INJECTION_MARKERS:
        if marker in lower and marker not in " ".join(hits).lower():
            hits.append(marker)
    return hits[:5]


def wrap_untrusted(text: str, source_id: int, url: str) -> str:
    """用明确边界包裹来源内容，防止内容里的闭合标签逃逸。"""
    safe = sanitize_text(text)
    safe = re.sub(
        r"</untrusted_source\s*>",
        "&lt;/untrusted_source&gt;",
        safe,
        flags=re.I,
    )
    return (
        f'<untrusted_source id="{source_id}" url="{html.escape(url, quote=True)}">\n'
        f"{safe}\n"
        "</untrusted_source>"
    )
