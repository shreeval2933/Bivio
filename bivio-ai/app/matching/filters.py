"""Stage 1 — hard filters. Cheap, deterministic, and easy to explain.

Only requirements the recruiter explicitly set as hard constraints are applied
here. Anything that is a matter of degree (location, seniority above the
range, notice period) is scored, not filtered, so a strong candidate is never
silently dropped for a soft preference.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.matching.models import Candidate, Job
from app.matching.text import mentions

# How far below the job's minimum experience a candidate may be before they are
# excluded. Being a year short is common and worth a recruiter's look.
EXPERIENCE_TOLERANCE_YEARS = 2.0


@dataclass
class FilterResult:
    eligible: bool
    reasons: list[str] = field(default_factory=list)


def candidate_text_for_skills(c: Candidate) -> str:
    parts = [c.headline, c.summary, c.resume_text, *(f"{w.title} {w.description or ''}" for w in c.work)]
    if c.portfolio:
        parts += [c.portfolio.bio, *(f"{p.title} {p.description or ''}" for p in c.portfolio.projects)]
    return "\n".join(p for p in parts if p)


def has_skill(job_skill_id: str, job_skill_name: str, c: Candidate, text: str) -> bool:
    """Listed on the profile, or clearly mentioned in their experience/résumé."""
    return job_skill_id in c.skill_ids() or mentions(text, job_skill_name)


def check(job: Job, c: Candidate) -> FilterResult:
    reasons: list[str] = []

    if job.job_type == "FULL_TIME" and not c.open_to_full_time:
        reasons.append("not open to full-time roles")
    if job.job_type == "FREELANCE":
        if not (c.open_to_freelance or c.portfolio):
            reasons.append("not open to freelance work")
        elif c.portfolio and not c.portfolio.is_available:
            reasons.append("marked unavailable for freelance work")

    mandatory = [s for s in job.skills if s.mandatory]
    if mandatory:
        text = candidate_text_for_skills(c)
        missing = [s.name for s in mandatory if not has_skill(s.skill_id, s.name, c, text)]
        if missing:
            reasons.append(f"missing required skill(s): {', '.join(missing)}")

    if (
        job.job_type == "FULL_TIME"
        and job.min_experience_years is not None
        and c.experience_years is not None
        and c.experience_years < job.min_experience_years - EXPERIENCE_TOLERANCE_YEARS
    ):
        reasons.append(
            f"{c.experience_years:g} year{'' if c.experience_years == 1 else 's'} of experience vs. {job.min_experience_years:g}+ required"
        )

    return FilterResult(eligible=not reasons, reasons=reasons)
