"""Date points and ranges as résumés write them.

Handles "Jan 2020", "January 2020", "Jan '20", "01/2020", "2020", ranges joined
by -, –, —, "to", "till", and open ends ("Present", "Current", "Till date").
Also the Indian academic style "2019-23" / "2019–2023".
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7,
    "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
)
_YEAR = r"(?:19[5-9]\d|20\d\d)"
_POINT = (
    rf"(?:{_MONTH}\s*,?\s*{_YEAR}"                 # Jan 2020, January, 2020
    rf"|{_MONTH}\s*['’]\s*\d\d(?!\d)"              # Jan '20
    rf"|(?:0?[1-9]|1[0-2])\s*[/.]\s*{_YEAR}"       # 01/2020, 1.2020
    rf"|{_YEAR})"
)
_PRESENT = r"(?:present|current(?:ly)?|now|till\s+(?:date|now)|to\s+date|ongoing|today)"
# "·" appears when a PDF maps its dash glyph oddly; between two dates it can
# only mean a range.
_SEP = r"\s*(?:-|–|—|−|~|·|\bto\b|\btill\b|\buntil\b)\s*"

RANGE_RE = re.compile(
    rf"(?<![\w/])(?P<start>{_POINT}){_SEP}(?P<end>{_POINT}|{_PRESENT})(?![\w/])", re.I
)
SHORT_RANGE_RE = re.compile(rf"(?<![\w/])(?P<start>{_YEAR})\s*[-–—·]\s*(?P<end>\d\d)(?![\w/])")
POINT_RE = re.compile(rf"(?<![\w/]){_POINT}(?![\w/])", re.I)
PRESENT_RE = re.compile(_PRESENT, re.I)


@dataclass(frozen=True)
class Point:
    year: int
    month: int | None  # None = year-only precision

    def as_month_index(self, *, end: bool = False) -> int:
        month = self.month or (12 if end else 1)
        return self.year * 12 + (month - 1)

    def iso(self) -> str:
        return f"{self.year:04d}-{(self.month or 1):02d}-01"


@dataclass(frozen=True)
class DateRange:
    start: Point
    end: Point | None        # None when current
    current: bool
    span: tuple[int, int]    # character span in the source text

    @property
    def precision(self) -> str:
        return "month" if self.start.month else "year"


def parse_point(text: str) -> Point | None:
    t = text.strip().lower().replace(",", " ")
    m = re.fullmatch(rf"({_MONTH})\s*['’]\s*(\d\d)", t, re.I)
    if m:
        yy = int(m.group(2))
        return Point(2000 + yy if yy < 70 else 1900 + yy, _month(m.group(1)))
    m = re.fullmatch(rf"({_MONTH})\s*({_YEAR})", t, re.I)
    if m:
        return Point(int(m.group(2)), _month(m.group(1)))
    m = re.fullmatch(rf"(0?[1-9]|1[0-2])\s*[/.]\s*({_YEAR})", t)
    if m:
        return Point(int(m.group(2)), int(m.group(1)))
    m = re.fullmatch(_YEAR, t)
    if m:
        return Point(int(t), None)
    return None


def _month(token: str) -> int:
    key = token.lower().rstrip(".")
    return MONTHS.get(key[:4]) or MONTHS[key[:3]]


def _plausible(start: Point, end: Point | None, today: date) -> bool:
    if not (1950 <= start.year <= today.year + 6):
        return False
    if end is None:
        return True
    return end.as_month_index(end=True) >= start.as_month_index() and end.year <= today.year + 6


def find_ranges(text: str, today: date | None = None) -> list[DateRange]:
    today = today or date.today()
    out: list[DateRange] = []
    taken: list[tuple[int, int]] = []
    for m in RANGE_RE.finditer(text):
        start = parse_point(m.group("start"))
        end_raw = m.group("end")
        current = PRESENT_RE.fullmatch(end_raw.strip()) is not None
        end = None if current else parse_point(end_raw)
        if start is None or (end is None and not current) or not _plausible(start, end, today):
            continue
        # "Jan 2020 - Dec" style: copy the year onto a month-only start is not
        # supported; a year-only end with a month start keeps year precision.
        out.append(DateRange(start, end, current, m.span()))
        taken.append(m.span())
    for m in SHORT_RANGE_RE.finditer(text):
        if any(a <= m.start() < b for a, b in taken):
            continue
        start_year = int(m.group("start"))
        end_year = (start_year // 100) * 100 + int(m.group("end"))
        if end_year < start_year:
            end_year += 100
        start, end = Point(start_year, None), Point(end_year, None)
        if end_year - start_year <= 8 and _plausible(start, end, today):
            out.append(DateRange(start, end, False, m.span()))
    out.sort(key=lambda r: r.span[0])
    return out


def find_points(text: str) -> list[tuple[Point, tuple[int, int]]]:
    res = []
    for m in POINT_RE.finditer(text):
        p = parse_point(m.group(0))
        if p:
            res.append((p, m.span()))
    return res


def strip_dates(text: str) -> str:
    """Remove date ranges / points and the brackets or separators around them."""
    t = RANGE_RE.sub(" ", text)
    t = SHORT_RANGE_RE.sub(" ", t)
    t = POINT_RE.sub(" ", t)
    t = PRESENT_RE.sub(" ", t) if re.fullmatch(rf"\W*{_PRESENT}\W*", t.strip(), re.I) else t
    t = re.sub(r"\(\s*[-–—,|]*\s*\)", " ", t)
    t = re.sub(r"\s*[|•·]\s*$", "", t.strip())
    t = re.sub(r"^\s*[|•·,\-–—]\s*", "", t)
    return re.sub(r"\s{2,}", " ", t).strip(" ,|-–—(")


def total_years(ranges: list[DateRange], today: date | None = None) -> float:
    """Years covered by the union of ranges (overlaps counted once)."""
    today = today or date.today()
    now = today.year * 12 + today.month - 1
    spans = []
    for r in ranges:
        a = r.start.as_month_index()
        b = now if r.current else r.end.as_month_index(end=True) if r.end else a
        if b >= a:
            spans.append((a, min(b, now)))
    spans.sort()
    months, cur_a, cur_b = 0, None, None
    for a, b in spans:
        if cur_b is None or a > cur_b + 1:
            if cur_b is not None:
                months += cur_b - cur_a + 1
            cur_a, cur_b = a, b
        else:
            cur_b = max(cur_b, b)
    if cur_b is not None:
        months += cur_b - cur_a + 1
    return round(months / 12 * 2) / 2   # nearest half year
