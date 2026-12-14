"""Field-level accuracy of the résumé parser on synthetic résumés.

Every spec in golden_resumes.json is rendered in every layout of make_pdf.py,
parsed, and compared with the known answers:

  skills     precision / recall against the expected catalogue skills
  work       entry recall & precision (matched by company + start year),
             then title, company, start month and end/current accuracy
  education  entry recall (matched by end year + institution), degree,
             field-of-study and institution accuracy
  years      mean absolute error of total experience (internships excluded)

  python -m evals.resume.run_resume_eval            # table per layout + overall
  python -m evals.resume.run_resume_eval --gate     # exit 1 below the minimums
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

from app.resume.extract import extract_pdf
from app.resume.parser import parse
from app.resume.skills import SkillMatcher
from evals.resume.make_pdf import LAYOUTS

HERE = Path(__file__).parent
TODAY = date(2026, 12, 1)
CATALOGUE = [
    "React", "TypeScript", "Node.js", "PostgreSQL", "Prisma", "Next.js", "Redis", "Docker", "Python",
    "Figma", "GraphQL", "AWS", "Kubernetes", "MongoDB", "Vue.js", "Java", "Go", "SQL", "Express.js",
    "Spring Boot", "Kafka", "React Native", "Flutter", "Tailwind CSS", "Terraform", "CI/CD", "Linux",
    "Power BI", "Tableau", "Pandas", "Machine Learning", "UI/UX Design", "Adobe Illustrator", "Webflow",
    "Jest", "Playwright",
]
GATES = {"skills_precision": 0.95, "skills_recall": 0.95, "work_recall": 0.9, "work_title": 0.85,
         "work_dates": 0.9, "edu_recall": 0.85, "edu_degree": 0.85}


def _n(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _years(spec: dict) -> float:
    months = 0
    for j in spec["work"]:
        if re.search(r"intern", j["title"], re.I):
            continue
        y, m = map(int, j["start"].split("-"))
        ey, em = (TODAY.year, TODAY.month) if j["end"] is None else map(int, j["end"].split("-"))
        months += (ey * 12 + em) - (y * 12 + m) + 1
    return round(months / 12 * 2) / 2


def score(spec: dict, out: dict, layout: str = "") -> dict[str, list[float]]:
    m: dict[str, list[float]] = defaultdict(list)
    got = {s["name"] for s in out["skills"]}
    want = set(spec["expected_skills"])
    m["skills_precision"].append(len(got & want) / len(got) if got else 0.0)
    m["skills_recall"].append(len(got & want) / len(want))

    unmatched_work = list(out["work"])
    for j in spec["work"]:
        hit = next((w for w in unmatched_work if _n(w["company"]) and (
            _n(j["company"]) in _n(w["company"]) or _n(w["company"]) in _n(j["company"]))
            and w["startDate"][:4] == j["start"][:4]), None)
        m["work_recall"].append(1.0 if hit else 0.0)
        if not hit:
            continue
        unmatched_work.remove(hit)
        m["work_title"].append(1.0 if _n(hit["title"]) == _n(j["title"]) else 0.0)
        m["work_company"].append(1.0 if _n(hit["company"]) == _n(j["company"]) else 0.0)
        start_ok = hit["startDate"][:7] == j["start"]
        end_ok = (hit["isCurrent"] if j["end"] is None else (hit["endDate"] or "")[:7] == j["end"])
        m["work_dates"].append(1.0 if start_ok and end_ok else 0.0)
    m["work_precision"].append(1 - len(unmatched_work) / len(out["work"]) if out["work"] else 0.0)

    for e in spec["education"]:
        hit = next((x for x in out["education"] if x["endYear"] == e["end"] and _n(x["institution"])
                    and _n(e["institution"])[:12] in _n(x["institution"])), None)
        m["edu_recall"].append(1.0 if hit else 0.0)
        if hit:
            m["edu_degree"].append(1.0 if _n(hit["degree"]).startswith(_n(e["degree"])) else 0.0)
            if layout != "academic_table":   # that table has no field-of-study column
                m["edu_field"].append(1.0 if _n(hit["fieldOfStudy"]) == _n(e["field"]) else 0.0)
            m["edu_institution"].append(1.0 if _n(hit["institution"]).startswith(_n(e["institution"])) else 0.0)

    if out["totalExperienceYears"] is not None:
        m["years_abs_err"].append(abs(out["totalExperienceYears"] - _years(spec)))
    return m


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gate", action="store_true", help="exit 1 if overall metrics fall below GATES")
    ap.add_argument("-v", "--verbose", action="store_true", help="print every miss")
    args = ap.parse_args()

    specs = json.loads((HERE / "golden_resumes.json").read_text(encoding="utf-8"))["specs"]
    matcher = SkillMatcher([(n, n) for n in CATALOGUE])
    per_layout: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    overall: dict[str, list[float]] = defaultdict(list)
    for spec in specs:
        for layout, render in LAYOUTS.items():
            out = parse(extract_pdf(render(spec)), matcher, TODAY)
            res = score(spec, out, layout)
            for k, v in res.items():
                per_layout[layout][k] += v
                overall[k] += v
            if args.verbose and any(x < 1 for k, v in res.items() if k != "years_abs_err" for x in v):
                print(f"[{layout}/{spec['id']}] " + ", ".join(
                    f"{k}={sum(v)/len(v):.2f}" for k, v in res.items() if v and sum(v) / len(v) < 1 and k != "years_abs_err"))
                print("   work:", [(w["title"], w["company"], w["startDate"], w["endDate"]) for w in out["work"]])
                print("   edu:", [(e["degree"], e["fieldOfStudy"], e["institution"], e["endYear"]) for e in out["education"]])
                print("   skills:", sorted(s["name"] for s in out["skills"]))

    keys = ["skills_precision", "skills_recall", "work_recall", "work_precision", "work_title", "work_company",
            "work_dates", "edu_recall", "edu_degree", "edu_field", "edu_institution", "years_abs_err"]
    avg = lambda v: sum(v) / len(v) if v else float("nan")  # noqa: E731
    print(f"{'layout':<16}" + "".join(f"{k.replace('_', ' '):>11}"[:11] for k in keys))
    for layout, m in per_layout.items():
        print(f"{layout:<16}" + "".join(f"{avg(m[k]):>11.2f}" for k in keys))
    print(f"{'OVERALL':<16}" + "".join(f"{avg(overall[k]):>11.2f}" for k in keys))
    print(f"\n{len(specs)} résumés x {len(LAYOUTS)} layouts = {len(specs) * len(LAYOUTS)} documents")

    if args.gate:
        failed = {k: round(avg(overall[k]), 3) for k, g in GATES.items() if avg(overall[k]) < g}
        if failed:
            print("GATE FAILED:", failed)
            sys.exit(1)
        print("gate passed")


if __name__ == "__main__":
    main()
