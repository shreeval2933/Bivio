"""Split reading-ordered rows into résumé sections.

A row is a heading when its text (after dropping punctuation and a trailing
colon) is one of the known section names below. Exact-name matching is
deliberately strict: "Experience" on its own line is a heading, but a sentence
that merely contains the word is not. Inline headings ("Technical Skills:
Python, SQL") start the section and keep the rest of the line as content.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.resume.extract import Row

SECTION_NAMES: dict[str, list[str]] = {
    "summary": [
        "summary", "professional summary", "profile", "professional profile", "profile summary",
        "about", "about me", "objective", "career objective", "career summary", "overview",
        "executive summary",
    ],
    "experience": [
        "experience", "work experience", "professional experience", "employment",
        "employment history", "work history", "career history", "relevant experience",
        "internships", "internship", "internship experience", "experience and internships",
        "professional background", "industry experience",
    ],
    "education": [
        "education", "academic background", "academics", "academic qualifications",
        "educational qualifications", "educational background", "qualifications",
        "education and training", "academic details", "academic profile",
    ],
    "skills": [
        "skills", "technical skills", "key skills", "core skills", "core competencies",
        "competencies", "technologies", "tech stack", "tools", "skills and tools",
        "tools and technologies", "technical proficiency", "expertise", "areas of expertise",
        "skill set", "skillset", "technical expertise", "software", "programming skills",
    ],
    "projects": [
        "projects", "personal projects", "academic projects", "key projects", "selected projects",
        "project experience", "side projects", "notable projects",
    ],
    "certifications": [
        "certifications", "certification", "certificates", "courses", "courses and certifications",
        "certifications and courses", "licenses and certifications", "licenses",
        "training", "trainings", "professional development", "online courses",
    ],
    "languages": ["languages", "language", "spoken languages", "languages known"],
    "other": [
        "achievements", "awards", "honors", "honours", "awards and achievements", "accomplishments",
        "extracurricular", "extracurricular activities", "extra curricular activities",
        "positions of responsibility", "publications", "interests", "hobbies", "references",
        "volunteering", "volunteer experience", "leadership", "activities", "declaration",
        "personal details", "personal information", "contact", "contact information",
        "scholastic achievements", "relevant coursework", "coursework",
    ],
}


def _norm(text: str) -> str:
    t = text.lower().replace("&", " and ")
    t = re.sub(r"[^a-z ]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


_LOOKUP = {_norm(name): key for key, names in SECTION_NAMES.items() for name in names}


@dataclass
class Section:
    key: str                 # header | summary | experience | ... | other
    title: str
    rows: list[Row] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(r.text for r in self.rows)


def heading_key(row: Row) -> tuple[str, str] | None:
    """(section key, inline remainder) when the row is a section heading."""
    if len(row.cells) > 1 and len(row.cells[0]) <= 40:
        first = row.cells[0]
        rest = " | ".join(row.cells[1:])
    else:
        first, rest = row.text, ""
    key = _LOOKUP.get(_norm(first))
    if key and len(first.split()) <= 5:
        return key, rest
    m = re.match(r"^\s*([A-Za-z &/]{3,40}?)\s*[:\-–]\s+(.+)$", row.text)
    if m and _LOOKUP.get(_norm(m.group(1))):
        return _LOOKUP[_norm(m.group(1))], m.group(2)
    return None


def segment(rows: list[Row]) -> list[Section]:
    sections = [Section("header", "")]
    for row in rows:
        hit = heading_key(row)
        if hit:
            key, rest = hit
            current = sections[-1]
            # "Languages: Python, Go" inside a skills block is a skill line,
            # not the spoken-languages section; same for sub-labels in skills.
            if current.key == "skills" and rest and key in ("languages", "skills", "other"):
                current.rows.append(_with_text(row, rest))
                continue
            sections.append(Section(key, row.cells[0] if not rest else row.text.split(":")[0]))
            if rest:
                sections[-1].rows.append(_with_text(row, rest))
            continue
        sections[-1].rows.append(row)
    return [s for s in sections if s.rows or s.key != "header"]


def _with_text(row: Row, text: str) -> Row:
    return Row(cells=[text], size=row.size, bold=row.bold, page=row.page,
               column=row.column, x0=row.x0, y0=row.y0)


def first(sections: list[Section], key: str) -> list[Section]:
    return [s for s in sections if s.key == key]
