"""Rule-based extraction of work, education, certifications and languages.

Every entry carries `confidence` (0..1) and `missing` (fields the candidate
must fill before it can be saved). The output is a draft for human review,
never written to the profile directly.
"""
from __future__ import annotations

import re
from datetime import date

from app.resume.dates import DateRange, Point, find_points, find_ranges, strip_dates
from app.resume.extract import BULLET_CHARS, Row

# ── work experience ────────────────────────────────────────────────────────
TITLE_WORDS = re.compile(
    r"\b(engineer|developer|programmer|architect|analyst|scientist|designer|manager|lead|"
    r"intern|internship|trainee|consultant|specialist|associate|officer|director|head|"
    r"executive|administrator|coordinator|tester|qa|sde|sre|devops|founder|co-?founder|"
    r"president|vp|representative|researcher|assistant|teacher|lecturer|professor|"
    r"accountant|writer|editor|owner|freelancer|freelance|technician|strategist|"
    r"principal|staff|member of technical staff|mts|product owner|scrum master|"
    r"advisor|partner|supervisor|operator|marketer|recruiter|cto|ceo|coo|cfo)\b",
    re.I,
)
_SPLIT_AT = re.compile(r"\s+(?:at|@)\s+", re.I)
_SPLIT_SEP = re.compile(r"\s+(?:\||—|–|-)\s+|\s*\|\s*")


def _is_bullet(text: str) -> bool:
    return text[:1] in BULLET_CHARS


def _clean_bullet(text: str) -> str:
    return text.lstrip(BULLET_CHARS + " ").strip()


_CONNECTOR_END = re.compile(r"(?:\b(?:and|of|in|for|the|to|with|on)|[&(,/\-–])\s*$", re.I)


def merge_wrapped(texts: list[str]) -> list[str]:
    """Re-join lines a narrow column wrapped: 'Bachelor Degree in Advertising and'
    + 'Marketing'. A date range on the first line is moved to the end so it
    stays attached to the merged text."""
    out: list[str] = []
    for t in texts:
        if out and not _is_bullet(t):
            prev = out[-1]
            dated = find_ranges_or_points(prev)
            # Remove the dates but keep trailing "(" or "," that signal a wrap.
            body = prev
            for m in reversed(dated):
                body = body[:m.start()] + " " + body[m.end():]
            body = re.sub(r"\s*\|\s*", " ", body)
            body = re.sub(r"\s{2,}", " ", body).strip()
            starts_cont = t[:1].islower() or t[:1] in "()"
            # An inline date ("Osmania University, 2012 - 2015") owns the comma
            # before it; only a date in its own column leaves wrap punctuation.
            inline_date = bool(dated) and not re.search(r"\|\s*$", prev[:dated[0].start()])
            check = re.sub(r"[\s,;:\-–(]+$", "", body) if inline_date else body
            if check and (_CONNECTOR_END.search(check) or starts_cont):
                dates = " ".join(m.group(0) for m in dated)
                merged = re.sub(r"\(\s+", "(", f"{body} {t.strip()}")
                out[-1] = merged + (f" | {dates}" if dates else "")
                continue
        out.append(t)
    return out


def find_ranges_or_points(text: str):
    from app.resume.dates import POINT_RE, RANGE_RE
    ranges = list(RANGE_RE.finditer(text))
    return ranges if ranges else list(POINT_RE.finditer(text))


def _strip_location(company: str) -> str:
    """'Inash Oil & Petroleum, Dallas, TX' -> 'Inash Oil & Petroleum'."""
    parts = [p.strip() for p in company.split(",")]
    if len(parts) > 1 and all(len(p.split()) <= 3 for p in parts[1:]):
        return parts[0]
    return company.strip()


