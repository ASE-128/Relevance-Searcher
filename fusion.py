"""多引擎结果融合：Reciprocal Rank Fusion（RRF）。

同一 URL 在不同引擎的排名会累加分数；同 URL 只保留排名最靠前的那条记录。
不依赖外部库，便于离线单测。
"""

from __future__ import annotations

from textutil import _normalize_url


def rrf_fuse(groups: list[list[dict]], k: int = 60) -> list[dict]:
    """把每个引擎组的有序结果融合成一份列表。

    参数:
        groups: 每个元素是一组按引擎排名排序的结果
        k: RRF 平滑常数，通常 60

    返回:
        按 RRF 分数降序的列表，每条附加 ``rrf_score``；
        相同 URL 仅保留首次出现（最高排名）的记录。
    """
    if not groups:
        return []

    scores: dict[str, float] = {}
    best: dict[str, dict] = {}
    best_rank: dict[str, int] = {}
    order: dict[str, int] = {}
    seq = 0

    for group in groups:
        for rank, item in enumerate(group or []):
            url = (item.get("url") or "").strip()
            if not url:
                continue
            key = _normalize_url(url) or url
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank + 1)
            if key not in best:
                order[key] = seq
                seq += 1
            if key not in best_rank or rank < best_rank[key]:
                best[key] = item
                best_rank[key] = rank

    fused: list[dict] = []
    for key, item in best.items():
        row = dict(item)
        row["rrf_score"] = round(scores[key], 6)
        fused.append(row)

    fused.sort(key=lambda r: (-r["rrf_score"], order[_normalize_url(r.get("url", "")) or r.get("url", "")]))
    return fused
