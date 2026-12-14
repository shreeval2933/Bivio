"""Offline replay on real data: did recruiters act on the candidates we ranked high?

  python -m evals.replay

Labels come from what recruiters actually did:
  full-time  HIRED=3, OFFERED or reached INTERVIEW/OA/OFFER stage=2,
             moved past screening=1, rejected at screening=0
  freelance  ACCEPTED=3, SHORTLISTED=2, REJECTED=0
Excluded: still APPLIED/SUBMITTED (not judged yet) and WITHDRAWN (the
candidate's choice, not a judgment of fit).

Each model_version that has scores for these jobs is evaluated on the same
labelled candidates, so versions can be compared side by side.

Known bias: recruiters only judged candidates they saw, ordered by the old
ranking, so history slightly favours the incumbent version. The golden set
(evals/run_golden.py) does not have this bias.
"""
from __future__ import annotations

from collections import defaultdict

from app.db import connection
from evals.metrics import mrr, ndcg_at_k, recall_at_k, summarize

STAGE_GRADE = {"OFFER": 2, "INTERVIEW": 2, "OA": 2, "CUSTOM": 1, "SCREENING": 0}


def load_labels(conn) -> dict[str, dict[str, float]]:
    labels: dict[str, dict[str, float]] = defaultdict(dict)
    rows = conn.execute(
        """SELECT a.job_id, a.candidate_id, a.status::text AS status,
                  MAX(CASE hs.stage_type::text WHEN 'OFFER' THEN 2 WHEN 'INTERVIEW' THEN 2 WHEN 'OA' THEN 2
                                               WHEN 'CUSTOM' THEN 1 ELSE 0 END) AS reached
           FROM applications a
           LEFT JOIN stage_movements sm ON sm.application_id = a.id
           LEFT JOIN hiring_stages hs ON hs.id = sm.to_stage_id
           WHERE a.status::text NOT IN ('APPLIED', 'WITHDRAWN')
           GROUP BY a.id"""
    ).fetchall()
    for r in rows:
        reached = r["reached"] or 0
        grade = {"HIRED": 3, "OFFERED": 2}.get(r["status"], reached)
        labels[str(r["job_id"])][str(r["candidate_id"])] = float(grade)
    for r in conn.execute(
        """SELECT job_id, candidate_id, status::text AS status FROM proposals
           WHERE status::text IN ('ACCEPTED', 'SHORTLISTED', 'REJECTED')"""
    ):
        labels[str(r["job_id"])][str(r["candidate_id"])] = {"ACCEPTED": 3.0, "SHORTLISTED": 2.0}.get(r["status"], 0.0)
    # A ranking test needs at least one relevant and one other candidate.
    return {j: g for j, g in labels.items() if len(g) >= 2 and any(v >= 2 for v in g.values())}


def main() -> None:
    with connection() as conn:
        labels = load_labels(conn)
        if not labels:
            print("No jobs with enough recruiter decisions yet (need >= 2 judged candidates, >= 1 relevant).")
            return
        rows = conn.execute(
            """SELECT job_id, candidate_id, model_version, score FROM match_scores
               WHERE job_id = ANY(%s::uuid[])""",
            (list(labels),),
        ).fetchall()

    scores: dict[str, dict[str, dict[str, float]]] = defaultdict(lambda: defaultdict(dict))
    for r in rows:
        scores[r["model_version"] or "unversioned"][str(r["job_id"])][str(r["candidate_id"])] = float(r["score"])

    print(f"{len(labels)} job(s) with recruiter decisions; "
          f"{sum(len(g) for g in labels.values())} labelled candidates\n")
    for version, by_job in sorted(scores.items()):
        per_job = []
        for job_id, grades in labels.items():
            job_scores = by_job.get(job_id, {})
            # Labelled candidates only; unscored ones (filtered out) rank last.
            order = sorted(grades, key=lambda cid: (-job_scores.get(cid, -1.0), cid))
            per_job.append({"ndcg@10": ndcg_at_k(order, grades, 10), "recall@5": recall_at_k(order, grades, 5),
                            "mrr": mrr(order, grades), "coverage": sum(c in job_scores for c in grades) / len(grades)})
        s = summarize(per_job)
        print(f"{version:<16} jobs={s['jobs']}  ndcg@10={s['ndcg@10']:.4f}  recall@5={s['recall@5']:.4f}  "
              f"mrr={s['mrr']:.4f}  scored-coverage={s['coverage']:.2f}")


if __name__ == "__main__":
    main()