def _title_company(header_lines: list[str]) -> tuple[str | None, str | None, float]:
    """Split the header text of an entry into (title, company, confidence)."""
    parts: list[str] = []
    for line in header_lines:
        line = strip_dates(line)
        if not line:
            continue
        m = _SPLIT_AT.split(line, maxsplit=1)
        if len(m) == 2:
            return m[0].strip(" ,|"), _strip_location(m[1]), 0.9
        pieces = [p for p in _SPLIT_SEP.split(line) if p.strip()]
        if len(pieces) == 1 and "," in line and len(header_lines) == 1:
            first, rest = line.split(",", 1)
            pieces = [first, rest]
        parts += [p.strip(" ,|()") for p in pieces if p.strip(" ,|()")]

    parts = parts[:3]
    if not parts:
        return None, None, 0.0
    titled = [p for p in parts if TITLE_WORDS.search(p)]
    if titled:
        title = titled[0]
        others = [p for p in parts if p is not title]
        company = _strip_location(others[0]) if others else None
        return title, company, 0.85 if company else 0.6
    if len(parts) >= 2:
        return parts[0], _strip_location(parts[1]), 0.5
    return parts[0], None, 0.35


def _employment_type(text: str) -> str:
    t = text.lower()
    if re.search(r"\bintern(ship)?\b|\btrainee\b", t):
        return "INTERNSHIP"
    if re.search(r"\bfreelanc(e|er|ing)\b|\bself[- ]employed\b", t):
        return "FREELANCE"
    if re.search(r"\bcontract(or|ual)?\b", t):
        return "CONTRACT"
    return "FULL_TIME"


def _short_line(text: str) -> bool:
    return len(text.split()) <= 8 and not _is_bullet(text) and not text.rstrip().endswith(".")


def parse_work(rows: list[Row], today: date) -> list[dict]:
    texts = [r.text for r in rows]
    anchors = [(i, find_ranges(t, today)) for i, t in enumerate(texts)]
    anchors = [(i, rs[0]) for i, rs in anchors if rs]
    entries: list[dict] = []
    for n, (i, rng) in enumerate(anchors):
        next_anchor = anchors[n + 1][0] if n + 1 < len(anchors) else len(texts)
        own = strip_dates(texts[i])
        header = [own] if own else []
        consumed_before = 0
        if not own:
            # Dates on their own row: the title/company are the rows just above.
            prev_end = anchors[n - 1][0] + 1 if n else 0
            for j in range(i - 1, max(prev_end, i - 2) - 1, -1):
                if _short_line(texts[j]):
                    header.insert(0, texts[j])
                    consumed_before += 1
                else:
                    break
        body_start = i + 1
        # One short line straight after the header is usually the company/title.
        title_guess = _title_company(header)
        if (title_guess[1] is None or not title_guess[0]) and body_start < next_anchor \
                and _short_line(texts[body_start]):
            header.append(texts[body_start])
            body_start += 1
        title, company, conf = _title_company(header)

        # If the next entry pulled its header from rows above its dates, those
        # rows are not part of this entry's description.
        body_end = next_anchor
        if n + 1 < len(anchors) and not strip_dates(texts[next_anchor]):
            k = next_anchor - 1
            while k >= body_start and k >= next_anchor - 2 and _short_line(texts[k]):
                k -= 1
            body_end = k + 1
        while body_start < body_end and "," in texts[body_start] and _short_line(texts[body_start]) \
                and len(texts[body_start].split()) <= 6:
            body_start += 1   # wrapped company / location line, not description
        description = _join_description(texts[body_start:body_end])

        missing = [f for f, v in (("title", title), ("company", company)) if not v]
        if rng.start.month is None:
            conf -= 0.1
        entries.append({
            "title": (title or "")[:200] or None,
            "company": (company or "")[:200] or None,
            "employmentType": _employment_type(" ".join(header) + " " + (title or "")),
            "startDate": rng.start.iso(),
            "endDate": None if rng.current or rng.end is None else rng.end.iso(),
            "isCurrent": rng.current,
            "datePrecision": rng.precision,
            "description": description or None,
            "confidence": round(max(0.1, min(conf, 0.95)), 2),
            "missing": missing,
        })
    return entries


