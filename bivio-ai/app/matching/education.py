"""Map free-text degrees ("B.Tech, Computer Science", "M.Sc. Statistics") to an
ordinal level comparable with the job's minEducationLevel enum."""
from __future__ import annotations

import re

LEVELS = {"ANY": 0, "BACHELORS": 1, "MASTERS": 2, "PHD": 3}

# Ordered from highest to lowest so "PhD after M.Tech" resolves to PHD.
_PATTERNS: list[tuple[int, re.Pattern[str]]] = [
    (3, re.compile(r"\b(ph\.?\s?d|doctor(ate)?|d\.?\s?phil)\b", re.I)),
    (2, re.compile(
        r"\b(m\.?\s?(tech|sc|e|s|a|des|com|phil|ba|ca)|mba|mca|pgdm|pgd|master'?s?|post\s?graduate|"
        r"llm)\b", re.I)),
    (1, re.compile(
        r"\b(b\.?\s?(tech|sc|e|s|a|des|com|ba|ca|arch|pharm)|bca|bba|llb|bachelor'?s?|graduate|"
        r"undergraduate)\b", re.I)),
]


def parse_level(text: str | None) -> int | None:
    """Return 1 (bachelors), 2 (masters), 3 (PhD), or None when unrecognised."""
    if not text:
        return None
    for level, pattern in _PATTERNS:
        if pattern.search(text):
            return level
    return None


def candidate_level(highest: str | None, degrees: list[str]) -> int | None:
    found = [lvl for lvl in (parse_level(t) for t in [highest, *degrees]) if lvl is not None]
    return max(found) if found else None


def required_level(enum_value: str | None) -> int:
    return LEVELS.get((enum_value or "ANY").upper(), 0)
