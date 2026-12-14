"""Résumé -> structured draft. Rules only, no LLM (a design decision: the output
must be deterministic, explainable field by field, free to run, and the
candidate's document never leaves our infrastructure)."""
from __future__ import annotations

import re
from datetime import date

from app.resume import entries as E
from app.resume.dates import total_years
from app.resume.extract import Extracted
from app.resume.sections import segment
from app.resume.skills import SkillMatcher, unmatched_skill_phrases

PARSER_VERSION = "rules-v1"


def parse(extracted: Extracted, matcher: SkillMatcher, today: date | None = None) -> dict:
    today = today or date.today()
    sections = segment(extracted.rows)
    by_key: dict[str, list] = {}
    for s in sections:
        by_key.setdefault(s.key, []).extend(s.rows)

    def text_of(key: str) -> str:
        return "\n".join(r.text for r in by_key.get(key, []))

    warnings = list(extracted.warnings)
    found_keys = sorted({s.key for s in sections} - {"header"})
    if not {"experience", "education", "skills"} & set(found_keys):
        warnings.append("No standard section headings found; results may be incomplete")

    # Work: a résumé without an Experience heading can still list jobs in
    # "projects" or "other"; only the experience section is trusted for jobs.
    work = E.parse_work(by_key.get("experience", []), today)
    education = E.parse_education(by_key.get("education", []), today)
    certifications = E.parse_certifications(by_key.get("certifications", []), today)
    languages = E.parse_languages(text_of("languages"))

    skill_sources = [(s.key, s.text) for s in sections if s.key in ("skills", "experience", "projects",
                                                                     "summary", "certifications", "header")]
    # Programming "languages" listed in a languages section are skills too.
    skill_sources.append(("skills", text_of("languages")))
    hits = matcher.find(skill_sources)
    skills = sorted((h.to_dict() for h in hits.values()), key=lambda d: (-d["confidence"], -d["count"], d["name"]))
    unmatched = unmatched_skill_phrases(text_of("skills"), {h.name for h in hits.values()})

    years = total_years(E.work_ranges(work), today) if work else None
    header_rows = by_key.get("header", [])
    head = E.headline(header_rows)
    summary = re.sub(r"\s+", " ", text_of("summary")).strip()[:2000] or _header_paragraph(header_rows, head)

    return {
        "parserVersion": PARSER_VERSION,
        "stats": {
            "pages": extracted.pages, "twoColumnPages": extracted.two_column_pages,
            "rows": len(extracted.rows), "chars": len(extracted.text), "sections": found_keys,
        },
        "warnings": warnings,
        "headline": head,
        "summary": summary,
        "totalExperienceYears": years,
        "highestEducation": E.highest_education(education),
        "links": E.links(extracted.text),
        "skills": skills,
        "unmatchedSkills": unmatched,
        "work": work,
        "education": education,
        "certifications": certifications,
        "languages": languages,
    }


def _header_paragraph(header_rows, headline: str | None) -> str | None:
    """No 'Summary' heading: a prose paragraph under the name is the summary."""
    skip = re.sub(r"\W", "", headline or "").lower()
    prose = [r.text for r in header_rows[1:]
             if len(r.text.split()) >= 8 and "@" not in r.text
             and (not skip or re.sub(r"\W", "", r.text).lower() != skip)]
    text = re.sub(r"\s+", " ", " ".join(prose)).strip()
    return text[:2000] if len(text.split()) >= 15 else None