def _join_description(lines: list[str], limit: int = 1000) -> str:
    out: list[str] = []
    for line in lines:
        if _is_bullet(line) or not out:
            out.append(_clean_bullet(line))
        else:
            out[-1] = f"{out[-1]} {line.strip()}"   # wrapped continuation line
    text = "\n".join(f"• {l}" for l in out if l) if len(out) > 1 else (out[0] if out else "")
    return text[:limit].rstrip()


def work_ranges(entries: list[dict]) -> list[DateRange]:
    """Date ranges of non-internship roles, for total-experience years."""
    out = []
    for e in entries:
        if e["employmentType"] == "INTERNSHIP":
            continue
        s = _point(e["startDate"], e["datePrecision"])
        end = _point(e["endDate"], e["datePrecision"]) if e["endDate"] else None
        out.append(DateRange(s, end, e["isCurrent"], (0, 0)))
    return out


def _point(iso: str, precision: str) -> Point:
    y, m, _ = iso.split("-")
    return Point(int(y), int(m) if precision == "month" else None)


# ── education ──────────────────────────────────────────────────────────────
DEGREES: list[tuple[re.Pattern, str, int]] = [   # pattern, canonical label, typical years
    (re.compile(r"\b(ph\.?\s?d\.?|doctor(?:ate)?\s+of\s+philosophy)", re.I), "PhD", 5),
    (re.compile(r"\b(?:p\.?\s?g\.?|post\s*-?\s*graduat(?:e|ion))(?:\s+degree)?\b(?!\s*diploma)", re.I), "Master's", 2),
    (re.compile(r"\b(m\.?\s?tech|m\.?\s?e\.|m\.?\s?sc\.?|m\.?\s?s\.(?=\s)|mba|m\.?\s?com|mca|m\.?\s?des|m\.?\s?arch|m\.?\s?pharm|llm|m\.?\s?a\.(?=\s)|"
                r"master'?s?(?:\s+degree)?(?:\s+of\s+[a-z]+(?:\s+[a-z]+)?)?)(?![a-z])", re.I), "Master's", 2),
    (re.compile(r"\b(b\.?\s?tech|b\.?\s?e\.|b\.?\s?sc\.?|bca|bba|b\.?\s?com|b\.?\s?des|b\.?\s?arch|b\.?\s?pharm|llb|mbbs|b\.?\s?a\.(?=\s)|b\.?\s?s\.(?=\s)|"
                r"bachelor'?s?(?:\s+degree)?(?:\s+of\s+[a-z]+(?:\s+[a-z]+)?)?)(?![a-z])", re.I), "Bachelor's", 4),
    (re.compile(r"\b(?:u\.?\s?g\.?|under\s*-?\s*graduat(?:e|ion))(?:\s+degree)?\b", re.I), "Bachelor's", 4),
    (re.compile(r"\b((?:advanced\s+|post\s*graduate\s+)?diploma|associate'?s?\s+degree)\b", re.I), "Diploma", 2),
    (re.compile(r"\b(hsc|ssc|class\s*(?:xii|x|12(?:th)?|10(?:th)?)|higher\s+secondary|senior\s+secondary|"
                r"secondary\s+school|intermediate|matriculation)\b", re.I), "School", 1),
]
INSTITUTION = re.compile(
    r"\b(universit(y|ies)|institute|college|school|academy|polytechnic|vidyalaya|"
    r"iit|nit|iiit|iim|bits|vit|nmims|iisc)\b", re.I)
GRADE = re.compile(
    r"(?:\b(?:c?gpa|cpi|sgpa|grade)\s*[:\-]?\s*(\d{1,2}(?:\.\d{1,2})?)\s*(?:/\s*(\d{1,2}(?:\.\d{1,2})?))?)"
    r"|(\b\d{2}(?:\.\d{1,2})?\s*%)", re.I)


def _degree(text: str) -> tuple[str, str, int, int] | None:
    """(degree text, label, typical years, match end)"""
    for pattern, label, years in DEGREES:
        m = pattern.search(text)
        if m:
            return m.group(0).strip(), label, years, m.end()
    return None


