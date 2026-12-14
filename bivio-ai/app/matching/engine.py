"""The ranking core: filters -> factor scores -> weighted score -> LLM re-rank.

Pure with respect to the database: it receives already-loaded objects and
similarities, so the live pipeline and the offline eval run the exact same
code.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from app.ai.gateway import AIGateway
from app.matching import explain, filters, rerank, scorers
from app.matching.models import Candidate, Job


@dataclass
class ScoredCandidate:
    candidate_id: str
    score: float                         # final, 0..100
    base_score: float                    # before the LLM adjustment
    breakdown: dict[str, dict[str, float]]
    explanation: dict
    factors: dict[str, scorers.Factor] = field(repr=False, default_factory=dict)


@dataclass
class RankResult:
    ranked: list[ScoredCandidate]
    excluded: dict[str, list[str]]       # candidate_id -> hard-filter reasons


def rank(
    job: Job,
    candidates: list[Candidate],
    similarities: dict[str, float | None],
    *,
    semantic_floor: float,
    semantic_ceil: float,
    gateway: AIGateway | None = None,
    job_doc: str | None = None,
    candidate_docs: dict[str, str] | None = None,
    rerank_top_n: int = 20,
    rerank_only: set[str] | None = None,
    today: date | None = None,
) -> RankResult:
    excluded: dict[str, list[str]] = {}
    scored: list[ScoredCandidate] = []

    for c in candidates:
        fr = filters.check(job, c)
        if not fr.eligible:
            excluded[c.id] = fr.reasons
            continue
        sim = similarities.get(c.id)
        factors = scorers.compute_factors(job, c, sim, semantic_floor, semantic_ceil, today)
        base, breakdown = scorers.combine(job, factors)
        scored.append(ScoredCandidate(
            candidate_id=c.id, score=base, base_score=base, breakdown=breakdown,
            explanation=explain.deterministic(job, factors, base, sim), factors=factors,
        ))

    scored.sort(key=lambda s: (-s.base_score, s.candidate_id))

    if gateway is not None and gateway.enabled and job_doc and candidate_docs:
        targets = [s for s in scored if s.candidate_id in rerank_only] if rerank_only is not None \
            else scored[:rerank_top_n]
        items = [{
            "candidate_id": s.candidate_id,
            "candidate_doc": candidate_docs.get(s.candidate_id, ""),
            "base_score": s.base_score,
            "factor_scores": {name: f.score for name, f in s.factors.items()},
        } for s in targets]
        llm = rerank.rerank(gateway, job, job_doc, items)
        for s in scored:
            out = llm.get(s.candidate_id)
            if not out:
                continue
            s.score = scorers.clamp(s.base_score + out["adjustment"])
            s.explanation.update({
                "source": "llm",
                "strengths": out["strengths"] or s.explanation["strengths"],
                "gaps": out["gaps"] or s.explanation["gaps"],
                "summary": out["summary"] or s.explanation["summary"],
                "llm": {k: out[k] for k in ("adjustment", "model", "cached", "promptVersion")},
            })

    scored.sort(key=lambda s: (-s.score, -s.base_score, s.candidate_id))
    for s in scored:
        s.score = round(s.score, 2)
    return RankResult(scored, excluded)
