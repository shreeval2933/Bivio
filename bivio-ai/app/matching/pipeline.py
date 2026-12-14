"""Database-backed scoring runs: load -> embed -> rank -> store.

score_job        a job against the whole talent pool (job published / edited)
score_candidate  one candidate against every open job (profile edited)
preview_job      score_job without writing anything (debugging, demos)
"""
from __future__ import annotations

import logging
import time

from app.ai.embeddings import get_embedder
from app.ai.gateway import get_gateway
from app.config import get_settings
from app.db import connection
from app.matching import engine, loader, store
from app.matching.models import Candidate, Job
from app.matching.text import candidate_document, job_document

log = logging.getLogger(__name__)


def _rank_job(conn, job: Job, candidates: list[Candidate], rerank_only: set[str] | None = None,
              use_llm: bool = True) -> tuple[engine.RankResult, dict]:
    s = get_settings()
    embedder = get_embedder()

    job_doc = job_document(job)
    cand_docs = {c.id: candidate_document(c, s.resume_text_max_chars) for c in candidates}
    job_vec = store.ensure_embeddings(conn, embedder, "JOB", {job.id: job_doc})[job.id]
    store.ensure_embeddings(conn, embedder, "CANDIDATE", cand_docs)

    ids = [c.id for c in candidates]
    limit = s.candidate_pool_limit if len(ids) > s.candidate_pool_limit else None
    sims = store.similarities(conn, embedder.name, job_vec, ids, limit=limit)
    if limit:  # huge pool: only the semantically nearest candidates get the detailed scoring
        candidates = [c for c in candidates if c.id in sims]

    result = engine.rank(
        job, candidates, sims,
        semantic_floor=s.semantic_floor, semantic_ceil=s.semantic_ceil,
        gateway=get_gateway() if use_llm else None, job_doc=job_doc, candidate_docs=cand_docs,
        rerank_top_n=s.rerank_top_n, rerank_only=rerank_only,
    )
    meta = {"embedder": embedder.name, "pool": len(ids), "prefiltered": bool(limit)}
    return result, meta


def score_job(job_id: str) -> dict:
    started = time.perf_counter()
    s = get_settings()
    with connection() as conn:
        job = loader.load_job(conn, job_id)
        if job is None:
            return {"status": "not_found", "jobId": job_id}
        if job.status != "OPEN":
            return {"status": "skipped", "jobId": job_id, "reason": f"job is {job.status}"}
        candidates = loader.load_candidates(conn)
        result, meta = _rank_job(conn, job, candidates)
        store.replace_job_scores(conn, job.id, result.ranked, s.match_model_version)
    summary = {
        "status": "ok", "jobId": job_id, "modelVersion": s.match_model_version, **meta,
        "scored": len(result.ranked), "excluded": len(result.excluded),
        "llmExplained": sum(1 for r in result.ranked if r.explanation.get("source") == "llm"),
        "ms": int((time.perf_counter() - started) * 1000),
    }
    log.info("score_job %s", summary)
    return summary


def score_candidate(candidate_id: str) -> dict:
    started = time.perf_counter()
    s = get_settings()
    with connection() as conn:
        cands = loader.load_candidates(conn, [candidate_id])
        if not cands:
            removed = store.deactivate_candidate(conn, candidate_id)
            return {"status": "inactive", "candidateId": candidate_id, "deactivated": removed}
        cand = cands[0]
        per_job: dict[str, engine.ScoredCandidate | None] = {}
        for job_id in loader.open_job_ids(conn):
            job = loader.load_job(conn, job_id)
            if job is None:
                continue
            # Spend an LLM call only if this candidate would land in the job's top N.
            nth = store.nth_best_score(conn, job_id, s.rerank_top_n)
            result, _ = _rank_job(conn, job, [cand], rerank_only=set(), use_llm=False)
            scored = result.ranked[0] if result.ranked else None
            if scored is not None and (nth is None or scored.base_score >= nth):
                result, _ = _rank_job(conn, job, [cand], rerank_only={cand.id})
                scored = result.ranked[0] if result.ranked else None
            per_job[job_id] = scored
        store.replace_candidate_scores(conn, candidate_id, per_job, s.match_model_version)
    summary = {
        "status": "ok", "candidateId": candidate_id, "jobs": len(per_job),
        "scored": sum(1 for v in per_job.values() if v is not None),
        "ms": int((time.perf_counter() - started) * 1000),
    }
    log.info("score_candidate %s", summary)
    return summary


def preview_job(job_id: str, limit: int = 10, use_llm: bool = False) -> dict:
    with connection() as conn:
        job = loader.load_job(conn, job_id)
        if job is None:
            return {"status": "not_found"}
        # Embeddings get cached as a side effect; no scores are written.
        result, meta = _rank_job(conn, job, loader.load_candidates(conn), use_llm=use_llm)
    return {
        "status": "ok", "job": job.title, **meta,
        "ranked": [
            {"candidateId": r.candidate_id, "score": r.score, "baseScore": round(r.base_score, 2),
             "breakdown": r.breakdown, "explanation": r.explanation}
            for r in result.ranked[:limit]
        ],
        "excluded": result.excluded,
    }
