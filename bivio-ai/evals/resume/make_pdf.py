"""Render a résumé spec into a PDF in one of several real-world layouts.

The parser is evaluated on these instead of real people's CVs (no personal
data in the repo), with layouts copied from common templates.
"""
from __future__ import annotations

import pymupdf

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _mon(ym: str | None, style: str = "mon") -> str:
    if ym is None:
        return "Present"
    y, m = ym.split("-")
    if style == "num":
        return f"{m}/{y}"
    if style == "year":
        return y
    return f"{MONTHS[int(m) - 1]} {y}"


UNICODE_FONT = pymupdf.Font("cjk")   # bundled with PyMuPDF; keeps – — • intact


def put(page, x: float, y: float, text: str, size: float, bold: bool = False) -> None:
    """Base-14 fonts only cover Latin-1 (they turn '–' and '•' into '·'), so any
    other text is written with a Unicode font, like real résumé PDFs."""
    if all(ord(c) < 256 for c in text):
        page.insert_text((x, y), text, fontsize=size, fontname="hebo" if bold else "helv")
    else:
        tw = pymupdf.TextWriter(page.rect)
        tw.append((x, y), text, font=UNICODE_FONT, fontsize=size)
        tw.write_text(page)


def text_width(text: str, size: float) -> float:
    if all(ord(c) < 256 for c in text):
        return pymupdf.get_text_length(text, fontname="helv", fontsize=size)
    return UNICODE_FONT.text_length(text, fontsize=size)


class Writer:
    """Tiny top-down text writer with page breaks."""

    def __init__(self, width: float = 595, height: float = 842) -> None:
        self.doc = pymupdf.open()
        self.w, self.h = width, height
        self.page = self.doc.new_page(width=width, height=height)
        self.y = 50.0

    def line(self, text: str, x: float = 50, size: float = 10.5, bold: bool = False,
             gap: float = 4, right: str | None = None) -> None:
        if self.y > self.h - 50:
            self.page = self.doc.new_page(width=self.w, height=self.h)
            self.y = 50.0
        put(self.page, x, self.y, text, size, bold)
        if right:
            put(self.page, self.w - 50 - text_width(right, size), self.y, right, size)
        self.y += size + gap

    def space(self, h: float = 8) -> None:
        self.y += h

    def bytes(self) -> bytes:
        return self.doc.tobytes()


def _header(w: Writer, s: dict, x: float = 50) -> None:
    w.line(s["name"], x=x, size=18, bold=True, gap=6)
    w.line(f"{s['city']} | {s['phone']} | {s['email']}", x=x, size=9.5)
    if s.get("headline"):
        w.line(s["headline"], x=x, size=10.5, gap=8)


def classic(s: dict) -> bytes:
    w = Writer()
    _header(w, s)
    w.line("SUMMARY", bold=True, size=12, gap=6)
    for chunk in _wrap(s["summary"], 95):
        w.line(chunk)
    w.space()
    w.line("EXPERIENCE", bold=True, size=12, gap=6)
    for j in s["work"]:
        w.line(f"{j['title']}, {j['company']} ({_mon(j['start'])} - {_mon(j['end'])})", bold=True)
        for b in j["bullets"]:
            w.line(f"• {b}", x=60)
        w.space(4)
    w.line("EDUCATION", bold=True, size=12, gap=6)
    for e in s["education"]:
        w.line(f"{e['degree']} in {e['field']}, {e['institution']} ({e['start']} - {e['end']})")
    w.space()
    w.line("SKILLS", bold=True, size=12, gap=6)
    w.line(", ".join(s["skills_listed"]))
    if s.get("certifications"):
        w.space()
        w.line("CERTIFICATIONS", bold=True, size=12, gap=6)
        for c in s["certifications"]:
            w.line(f"{c['name']} - {c['org']} ({_mon(c['date'])})")
    return w.bytes()


def two_column(s: dict) -> bytes:
    w = Writer()
    w.y = 60
    w.line(s["name"].upper(), x=220, size=24, bold=True, gap=10)
    w.line(s["email"], x=220, size=9)
    w.line(s["phone"], x=220, size=9)
    w.line(s["city"], x=220, size=9, gap=20)
    top = w.y
    # sidebar
    w.y = top
    w.line("SKILLS", x=40, size=12, gap=10)
    for sk in s["skills_listed"]:
        w.line(sk, x=40, size=10, gap=10)
    w.space(10)
    if s.get("languages"):
        w.line("LANGUAGES", x=40, size=12, gap=10)
        for lang, fl in s["languages"]:
            w.line(f"{lang} ({fl})", x=40, size=10, gap=10)
    # main column
    w.y = top
    w.line("EMPLOYMENT", x=220, size=12, gap=10)
    for j in s["work"]:
        w.line(j["title"], x=220, size=10, right=f"{_mon(j['start'])} - {_mon(j['end'])}")
        w.line(f"{j['company']}, {s['city']}", x=220, size=10)
        for b in j["bullets"]:
            for i, chunk in enumerate(_wrap(b, 55)):
                w.line(("• " if i == 0 else "  ") + chunk, x=220, size=10)
        w.space(8)
    w.line("EDUCATION", x=220, size=12, gap=10)
    for e in s["education"]:
        w.line(f"{e['degree']} in {e['field']}", x=220, size=10, right=f"{e['start']} - {e['end']}")
        w.line(e["institution"], x=220, size=10, gap=10)
    return w.bytes()