def _field_of_study(text: str, degree_end: int) -> str | None:
    tail = text[degree_end:]
    tail = re.sub(r"^\s*(?:degree)?\s*(?:in|of|[-–—:,(])?\s*", "", tail, flags=re.I)
    tail = strip_dates(tail)
    for stop in (",", "|", "(", " from ", " at ", " - ", " – "):
        idx = tail.lower().find(stop)
        if idx > 0:
            tail = tail[:idx]
    tail = _balance(GRADE.sub("", tail).strip(" .,-–"))
    if not tail or INSTITUTION.search(tail) or len(tail.split()) > 8 or not re.search(r"[A-Za-z]", tail):
        return None
    return tail


def _institution(text: str) -> str | None:
    segments = [s.strip() for s in re.split(r",|\||–|—| - ", strip_dates(text)) if s.strip()]
    for k, seg in enumerate(segments):
        if INSTITUTION.search(seg):
            name = _balance(GRADE.sub("", seg).strip(" ."))
            if k + 1 < len(segments):
                nxt = segments[k + 1]
                if len(nxt.split()) <= 2 and not re.search(r"\d", nxt) and not INSTITUTION.search(nxt) \
                        and not _degree(nxt) and not GRADE.search(nxt):
                    name = f"{name}, {nxt.strip(' .()')}"
            return name[:200]
    return None


def _balance(text: str) -> str:
    if text.count("(") > text.count(")"):
        text += ")"
    elif text.count(")") > text.count("(") and text.endswith(")"):
        text = text[:-1]
    return text.strip()


# Education tables: "Degree | Institution | CGPA | Year" header, one row per entry.
_COLUMN_ROLES = [
    ("grade", re.compile(r"cgpa|gpa|cpi|percent|grade|marks|score|%", re.I)),
    ("year", re.compile(r"year|duration|period|session|passing|batch", re.I)),
    ("field", re.compile(r"branch|speciali[sz]ation|stream|discipline|major|field", re.I)),
    ("institution", re.compile(r"institut|college|universit|school|board", re.I)),
    ("degree", re.compile(r"degree|qualification|course|program|certificate|exam|class|standard", re.I)),
]


def _table_roles(cells: list[str]) -> dict[int, str] | None:
    if len(cells) < 3:
        return None
    roles: dict[int, str] = {}
    for i, cell in enumerate(cells):
        if re.search(r"\d", cell) or len(cell.split()) > 4:
            return None            # a data row, not a header
        for role, pattern in _COLUMN_ROLES:
            if pattern.search(cell) and role not in roles.values():
                roles[i] = role
                break
    return roles if {"degree", "institution"} <= set(roles.values()) or len(roles) >= 3 else None


def _education_from_table(rows: list[Row], today: date) -> list[dict] | None:
    for h, row in enumerate(rows):
        roles = _table_roles(row.cells)
        if not roles:
            continue
        entries = []
        for r in rows[h + 1:]:
            if len(r.cells) < 3:
                continue
            cell = {role: r.cells[i].strip(" •") for i, role in roles.items() if i < len(r.cells)}
            deg = _degree(cell.get("degree", ""))
            degree_text = cell.get("degree") or None
            field = cell.get("field") or (_field_of_study(cell["degree"], deg[3]) if deg else None)
            year_text = cell.get("year", "")
            ranges = find_ranges(year_text, today)
            estimated: list[str] = []
            if ranges:
                start_year = ranges[0].start.year
                end_year = ranges[0].end.year if ranges[0].end else None
                if ranges[0].current:
                    end_year = start_year + (deg[2] if deg else 2)
                    estimated.append("endYear")
            else:
                years = sorted({p.year for p, _ in find_points(year_text)})
                end_year = years[-1] if years else None
                start_year = (end_year - (deg[2] if deg else 4)) if end_year else None
                if end_year:
                    estimated.append("startYear")
            institution = cell.get("institution") or None
            missing = [k for k, v in (("institution", institution), ("degree", degree_text),
                                      ("fieldOfStudy", field), ("endYear", end_year)) if not v]
            entries.append({
                "institution": institution[:200] if institution else None,
                "degree": degree_text[:200] if degree_text else None,
                "degreeLevel": deg[1] if deg else None,
                "fieldOfStudy": field, "startYear": start_year, "endYear": end_year,
                "grade": cell.get("grade") or None, "estimated": estimated,
                "confidence": round(0.9 - 0.1 * len(missing) - 0.05 * len(estimated), 2),
                "missing": missing,
            })
        return entries
    return None


