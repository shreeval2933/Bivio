"""PARSE_RESUME job: load file -> extract (isolated process) -> parse -> save draft.

The parsed text also feeds the matcher (it reads the primary résumé's
parsed_text), so a SCORE_CANDIDATE job is queued after every successful parse.
"""
from __future__ import annotations

import logging
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import date

from psycopg.types.json import Jsonb

from app.config import get_settings
from app.db import connection
from app.resume.extract import ExtractError, Extracted, extract_pdf
from app.resume.parser import PARSER_VERSION, parse
from app.resume.skills import SkillMatcher
from app.resume.storage import StorageError, read_resume

log = logging.getLogger(__name__)


def extract_isolated(data: bytes, timeout: float) -> Extracted:
    """Run MuPDF in a child process so a hostile or broken PDF can neither
    crash the worker nor hang it past `timeout` seconds."""
    pool = ProcessPoolExecutor(max_workers=1)
    try:
        return pool.submit(extract_pdf, data).result(timeout=timeout)
    except FutureTimeout as exc:
        for proc in list(getattr(pool, "_processes", {}).values()):
            proc.terminate()
        raise ExtractError("timeout") from exc
    except ExtractError:
        raise
    except Exception as exc:  # child crashed (BrokenProcessPool) or unexpected error
        raise ExtractError("extract_failed", str(exc)[:200]) from exc
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _set_status(conn, resume_id: str, status: str, error: str | None = None) -> None:
    conn.execute(
        "UPDATE resumes SET parse_status = %s, parse_error = %s WHERE id = %s",
        (status, error, resume_id),
    )


def _enqueue_rescore(conn, candidate_id: str) -> None:
    conn.execute(
        """INSERT INTO ai_jobs (id, kind, entity_id, status, run_after, created_at, updated_at)
           VALUES (gen_random_uuid(), 'SCORE_CANDIDATE', %s, 'PENDING',
                   (now() AT TIME ZONE 'UTC') + interval '5 seconds',
                   (now() AT TIME ZONE 'UTC'), (now() AT TIME ZONE 'UTC'))
           ON CONFLICT (kind, entity_id) WHERE status = 'PENDING'
           DO UPDATE SET run_after = GREATEST(ai_jobs.run_after, EXCLUDED.run_after),
                         updated_at = EXCLUDED.updated_at""",
        (candidate_id,),
    )


def parse_resume(resume_id: str) -> dict:
    started = time.perf_counter()
    s = get_settings()
    with connection() as conn:
        row = conn.execute(
            "SELECT id, candidate_id, file_url FROM resumes WHERE id = %s", (resume_id,)
        ).fetchone()
        if row is None:
            return {"status": "missing", "resumeId": resume_id}
        _set_status(conn, resume_id, "PARSING")
        catalogue = [(str(r["id"]), r["name"])
                     for r in conn.execute("SELECT id, name FROM skills WHERE is_approved")]

    # Expected failures (bad file, scanned PDF, timeout) are final: retrying
    # cannot fix them, so they are recorded on the résumé, not re-raised.
    try:
        data = read_resume(row["file_url"])
        extracted = extract_isolated(data, s.resume_parse_timeout_seconds)
    except (StorageError, ExtractError) as exc:
        with connection() as conn:
            _set_status(conn, resume_id, "FAILED", exc.code)
        log.warning("parse_resume %s failed: %s", resume_id, exc)
        return {"status": "failed", "resumeId": resume_id, "error": exc.code}

    text = extracted.text
    if len(text.strip()) < 50:
        with connection() as conn:
            conn.execute(
                """UPDATE resumes SET parse_status = 'NO_TEXT', parse_error = 'no_text_layer',
                          parsed_text = NULL, parsed_data = NULL, parser_version = %s,
                          parsed_at = (now() AT TIME ZONE 'UTC') WHERE id = %s""",
                (PARSER_VERSION, resume_id),
            )
        return {"status": "no_text", "resumeId": resume_id}

    result = parse(extracted, SkillMatcher(catalogue), date.today())
    ms = int((time.perf_counter() - started) * 1000)
    result["stats"]["ms"] = ms
    with connection() as conn:
        with conn.transaction():
            conn.execute(
                """UPDATE resumes SET parse_status = 'DONE', parse_error = NULL, parsed_text = %s,
                          parsed_data = %s, parser_version = %s, parsed_at = (now() AT TIME ZONE 'UTC')
                   WHERE id = %s""",
                (text, Jsonb(result), PARSER_VERSION, resume_id),
            )
            _enqueue_rescore(conn, str(row["candidate_id"]))
    summary = {
        "status": "ok", "resumeId": resume_id, "ms": ms, "skills": len(result["skills"]),
        "work": len(result["work"]), "education": len(result["education"]),
        "sections": result["stats"]["sections"],
    }
    log.info("parse_resume %s", summary)
    return summary
