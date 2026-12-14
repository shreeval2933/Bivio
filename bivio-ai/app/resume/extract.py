"""PDF -> reading-ordered text rows with layout hints, using PyMuPDF.

Why not just page.get_text()? Résumé templates are often two-column (a sidebar
of skills/languages next to the experience column) and put dates right-aligned
on the same line as a job title. Plain extraction interleaves the columns and
splits "Title ........ Jan 2020 - Present" into unrelated lines. So:

1. read every text line with its bounding box, font size and bold flag;
2. per page, find a vertical gutter that no line crosses -> two columns,
   each read top-to-bottom (a table whose left column is only dates is NOT
   treated as two columns, or dates would be separated from their entries);
3. within a column, lines sharing a baseline are merged into one row whose
   cells are kept in x order ("Global Key Account Manager | Sep 2022 - Apr 2025").

This runs in a child process (see pipeline.py): MuPDF is C code parsing an
untrusted file, so a malformed PDF must not be able to hang or crash the worker.
"""
from __future__ import annotations

import re
import statistics
import unicodedata
from dataclasses import dataclass, field

from app.resume.dates import POINT_RE, RANGE_RE

MAX_PAGES = 10
MAX_CHARS = 60_000

BULLET_CHARS = "•●▪■◦‣∙·-–*➢►✓✔"


class ExtractError(Exception):
    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code


@dataclass
class Row:
    cells: list[str]
    size: float
    bold: bool
    page: int
    column: int
    x0: float
    y0: float

    @property
    def text(self) -> str:
        return " | ".join(self.cells)

    @property
    def is_upper(self) -> bool:
        letters = [c for c in self.text if c.isalpha()]
        return len(letters) >= 3 and all(c.isupper() for c in letters)

    @property
    def is_bullet(self) -> bool:
        return self.text[:1] in BULLET_CHARS


@dataclass
class Extracted:
    rows: list[Row]
    pages: int
    two_column_pages: int
    body_size: float
    truncated: bool = False
    warnings: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(r.text for r in self.rows)


@dataclass
class _Line:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    size: float
    bold: bool


def clean(text: str) -> str:
    t = unicodedata.normalize("NFKC", text)
    t = t.replace(" ", " ").replace("​", "").replace("\t", " ")
    t = re.sub(r"[-]", "•", t)      # icon-font glyphs used as bullets
    t = t.replace("´•", "•").replace("´", "'")
    t = re.sub(r"(?<=\s)[\u0300-\u036f]+", "", t)   # stray combining marks before bullets
    return re.sub(r"\s{2,}", " ", t).strip()


def _page_lines(page) -> list[_Line]:
    out = []
    for block in page.get_text("dict")["blocks"]:
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = [s for s in line["spans"] if s["text"].strip()]
            if not spans:
                continue
            text = clean("".join(s["text"] for s in line["spans"]))
            if not text:
                continue
            x0, y0, x1, y1 = line["bbox"]
            out.append(_Line(
                text=text, x0=x0, y0=y0, x1=x1, y1=y1,
                size=round(max(s["size"] for s in spans), 1),
                bold=all((s["flags"] & 16) or "bold" in s["font"].lower() for s in spans),
            ))
    return out


def _is_dateish(text: str) -> bool:
    stripped = RANGE_RE.sub("", text)
    stripped = POINT_RE.sub("", stripped)
    return len(re.sub(r"[\W_]", "", stripped)) <= 3


def column_split(lines: list[_Line], width: float) -> float | None:
    """x of a gutter splitting the page into two text columns, or None."""
    if len(lines) < 8:
        return None
    best: tuple[float, float] | None = None
    candidates = sorted({round(l.x0) for l in lines if 0.2 * width < l.x0 < 0.65 * width})
    for x in candidates:
        gutter = x - 2
        left = [l for l in lines if l.x1 <= gutter]
        right = [l for l in lines if l.x0 >= gutter]
        crossing = len(lines) - len(left) - len(right)
        if len(left) < 4 or len(right) < 4 or crossing > max(2, 0.08 * len(lines)):
            continue
        # A left "column" made of dates is a timeline table, not a sidebar.
        if sum(_is_dateish(l.text) for l in left) >= 0.5 * len(left):
            continue
        score = min(len(left), len(right)) - 3 * crossing
        if best is None or score > best[0]:
            best = (score, gutter)
    return best[1] if best else None


def _rows(lines: list[_Line], page_no: int, column: int) -> list[Row]:
    rows: list[Row] = []
    group: list[_Line] = []

    def flush() -> None:
        if group:
            cells = [l.text for l in sorted(group, key=lambda l: l.x0)]
            rows.append(Row(
                cells=cells, size=max(l.size for l in group), bold=all(l.bold for l in group),
                page=page_no, column=column, x0=min(l.x0 for l in group), y0=min(l.y0 for l in group),
            ))

    for line in sorted(lines, key=lambda l: (round(l.y0), l.x0)):
        if group:
            ref = group[0]
            overlap = min(ref.y1, line.y1) - max(ref.y0, line.y0)
            if overlap >= 0.5 * min(ref.y1 - ref.y0, line.y1 - line.y0):
                group.append(line)
                continue
            flush()
        group = [line]
    flush()
    return rows


def extract_pdf(data: bytes) -> Extracted:
    import pymupdf

    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:  # MuPDF raises several types for corrupt files
        raise ExtractError("unreadable_pdf", str(exc)[:200]) from exc
    if doc.needs_pass:
        raise ExtractError("encrypted_pdf")

    rows: list[Row] = []
    sizes: list[float] = []
    two_col = 0
    warnings: list[str] = []
    pages = doc.page_count
    if pages > MAX_PAGES:
        warnings.append(f"Only the first {MAX_PAGES} of {pages} pages were read")
    for page_no in range(min(pages, MAX_PAGES)):
        page = doc[page_no]
        lines = _page_lines(page)
        sizes += [l.size for l in lines for _ in range(max(1, len(l.text) // 20))]
        gutter = column_split(lines, page.rect.width)
        if gutter is None:
            rows += _rows(lines, page_no, 0)
        else:
            two_col += 1
            left = [l for l in lines if l.x0 < gutter]
            right = [l for l in lines if l.x0 >= gutter]
            # A name/contact band above the sidebar belongs before both columns.
            top = min(l.y0 for l in left)
            rows += _rows([l for l in right if l.y1 <= top + 2], page_no, 1)
            rows += _rows(left, page_no, 0)
            rows += _rows([l for l in right if l.y1 > top + 2], page_no, 1)
    doc.close()

    truncated = False
    total = 0
    for i, r in enumerate(rows):
        total += len(r.text) + 1
        if total > MAX_CHARS:
            rows, truncated = rows[:i], True
            warnings.append("Résumé text was very long; only the beginning was read")
            break
    body = statistics.median(sizes) if sizes else 10.0
    return Extracted(rows=rows, pages=pages, two_column_pages=two_col, body_size=body,
                     truncated=truncated, warnings=warnings)