def parse_education(rows: list[Row], today: date) -> list[dict]:
    table = _education_from_table(rows, today)
    if table is not None:
        return table
    # Group rows: a row with a degree starts an entry; so does an institution
    # row when the open entry already has an institution.
    groups: list[list[str]] = []
    for t in merge_wrapped([r.text for r in rows]):
        starts = _degree(t) is not None or (
            INSTITUTION.search(t) and groups and any(INSTITUTION.search(x) for x in groups[-1]))
        if starts or not groups:
            groups.append([t])
        elif len(groups[-1]) < 4:
            groups[-1].append(t)

    entries = []
    for g in groups:
        text = " , ".join(g)
        deg = _degree(text)
        if not deg and not INSTITUTION.search(text):
            continue
        degree_text, label, typical, end = deg if deg else (None, None, 4, 0)
        field = _field_of_study(text, end) if deg else None
        institution = _institution(text)
        ranges = find_ranges(text, today)
        estimated: list[str] = []
        if ranges:
            start_year = ranges[0].start.year
            end_year = ranges[0].end.year if ranges[0].end else today.year + 1
            if ranges[0].current:
                estimated.append("endYear")
        else:
            years = sorted({p.year for p, _ in find_points(text) if 1950 <= p.year <= today.year + 6})
            if years:
                end_year = years[-1]
                start_year = years[0] if len(years) > 1 else end_year - typical
                if len(years) == 1:
                    estimated.append("startYear")
            else:
                start_year = end_year = None
        grade = None
        gm = GRADE.search(text)
        if gm:
            grade = gm.group(3).replace(" ", "") if gm.group(3) else (
                f"{gm.group(1)}/{gm.group(2)}" if gm.group(2) else gm.group(1))
        missing = [k for k, v in (("institution", institution), ("degree", degree_text),
                                  ("fieldOfStudy", field), ("endYear", end_year)) if not v]
        conf = 0.3 + 0.25 * bool(institution) + 0.25 * bool(degree_text) + 0.1 * bool(field) \
            + 0.1 * bool(ranges or end_year) - 0.05 * len(estimated)
        entries.append({
            "institution": institution, "degree": degree_text, "degreeLevel": label,
            "fieldOfStudy": field, "startYear": start_year, "endYear": end_year, "grade": grade,
            "estimated": estimated, "confidence": round(min(conf, 0.95), 2), "missing": missing,
        })
    return entries


def highest_education(entries: list[dict]) -> str | None:
    order = ["School", "Diploma", "Bachelor's", "Master's", "PhD"]
    levels = [e["degreeLevel"] for e in entries if e.get("degreeLevel") in order]
    return max(levels, key=order.index) if levels else None


# ── certifications ─────────────────────────────────────────────────────────
def parse_certifications(rows: list[Row], today: date) -> list[dict]:
    texts = merge_wrapped([r.text for r in rows])
    has_bullets = any(_is_bullet(t) for t in texts)
    items: list[str] = []
    for t in texts:
        dated = bool(find_points(t))
        new = _is_bullet(t) if has_bullets else (dated or not items or bool(find_points(items[-1])))
        if new or not items:
            items.append(_clean_bullet(t))
        else:
            items[-1] = f"{items[-1]} {t.strip()}"
    out = []
    for item in items[:20]:
        points = [p for p, _ in find_points(item) if p.year <= today.year + 1]
        body = strip_dates(item).replace("( ", "(").strip(" |,-–")
        body = re.sub(r"\(\s*\)", "", body)
        name, org = body, None
        m = re.split(r"\s+(?:by|from|issued by)\s+|\s*[|–—]\s*|\s+-\s+|,\s*", body, maxsplit=1, flags=re.I)
        if len(m) == 2 and m[1].strip():
            name, org = m[0].strip(), re.split(r",", m[1])[0].strip()
        if not name or len(name) < 3:
            continue
        issue = points[0] if points else None
        missing = [k for k, v in (("issuingOrg", org), ("issueDate", issue)) if not v]
        out.append({
            "name": name[:200], "issuingOrg": org[:200] if org else None,
            "issueDate": issue.iso() if issue else None,
            "confidence": round(0.4 + 0.3 * bool(org) + 0.2 * bool(issue), 2), "missing": missing,
        })
    return out


