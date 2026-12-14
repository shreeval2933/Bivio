"""Operator commands.

  python -m app.cli score-job <job_id>
  python -m app.cli score-all              # every OPEN job
  python -m app.cli score-candidate <candidate_id>
  python -m app.cli preview <job_id> [--limit 10] [--llm]
  python -m app.cli rollback <model_version> [--job <job_id>]
  python -m app.cli worker                 # run the queue consumer in the foreground
  python -m app.cli parse-resume <resume_id>
  python -m app.cli parse-resumes [--all]  # backfill: unparsed résumés (or every one)
"""
from __future__ import annotations

import argparse
import json
import logging

from app.db import connection
from app.matching import loader, pipeline, store


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="python -m app.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("score-job").add_argument("job_id")
    sub.add_parser("score-all")
    sub.add_parser("score-candidate").add_argument("candidate_id")
    pv = sub.add_parser("preview")
    pv.add_argument("job_id")
    pv.add_argument("--limit", type=int, default=10)
    pv.add_argument("--llm", action="store_true")
    rb = sub.add_parser("rollback")
    rb.add_argument("model_version")
    rb.add_argument("--job")
    sub.add_parser("worker")
    sub.add_parser("parse-resume").add_argument("resume_id")
    sub.add_parser("parse-resumes").add_argument("--all", action="store_true")
    a = p.parse_args()

    if a.cmd == "score-job":
        out = pipeline.score_job(a.job_id)
    elif a.cmd == "score-all":
        with connection() as conn:
            ids = loader.open_job_ids(conn)
        out = [pipeline.score_job(j) for j in ids]
    elif a.cmd == "score-candidate":
        out = pipeline.score_candidate(a.candidate_id)
    elif a.cmd == "preview":
        out = pipeline.preview_job(a.job_id, a.limit, a.llm)
    elif a.cmd == "parse-resume":
        from app.resume.pipeline import parse_resume

        out = parse_resume(a.resume_id)
    elif a.cmd == "parse-resumes":
        from app.resume.pipeline import parse_resume

        with connection() as conn:
            where = "" if a.all else "WHERE parse_status IS NULL OR parse_status <> 'DONE'"
            ids = [str(r["id"]) for r in conn.execute(f"SELECT id FROM resumes {where} ORDER BY uploaded_at")]
        out = [parse_resume(i) for i in ids]
    elif a.cmd == "rollback":
        with connection() as conn:
            out = {"jobsRolledBack": store.rollback(conn, a.model_version, a.job)}
    else:
        from app.worker import Worker

        w = Worker()
        w.start()
        try:
            while w.running:
                w._stop.wait(1)
        except KeyboardInterrupt:
            w.stop()
        return
    print(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    main()
