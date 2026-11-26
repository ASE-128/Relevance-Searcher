"""Reciprocal-rank fusion for engine result groups."""

from __future__ import annotations

from textutil import _normalize_url


def rrf_fuse(groups: list[list[dict]], k: int = 60) -> list[dict]:
    if not groups:
        return []

    fused: dict[str, dict] = {}
    for group in groups:
        for rank, result in enumerate(group, 1):
            url = (result.get("url") or "").strip()
            key = _normalize_url(url) or f"title:{result.get('title', '').strip().lower()}"
            if key not in fused:
                fused[key] = dict(result)
                fused[key]["rrf_score"] = 0.0
                fused[key]["engine_ranks"] = []
            fused[key]["rrf_score"] += 1.0 / (k + rank)
            fused[key]["engine_ranks"].append(rank)
            if result.get("engine") and not fused[key].get("engine"):
                fused[key]["engine"] = result["engine"]
    return sorted(
        fused.values(),
        key=lambda item: (
            -item["rrf_score"],
            min(item.get("engine_ranks") or [10**9]),
        ),
    )
