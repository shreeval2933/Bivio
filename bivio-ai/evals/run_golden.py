"""Offline eval on the hand-labelled golden set — no database, no LLM.

  python -m evals.run_golden                      # fastembed (real embeddings)
  python -m evals.run_golden --embedder hashing   # no model download
  python -m evals.run_golden --min-ndcg 0.85      # CI gate: exit 1 below threshold

Also prints two ablations so you can see what each part of the hybrid adds:
  skills-only  : every weight on the skill factor (a keyword matcher)
  no-semantic  : hybrid with the embedding similarity removed
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from app.ai.embeddings import FastEmbedEmbedder, HashingEmbedder, cosine
from app.matching import engine
from app.matching.models import (
    Candidate, CandidateSkill, Job, JobSkill, Portfolio, PortfolioProject, WorkItem,
)
from app.matching.text import candidate_document, job_document
from evals.metrics import mrr, ndcg_at_k, recall_at_k, summarize

GOLDEN = Path(__file__).parent / "golden" / "golden_v1.json"
FLOOR, CEIL = 0.55, 0.85


def load_golden(path: Path = GOLDEN) -> tuple[list[Job], list[Candidate], dict[str, dict[str, float]]]:
    data = json.loads(path.read_text("utf-8"))
    names = data["skills"]
    jobs = []
    for j in data["jobs"]:
        spec = {k: v for k, v in j.items() if k != "skills"}
        jobs.append(Job(**spec, skills=[JobSkill(s["id"], names[s["id"]], s.get("mandatory", False))
                                        for s in j["skills"]]))
    cands = []
    for c in data["candidates"]:
        p = c.get("portfolio")
        portfolio = None
        if p:
            portfolio = Portfolio(
                hourly_rate=p.get("hourly_rate"), total_contracts=p.get("total_contracts", 0),
                avg_rating=p.get("avg_rating"),
                projects=[PortfolioProject(x["title"], x.get("description"), None, tuple(x.get("skills", [])))
                          for x in p.get("projects", [])],
            )
        cands.append(Candidate(
            id=c["id"], headline=c.get("headline"), experience_years=c.get("experience_years"),
            highest_education=c.get("highest_education"), location=c.get("location"),
            notice_period=c.get("notice_period"), open_to_freelance=c.get("open_to_freelance", False),
            skills=[CandidateSkill(sid, names[sid], prof, yrs) for sid, prof, yrs in c["skills"]],
            work=[WorkItem(w["title"], w["company"], w.get("description")) for w in c.get("work", [])],
            portfolio=portfolio,
        ))
    return jobs, cands, data["labels"]


def evaluate(jobs, cands, labels, embedder, variant: str = "hybrid") -> tuple[dict, list[dict]]:
    vecs = dict(zip([c.id for c in cands], embedder.embed([candidate_document(c) for c in cands])))
    per_job = []
    for job in jobs:
        if variant == "skills-only":
            job = Job(**{**job.__dict__, "weights": {"skill": 100}})
        sims: dict[str, float | None] = {}
        if variant != "no-semantic":
            jv = embedder.embed([job_document(job)])[0]
            sims = {cid: cosine(jv, v) for cid, v in vecs.items()}
        result = engine.rank(job, cands, sims, semantic_floor=FLOOR, semantic_ceil=CEIL)
        # Filtered-out candidates go to the bottom, in a fixed order.
        order = [r.candidate_id for r in result.ranked] + sorted(result.excluded)
        grades = {cid: float(g) for cid, g in labels.get(job.id, {}).items()}
        per_job.append({
            "job": job.id, "ndcg@10": ndcg_at_k(order, grades, 10), "recall@5": recall_at_k(order, grades, 5),
            "mrr": mrr(order, grades), "top3": order[:3],
        })
    return summarize(per_job), per_job


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--embedder", choices=["fastembed", "hashing"], default="fastembed")
    ap.add_argument("--min-ndcg", type=float, default=None, help="fail (exit 1) below this mean NDCG@10")
    a = ap.parse_args()

    embedder = FastEmbedEmbedder("BAAI/bge-small-en-v1.5") if a.embedder == "fastembed" else HashingEmbedder()
    jobs, cands, labels = load_golden()

    print(f"golden_v1 · {len(jobs)} jobs × {len(cands)} candidates · embedder={embedder.name}\n")
    headline = None
    for variant in ("hybrid", "no-semantic", "skills-only"):
        summary, per_job = evaluate(jobs, cands, labels, embedder, variant)
        if variant == "hybrid":
            headline = summary
            for row in per_job:
                print(f"  {row['job']:<10} ndcg@10={row['ndcg@10']:.3f} recall@5={row['recall@5']:.2f} "
                      f"mrr={row['mrr']:.2f} top3={row['top3']}")
            print()
        print(f"{variant:<12} ndcg@10={summary['ndcg@10']:.4f}  recall@5={summary['recall@5']:.4f}  "
              f"mrr={summary['mrr']:.4f}")

    if a.min_ndcg is not None and headline and headline["ndcg@10"] < a.min_ndcg:
        print(f"\nFAIL: hybrid NDCG@10 {headline['ndcg@10']:.4f} < {a.min_ndcg}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
