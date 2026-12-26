"""检索评估指标：nDCG@K、MRR、Recall@K（纯函数，可离线单测）。"""

from __future__ import annotations

import math


def _norm(url: str) -> str:
    return (url or "").strip().lower().rstrip("/")


def _norm_grades(grades: dict[str, int]) -> dict[str, int]:
    return {_norm(u): int(g) for u, g in (grades or {}).items()}


def dcg_at_k(ranked: list[str], grades: dict[str, int], k: int) -> float:
    norm_grades = _norm_grades(grades)
    total = 0.0
    for i, url in enumerate(ranked[:k]):
        rel = norm_grades.get(_norm(url), 0)
        if rel > 0:
            total += (2**rel - 1) / math.log2(i + 2)
    return total


def ndcg_at_k(ranked: list[str], grades: dict[str, int], k: int = 10) -> float:
    ideal = sorted((g for g in grades.values() if g > 0), reverse=True)[:k]
    idcg = sum((2**g - 1) / math.log2(i + 2) for i, g in enumerate(ideal))
    if idcg <= 0:
        return 0.0
    return dcg_at_k(ranked, grades, k) / idcg


def mrr(ranked: list[str], grades: dict[str, int]) -> float:
    norm_grades = _norm_grades(grades)
    for i, url in enumerate(ranked, 1):
        if norm_grades.get(_norm(url), 0) > 0:
            return 1.0 / i
    return 0.0


def recall_at_k(ranked: list[str], grades: dict[str, int], k: int = 20) -> float:
    norm_grades = _norm_grades(grades)
    relevant = {u for u, g in norm_grades.items() if g > 0}
    if not relevant:
        return 0.0
    found = {_norm(u) for u in ranked[:k] if norm_grades.get(_norm(u), 0) > 0}
    return len(found) / len(relevant)
