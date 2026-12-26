"""可选 embedding rerank：默认关闭，任何失败都退回原顺序。"""

from __future__ import annotations

import math

import httpx

import config
from observability import log_event


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def _embeddings_url() -> str:
    url = config.EMBEDDING_API_URL.rstrip("/")
    if not url:
        return ""
    return url if url.endswith("/embeddings") else url + "/embeddings"


def rerank(
    query: str,
    items: list[dict],
    text_key: str = "snippet",
) -> tuple[list[dict], bool, list[str]]:
    """返回 (结果, 是否实际重排, 告警)。

    - `RESEARCH_RERANK=0`（默认）直接返回原列表；
    - 缺 URL/模型或网络失败时返回原列表，并给出告警；
    - 成功时按 query 与文本的余弦相似度降序排列。
    """
    if not config.RESEARCH_RERANK or len(items) < 2:
        return items, False, []

    url = _embeddings_url()
    if not url or not config.EMBEDDING_MODEL:
        warning = "embedding rerank 已启用，但缺少 EMBEDDING_API_URL 或 EMBEDDING_MODEL，已退回原顺序"
        log_event("rerank_skipped", reason="missing_config")
        return items, False, [warning]

    texts = [str(item.get(text_key, ""))[:4000] for item in items]
    payload = {"model": config.EMBEDDING_MODEL, "input": [query] + texts}
    headers = {"Content-Type": "application/json"}
    if config.EMBEDDING_API_KEY:
        headers["Authorization"] = f"Bearer {config.EMBEDDING_API_KEY}"

    try:
        resp = httpx.post(
            url,
            json=payload,
            headers=headers,
            timeout=config.EMBEDDING_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json().get("data", [])
        vectors = [row.get("embedding", []) for row in data]
        if len(vectors) != len(items) + 1:
            raise ValueError("embedding 数量不匹配")
        query_vec = vectors[0]
        scored = [
            (_cosine(query_vec, vec), index, item)
            for index, (vec, item) in enumerate(zip(vectors[1:], items))
        ]
        scored.sort(key=lambda row: (-row[0], row[1]))
        return [row[2] for row in scored], True, []
    except Exception as exc:
        log_event("rerank_failed", error=type(exc).__name__, detail=str(exc)[:200])
        return items, False, [f"embedding rerank 失败，已退回原顺序：{type(exc).__name__}"]
