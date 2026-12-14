"""Strip personal identifiers before text leaves the database for a model.

Matching never needs to know how to contact someone or their government IDs,
so these are replaced with placeholders. Names, gender, age and photos are
already excluded upstream: the text builders never include those fields.
"""
from __future__ import annotations

import re

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_LINKEDIN = re.compile(r"https?://(www\.)?linkedin\.com/\S+", re.I)
_AADHAAR = re.compile(r"(?<!\d)\d{4}[\s-]\d{4}[\s-]\d{4}(?!\d)|(?<!\d)\d{12}(?!\d)")
_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
# Broad candidate for a phone number; accepted only if it has 10-13 digits, so
# year ranges ("2019-2022"), amounts and counts are left alone.
_PHONE_CANDIDATE = re.compile(r"(?<![\w+])\+?\d[\d\s().-]{7,18}\d(?!\w)")


def _phone(match: re.Match[str]) -> str:
    digits = sum(ch.isdigit() for ch in match.group(0))
    return "[phone]" if 10 <= digits <= 13 else match.group(0)


def redact(text: str | None) -> str:
    if not text:
        return ""
    out = _EMAIL.sub("[email]", text)
    out = _LINKEDIN.sub("[profile-link]", out)
    out = _AADHAAR.sub("[id-number]", out)
    out = _PAN.sub("[id-number]", out)
    out = _PHONE_CANDIDATE.sub(_phone, out)
    return out
