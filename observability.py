"""stderr 结构化观测。MCP 的 stdout 只能走协议，诊断一律写 stderr。"""

from __future__ import annotations

import hashlib
import json
import sys
import time


def query_hash(query: str) -> str:
    """短哈希，避免在日志里落完整查询。"""
    return hashlib.sha1((query or "").encode("utf-8")).hexdigest()[:12]


def log_event(event: str, **fields) -> None:
    payload = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event}
    payload.update({k: v for k, v in fields.items() if v is not None})
    try:
        print(json.dumps(payload, ensure_ascii=False, default=str), file=sys.stderr)
    except Exception:
        # 观测失败不能影响检索主流程。
        pass
