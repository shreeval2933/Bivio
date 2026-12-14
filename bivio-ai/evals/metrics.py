"""Ranking metrics.

grades: relevance per candidate, 0 = rejected/unfit ... 3 = hired/ideal.
  NDCG@k   graded: is the best talent near the top? (1.0 = ideal order)
  Recall@k share of relevant candidates (grade >= 2) that appear in the top k
  MRR      1 / rank of the first relevant candidate
"""
from __future__ import annotations

import math


def dcg(grades: list[float]) -> float:
    return sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(grades))


def ndcg_at_k(ranked_ids: list[str], grades: dict[str, float], k: int = 10) -> float:
    ideal = dcg(sorted(grades.values(), reverse=True)[:k])
    if ideal == 0:
        return 0.0
    return dcg([grades.get(cid, 0) for cid in ranked_ids[:k]]) / ideal


def recall_at_k(ranked_ids: list[str], grades: dict[str, float], k: int = 20, relevant: float = 2) -> float:
    rel = {cid for cid, g in grades.items() if g >= relevant}
    if not rel:
        return 0.0
    return len(rel & set(ranked_ids[:k])) / len(rel)


def mrr(ranked_ids: list[str], grades: dict[str, float], relevant: float = 2) -> float:
    for i, cid in enumerate(ranked_ids):
        if grades.get(cid, 0) >= relevant:
            return 1.0 / (i + 1)
    return 0.0


def summarize(per_job: list[dict]) -> dict:
    if not per_job:
        return {"jobs": 0}
    keys = [k for k in per_job[0] if isinstance(per_job[0][k], float)]
    return {"jobs": len(per_job), **{k: round(sum(j[k] for j in per_job) / len(per_job), 4) for k in keys}}
