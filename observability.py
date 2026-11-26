"""Privacy-preserving stderr event logging."""

from __future__ import annotations

import hashlib
import json
import sys


def query_hash(query: str) -> str:
    return hashlib.sha256((query or "").encode("utf-8")).hexdigest()[:12]


def log_event(event: str, **fields: object) -> None:
    record = {"event": event, **fields}
    print(json.dumps(record, ensure_ascii=False, sort_keys=True), file=sys.stderr)