def pipe(s: dict) -> bytes:
    w = Writer()
    _header(w, s)
    w.line("Professional Summary", bold=True, size=12, gap=6)
    for chunk in _wrap(s["summary"], 95):
        w.line(chunk)
    w.space()
    w.line("Work Experience", bold=True, size=12, gap=6)
    for j in s["work"]:
        w.line(f"{j['company']} | {j['title']} | {_mon(j['start'], 'num')} – {_mon(j['end'], 'num')}", bold=True)
        for b in j["bullets"]:
            w.line(f"- {b}", x=60)
        w.space(4)
    w.line("Education", bold=True, size=12, gap=6)
    for e in s["education"]:
        w.line(f"{e['institution']} — {e['degree']}, {e['field']} | {e['start']}–{e['end']} | CGPA: {e['grade']}")
    w.space()
    w.line("Technical Skills", bold=True, size=12, gap=6)
    half = len(s["skills_listed"]) // 2
    w.line("Languages: " + ", ".join(s["skills_listed"][:half]))
    w.line("Tools: " + ", ".join(s["skills_listed"][half:]))
    return w.bytes()


def dates_below(s: dict) -> bytes:
    w = Writer()
    _header(w, s)
    w.line("Experience", bold=True, size=13, gap=6)
    for j in s["work"]:
        w.line(f"{j['title']} at {j['company']}", bold=True)
        w.line(f"{_mon(j['start'])} – {_mon(j['end'])}", size=9.5)
        for b in j["bullets"]:
            w.line(f"• {b}", x=60)
        w.space(4)
    w.line("Education", bold=True, size=13, gap=6)
    for e in s["education"]:
        w.line(f"{e['degree']} ({e['field']})", bold=True)
        w.line(f"{e['institution']}, {e['start']} - {e['end']}")
    w.space()
    w.line("Skills", bold=True, size=13, gap=6)
    w.line(" • ".join(s["skills_listed"]))
    if s.get("languages"):
        w.space()
        w.line("Languages", bold=True, size=13, gap=6)
        w.line(", ".join(f"{l} - {f}" for l, f in s["languages"]))
    return w.bytes()


def academic_table(s: dict) -> bytes:
    w = Writer()
    _header(w, s)
    w.line("EDUCATION", bold=True, size=12, gap=6)
    cols = [50, 160, 400, 495]
    for x, t in zip(cols, ["Degree/Certificate", "Institution/Board", "CGPA/Percentage", "Year"]):
        put(w.page, x, w.y, t, 10, bold=True)
    w.y += 14
    for e in s["education"]:
        for x, t in zip(cols, [e["degree"], e["institution"], str(e["grade"]), f"{e['start']}–{e['end']}"]):
            put(w.page, x, w.y, t, 10)
        w.y += 14
    w.space()
    w.line("WORK EXPERIENCE", bold=True, size=12, gap=6)
    for j in s["work"]:
        w.line(f"•{j['title']} | {_mon(j['start'], 'num')} – {_mon(j['end'], 'num')}", bold=True)
        w.line(j["company"].upper())
        for b in j["bullets"]:
            w.line(f"- {b}", x=60)
        w.space(4)
    w.line("TECHNICAL SKILLS", bold=True, size=12, gap=6)
    w.line("Web: " + ", ".join(s["skills_listed"]))
    return w.bytes()


def colon_headings(s: dict) -> bytes:
    w = Writer()
    _header(w, s)
    w.line("Objective:", bold=True)
    for chunk in _wrap(s["summary"], 95):
        w.line(chunk)
    w.space()
    w.line("Work History:", bold=True)
    for j in s["work"]:
        w.line(f"{j['title']} - {j['company']}", bold=True, right=f"{_mon(j['start'])} to {_mon(j['end'])}")
        for b in j["bullets"]:
            w.line(f"* {b}", x=60)
        w.space(4)
    w.line("Academics:", bold=True)
    for e in s["education"]:
        w.line(f"{e['degree']} - {e['field']}, {e['institution']}, {e['start']}-{str(e['end'])[2:]}, {e['grade']}%")
    w.space()
    w.line("Key Skills: " + ", ".join(s["skills_listed"]))
    return w.bytes()


LAYOUTS = {
    "classic": classic, "two_column": two_column, "pipe": pipe,
    "dates_below": dates_below, "academic_table": academic_table, "colon_headings": colon_headings,
}


def _wrap(text: str, width: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for wd in words:
        if len(cur) + len(wd) + 1 > width:
            lines.append(cur)
            cur = wd
        else:
            cur = f"{cur} {wd}".strip()
    if cur:
        lines.append(cur)
    return lines