# ── languages ──────────────────────────────────────────────────────────────
SPOKEN = [
    "English", "Hindi", "Bengali", "Marathi", "Telugu", "Tamil", "Gujarati", "Urdu", "Kannada",
    "Odia", "Malayalam", "Punjabi", "Assamese", "Sanskrit", "Konkani", "Sindhi", "Nepali",
    "Spanish", "French", "German", "Italian", "Portuguese", "Dutch", "Russian", "Arabic",
    "Mandarin", "Chinese", "Cantonese", "Japanese", "Korean", "Turkish", "Persian", "Polish",
    "Swedish", "Greek", "Hebrew", "Thai", "Vietnamese", "Indonesian", "Malay", "Swahili",
]
FLUENCY = [
    (re.compile(r"native|mother\s*tongue|first language", re.I), "NATIVE"),
    (re.compile(r"fluent|proficient|professional|full working|advanced|\b[cC][12]\b", re.I), "FLUENT"),
    (re.compile(r"conversational|intermediate|working|\b[bB][12]\b", re.I), "CONVERSATIONAL"),
    (re.compile(r"basic|beginner|elementary|limited|\b[aA][12]\b", re.I), "BASIC"),
]


def parse_languages(text: str) -> list[dict]:
    out = []
    for lang in SPOKEN:
        m = re.search(rf"\b{lang}\b", text, re.I)
        if not m:
            continue
        # only this item's own words: stop at the next list separator
        window = re.split(r"[,;|•·\n]", text[m.end(): m.end() + 40])[0]
        fluency = next((f for p, f in FLUENCY if p.search(window)), None)
        out.append({"language": lang, "fluency": fluency, "missing": [] if fluency else ["fluency"],
                    "confidence": 0.9 if fluency else 0.7})
    return out


# ── header: headline and links ─────────────────────────────────────────────
# Needs a scheme, "www." or a known profile host: bare "Node.js" is not a URL.
URL = re.compile(
    r"(?:https?://|www\.)[^\s,|)]+"
    r"|\b(?:linkedin\.com|github\.com|gitlab\.com|behance\.net|dribbble\.com|medium\.com|"
    r"kaggle\.com|leetcode\.com|bitbucket\.org)/[^\s,|)]+", re.I)


def links(text: str) -> dict:
    found = {"linkedin": None, "github": None, "portfolio": None}
    for m in URL.finditer(text):
        url = m.group(0).rstrip(".,)")
        low = url.lower()
        if "@" in text[max(0, m.start() - 1): m.start()]:
            continue   # the domain part of an email address
        if "linkedin.com/" in low and not found["linkedin"]:
            found["linkedin"] = _https(url)
        elif "github.com/" in low and not found["github"]:
            found["github"] = _https(url)
        elif not found["portfolio"] and "/" in low.split("//")[-1] and not low.endswith((".pdf", ".png", ".jpg")):
            found["portfolio"] = _https(url)
    return found


def _https(url: str) -> str:
    return url if url.lower().startswith("http") else f"https://{url}"


def headline(header_rows: list[Row]) -> str | None:
    """A short role line under the name ('Senior Backend Engineer · Node.js')."""
    for r in header_rows[1:5]:
        t = r.text
        if "@" in t or re.search(r"\d{5,}|\+\d", t.replace(" ", "")) or URL.search(t):
            continue
        if TITLE_WORDS.search(t) and 2 <= len(t.split()) <= 16:
            return re.sub(r"\s*\|\s*", " · ", t)[:160]
    return None
