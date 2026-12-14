"""Deterministic explanation built from factor evidence.

Every candidate gets this, with or without an LLM: the recruiter always sees
why a score is what it is. When the LLM re-ranker runs, its strengths/gaps
replace these for the top candidates, and these remain the fallback.
"""
from __future__ import annotations

from app.matching.scorers import Factor, resolve_weights
from app.matching.models import Job


def deterministic(job: Job, factors: dict[str, Factor], base_score: float, similarity: float | None) -> dict:
    weights = resolve_weights(job)
    # Order evidence by how much that factor matters to this recruiter.
    ordered = sorted(factors.items(), key=lambda kv: weights.get(kv[0], 0), reverse=True)
    strengths = [s for _, f in ordered for s in f.strengths][:3]
    gaps = [g for _, f in ordered for g in f.gaps][:3]
    low_data = sorted(name for name, f in factors.items() if f.low_data)

    band = "Strong" if base_score >= 80 else "Good" if base_score >= 65 else "Partial" if base_score >= 50 else "Weak"
    lead = strengths[0].lower() if strengths else None
    summary = f"{band} match" + (f": {lead}" if lead else "") + "."
    if gaps:
        summary += f" Main gap: {gaps[0].lower()}."

    return {
        "source": "rules",
        "strengths": strengths,
        "gaps": gaps,
        "summary": summary,
        "baseScore": round(base_score, 2),
        "semantic": None if similarity is None else round(similarity, 4),
        "lowDataFactors": low_data,
        "llm": None,
    }
