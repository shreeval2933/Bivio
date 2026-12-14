"""Build the text documents that get embedded and shown to the LLM.

Deliberately excluded: name, email, phone, photo, gender, age, and college
names (institution). Only job-relevant content goes in, and every document is
passed through PII redaction (résumé text is free-form and can contain
anything).
"""
from __future__ import annotations

import hashlib
import re

from app.ai.redaction import redact
from app.matching.models import Candidate, Job

_WS = re.compile(r"[ \t]+")


def _clean(parts: list[str | None]) -> str:
    lines = [_WS.sub(" ", p).strip() for p in parts if p and p.strip()]
    return "\n".join(lines)


def job_document(job: Job) -> str:
    must = [s.name for s in job.skills if s.mandatory]
    nice = [s.name for s in job.skills if not s.mandatory]
    level = job.experience_level or job.freelance_experience_level
    return redact(_clean([
        f"Role: {job.title}",
        f"Type: {'freelance project' if job.job_type == 'FREELANCE' else 'full-time job'}"
        + (f", level {level.lower()}" if level else ""),
        f"Required skills: {', '.join(must)}" if must else None,
        f"Preferred skills: {', '.join(nice)}" if nice else None,
        job.description,
        f"Responsibilities: {job.responsibilities}" if job.responsibilities else None,
        f"Deliverables: {'; '.join(job.deliverables)}" if job.deliverables else None,
    ]))


def candidate_document(c: Candidate, resume_max_chars: int = 6000) -> str:
    skills = ", ".join(
        f"{s.name}" + (f" ({s.years:g}y)" if s.years else "") for s in c.skills
    )
    work = [
        f"{w.title} at {w.company}" + (f": {w.description}" if w.description else "")
        for w in c.work
    ]
    parts: list[str | None] = [
        f"Headline: {c.headline}" if c.headline else None,
        f"Experience: {c.experience_years:g} years" if c.experience_years is not None else None,
        f"Skills: {skills}" if skills else None,
        c.summary,
        *work,
        # Degree and field only; the institution is left out on purpose.
        f"Education: {c.highest_education}" if c.highest_education else None,
    ]
    if c.portfolio:
        parts.append(c.portfolio.bio)
        parts.extend(
            f"Project: {p.title}" + (f" — {p.description}" if p.description else "")
            for p in c.portfolio.projects
        )
    if c.resume_text:
        parts.append(c.resume_text[:resume_max_chars])
    return redact(_clean(parts))


def content_hash(model: str, text: str) -> str:
    return hashlib.sha256(f"{model}\n{text}".encode("utf-8")).hexdigest()


def mentions(text: str, term: str) -> bool:
    """Whole-word, case-insensitive mention (handles names like 'C++', 'Node.js')."""
    if not term or not text:
        return False
    return re.search(rf"(?<![\w+#.]){re.escape(term)}(?![\w+#])", text, re.I) is not None
