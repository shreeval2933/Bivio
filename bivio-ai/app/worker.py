"""Queue consumer for ai_jobs (produced by bivio-backend's matching.queue.ts).

Claiming uses SELECT ... FOR UPDATE SKIP LOCKED, so several workers can run
side by side and never take the same row. Failures retry with exponential
backoff; rows stuck in RUNNING (worker crashed mid-job) are recovered.
"""
from __future__ import annotations

import logging
import threading

import psycopg

from app.config import get_settings
from app.db import connection
from app.matching import pipeline
from app.resume import pipeline as resume_pipeline

log = logging.getLogger(__name__)

STALE_RUNNING_MINUTES = 15
BACKOFF_BASE_SECONDS = 30

HANDLERS = {
    "SCORE_JOB": pipeline.score_job,
    "SCORE_CANDIDATE": pipeline.score_candidate,
    "PARSE_RESUME": resume_pipeline.parse_resume,
}

_NOW = "(now() AT TIME ZONE 'UTC')"


def claim(conn: psycopg.Connection) -> dict | None:
    # Only kinds this build can run: during a deploy an older worker must leave
    # new kinds for a newer one instead of claiming and failing them.
    with conn.transaction():
        return conn.execute(
            f"""UPDATE ai_jobs SET status = 'RUNNING', locked_at = {_NOW}, attempts = attempts + 1, updated_at = {_NOW}
                WHERE id = (SELECT id FROM ai_jobs WHERE status = 'PENDING' AND run_after <= {_NOW}
                              AND kind = ANY(%s)
                            ORDER BY run_after FOR UPDATE SKIP LOCKED LIMIT 1)
                RETURNING id, kind, entity_id, attempts""",
            (list(HANDLERS),),
        ).fetchone()


def complete(conn: psycopg.Connection, job_id) -> None:
    conn.execute(f"UPDATE ai_jobs SET status = 'DONE', last_error = NULL, updated_at = {_NOW} WHERE id = %s",
                 (job_id,))


def fail(conn: psycopg.Connection, job: dict, error: str, max_attempts: int) -> None:
    error = error[:2000]
    if job["attempts"] >= max_attempts:
        conn.execute(f"UPDATE ai_jobs SET status = 'FAILED', last_error = %s, updated_at = {_NOW} WHERE id = %s",
                     (error, job["id"]))
        if job["kind"] == "PARSE_RESUME":
            # otherwise the résumé stays PENDING and the UI waits for ever; FAILED offers Retry
            conn.execute("""UPDATE resumes SET parse_status = 'FAILED', parse_error = 'internal'
                            WHERE id = %s AND parse_status IN ('PENDING', 'PARSING')""", (job["entity_id"],))
        return
    delay = BACKOFF_BASE_SECONDS * 2 ** (job["attempts"] - 1)
    try:
        with conn.transaction():
            conn.execute(
                f"""UPDATE ai_jobs SET status = 'PENDING', last_error = %s, locked_at = NULL,
                       run_after = {_NOW} + make_interval(secs => %s), updated_at = {_NOW} WHERE id = %s""",
                (error, delay, job["id"]),
            )
    except psycopg.errors.UniqueViolation:
        # A newer PENDING row for the same entity already exists and will redo this work.
        conn.execute(f"UPDATE ai_jobs SET status = 'DONE', last_error = %s, updated_at = {_NOW} WHERE id = %s",
                     (f"superseded after error: {error}", job["id"]))


def housekeeping(conn: psycopg.Connection) -> None:
    with conn.transaction():
        # Crashed mid-run: back to PENDING unless a newer pending row exists.
        conn.execute(
            f"""UPDATE ai_jobs j SET status = 'PENDING', locked_at = NULL, updated_at = {_NOW}
                WHERE j.status = 'RUNNING' AND j.locked_at < {_NOW} - make_interval(mins => %s)
                  AND NOT EXISTS (SELECT 1 FROM ai_jobs p WHERE p.status = 'PENDING'
                                  AND p.kind = j.kind AND p.entity_id = j.entity_id)""",
            (STALE_RUNNING_MINUTES,),
        )
        conn.execute(
            f"""UPDATE ai_jobs SET status = 'DONE', last_error = 'superseded (stale run)', updated_at = {_NOW}
                WHERE status = 'RUNNING' AND locked_at < {_NOW} - make_interval(mins => %s)""",
            (STALE_RUNNING_MINUTES,),
        )
        conn.execute(f"DELETE FROM ai_jobs WHERE status = 'DONE' AND updated_at < {_NOW} - interval '7 days'")


def run_once() -> bool:
    """Process at most one job. Returns True if a job was found."""
    s = get_settings()
    with connection() as conn:
        job = claim(conn)
        if job is None:
            return False
        handler = HANDLERS.get(job["kind"])
        try:
            if handler is None:
                raise ValueError(f"unknown job kind {job['kind']}")
            handler(str(job["entity_id"]))
            complete(conn, job["id"])
        except Exception as exc:  # noqa: BLE001 — any failure is recorded on the row
            log.exception("ai job %s %s failed", job["kind"], job["entity_id"])
            fail(conn, job, f"{type(exc).__name__}: {exc}", s.worker_max_attempts)
        return True


class Worker:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if not self.running:
            self._thread = threading.Thread(target=self._loop, name="ai-worker", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 30) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)

    def _loop(self) -> None:
        s = get_settings()
        log.info("ai worker started")
        idle = 0
        while not self._stop.is_set():
            try:
                if idle % 30 == 0:
                    with connection() as conn:
                        housekeeping(conn)
                found = run_once()
            except Exception:  # database blip: wait and carry on
                log.exception("worker loop error")
                found = False
            idle = 0 if found else idle + 1
            if not found:
                self._stop.wait(s.worker_poll_seconds)
        log.info("ai worker stopped")
