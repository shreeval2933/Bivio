"""Persistence for embeddings and match scores.

Score writes are atomic per job: inside one transaction, the job's current
rows are switched off and the new version's rows are upserted as current.
Readers (Node's GET /jobs/:id/candidates) see either the old ranking or the
new one, never a mix. Rolling back a model = switching is_current back to
the previous model_version's rows (see app/cli.py rollback).
"""
from __future__ import annotations

import numpy as np
import psycopg
from psycopg.types.json import Jsonb

from app.ai.embeddings import Embedder
from app.matching.engine import ScoredCandidate
from app.matching.text import content_hash


# ── embeddings ─────────────────────────────────────────────────────────────
def _as_array(value) -> np.ndarray:
    """pgvector's psycopg adapter returns a ``Vector`` (newer releases) or an ndarray."""
    if hasattr(value, "to_numpy"):
        value = value.to_numpy()
    return np.asarray(value, dtype=np.float32)


def ensure_embeddings(
    conn: psycopg.Connection, embedder: Embedder, entity_type: str, docs: dict[str, str]
) -> dict[str, np.ndarray]:
    """Return a vector per entity, embedding only those whose text changed."""
    if not docs:
        return {}
    ids = list(docs)
    existing = {
        str(r["entity_id"]): (r["content_hash"], _as_array(r["embedding"]))
        for r in conn.execute(
            """SELECT entity_id, content_hash, embedding FROM ai_embeddings
               WHERE entity_type = %s AND model = %s AND entity_id = ANY(%s::uuid[])""",
            (entity_type, embedder.name, ids),
        )
    }
    hashes = {eid: content_hash(embedder.name, text) for eid, text in docs.items()}
    stale = [eid for eid in ids if eid not in existing or existing[eid][0] != hashes[eid]]

    vectors = {eid: vec for eid, (_, vec) in existing.items() if eid not in stale}
    if stale:
        fresh = embedder.embed([docs[eid] for eid in stale])
        with conn.transaction():
            with conn.cursor() as cur:
                cur.executemany(
                    """INSERT INTO ai_embeddings (id, entity_type, entity_id, model, content_hash, embedding, updated_at)
                       VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, now() AT TIME ZONE 'UTC')
                       ON CONFLICT (entity_type, entity_id, model) DO UPDATE
                       SET content_hash = EXCLUDED.content_hash, embedding = EXCLUDED.embedding,
                           updated_at = EXCLUDED.updated_at""",
                    [(entity_type, eid, embedder.name, hashes[eid], vec) for eid, vec in zip(stale, fresh)],
                )
        vectors.update(zip(stale, fresh))
    return vectors


def similarities(
    conn: psycopg.Connection, model: str, job_vector: np.ndarray, candidate_ids: list[str],
    limit: int | None = None,
) -> dict[str, float]:
    """Cosine similarity job -> candidates, computed by pgvector (`<=>` is cosine distance).
    With `limit`, returns only the nearest candidates: the prefilter for very large pools."""
    sql = """SELECT entity_id, 1 - (embedding <=> %s) AS sim FROM ai_embeddings
             WHERE entity_type = 'CANDIDATE' AND model = %s AND entity_id = ANY(%s::uuid[])
             ORDER BY embedding <=> %s"""
    params: list = [job_vector, model, candidate_ids, job_vector]
    if limit:
        sql += " LIMIT %s"
        params.append(limit)
    return {str(r["entity_id"]): float(r["sim"]) for r in conn.execute(sql, params)}


# ── match scores ───────────────────────────────────────────────────────────
_UPSERT = """
INSERT INTO match_scores (id, job_id, candidate_id, score, breakdown, explanation, model_version, is_current, computed_at)
VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, %s, true, now() AT TIME ZONE 'UTC')
ON CONFLICT (job_id, candidate_id, model_version) DO UPDATE
SET score = EXCLUDED.score, breakdown = EXCLUDED.breakdown, explanation = EXCLUDED.explanation,
    is_current = true, computed_at = EXCLUDED.computed_at
"""


def _row(job_id: str, s: ScoredCandidate, version: str) -> tuple:
    return (job_id, s.candidate_id, round(s.score, 2), Jsonb(s.breakdown), Jsonb(s.explanation), version)


def _lock_job(conn: psycopg.Connection, job_id: str) -> None:
    # Serialises writers per job (e.g. SCORE_JOB and SCORE_CANDIDATE running at once).
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"match:{job_id}",))


def replace_job_scores(conn: psycopg.Connection, job_id: str, ranked: list[ScoredCandidate], version: str) -> None:
    with conn.transaction():
        _lock_job(conn, job_id)
        conn.execute("UPDATE match_scores SET is_current = false WHERE job_id = %s AND is_current", (job_id,))
        with conn.cursor() as cur:
            cur.executemany(_UPSERT, [_row(job_id, s, version) for s in ranked])


def replace_candidate_scores(
    conn: psycopg.Connection, candidate_id: str, per_job: dict[str, ScoredCandidate | None], version: str
) -> None:
    """per_job: job_id -> new score, or None when the candidate no longer qualifies."""
    with conn.transaction():
        for job_id in sorted(per_job):          # fixed lock order avoids deadlocks
            _lock_job(conn, job_id)
            conn.execute(
                "UPDATE match_scores SET is_current = false WHERE job_id = %s AND candidate_id = %s AND is_current",
                (job_id, candidate_id),
            )
            scored = per_job[job_id]
            if scored is not None:
                conn.execute(_UPSERT, _row(job_id, scored, version))


def deactivate_candidate(conn: psycopg.Connection, candidate_id: str) -> int:
    with conn.transaction():
        cur = conn.execute(
            "UPDATE match_scores SET is_current = false WHERE candidate_id = %s AND is_current", (candidate_id,))
        return cur.rowcount


def nth_best_score(conn: psycopg.Connection, job_id: str, n: int) -> float | None:
    row = conn.execute(
        "SELECT score FROM match_scores WHERE job_id = %s AND is_current ORDER BY score DESC OFFSET %s LIMIT 1",
        (job_id, max(n - 1, 0)),
    ).fetchone()
    return float(row["score"]) if row else None


def rollback(conn: psycopg.Connection, version: str, job_id: str | None = None) -> int:
    """Make `version` current again (for one job or all jobs that have rows of it)."""
    where, params = ("AND job_id = %s", (job_id,)) if job_id else ("", ())
    with conn.transaction():
        jobs = [str(r["job_id"]) for r in conn.execute(
            f"SELECT DISTINCT job_id FROM match_scores WHERE model_version = %s {where}", (version, *params))]
        for jid in sorted(jobs):
            _lock_job(conn, jid)
            conn.execute("UPDATE match_scores SET is_current = false WHERE job_id = %s AND is_current", (jid,))
            conn.execute("UPDATE match_scores SET is_current = true WHERE job_id = %s AND model_version = %s",
                         (jid, version))
        return len(jobs)
