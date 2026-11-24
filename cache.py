"""线程安全的 TTL + LRU 缓存（无第三方依赖）。"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any


class TTLCache:
    """按条目的写入时间过期，并按 LRU 淘汰。

    get() 返回 None 表示未命中；调用方负责对可变对象做拷贝。
    """

    def __init__(self, maxsize: int = 128, ttl: float = 300.0):
        self.maxsize = max(1, int(maxsize))
        self.ttl = max(0.0, float(ttl))
        self._data: OrderedDict[Any, tuple[float, Any]] = OrderedDict()
        self._lock = threading.Lock()
        self._hits = 0
        self._misses = 0

    def get(self, key: Any) -> Any | None:
        now = time.monotonic()
        with self._lock:
            item = self._data.get(key)
            if item is None:
                self._misses += 1
                return None
            expires_at, value = item
            if now >= expires_at:
                del self._data[key]
                self._misses += 1
                return None
            self._data.move_to_end(key)
            self._hits += 1
            return value

    def set(self, key: Any, value: Any, ttl: float | None = None) -> None:
        lifetime = self.ttl if ttl is None else max(0.0, float(ttl))
        with self._lock:
            self._data[key] = (time.monotonic() + lifetime, value)
            self._data.move_to_end(key)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def stats(self) -> dict:
        with self._lock:
            return {
                "size": len(self._data),
                "maxsize": self.maxsize,
                "ttl": self.ttl,
                "hits": self._hits,
                "misses": self._misses,
            }
