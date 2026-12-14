import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.resume import dates, entries, storage
from app.resume.extract import Row, clean, extract_pdf, ExtractError
from app.resume.parser import parse
from app.resume.sections import heading_key, segment
from app.resume.skills import SkillMatcher

TODAY = date(2026, 12, 1)


def row(text: str, *, bold: bool = False, size: float = 10, y: float = 0) -> Row:
    return Row(cells=[c.strip() for c in text.split("|")], size=size, bold=bold, page=0, column=0, x0=50, y0=y)


def rows(*texts: str) -> list[Row]:
    return [row(t, y=i * 12) for i, t in enumerate(texts)]


# ---------------------------------------------------------------- dates

@pytest.mark.parametrize("text,start,end,current", [
    ("Jan 2020 - Mar 2022", (2020, 1), (2022, 3), False),
    ("03/2019 – Present", (2019, 3), None, True),
    ("2018 to 2021", (2018, None), (2021, None), False),
    ("September 2021 · Current", (2021, 9), None, True),
    ("2019-23", (2019, None), (2023, None), False),
])
def test_find_ranges(text, start, end, current):
    (r,) = dates.find_ranges(text, TODAY)
    assert (r.start.year, r.start.month) == start
    assert r.current is current
    if end:
        assert (r.end.year, r.end.month) == end


def test_find_ranges_rejects_implausible():
    assert dates.find_ranges("Pages 1990 - 2150", TODAY) == []
    assert dates.find_ranges("2023 - 2019", TODAY) == []


def test_total_years_merges_overlaps():
    rs = dates.find_ranges("Jan 2018 - Dec 2020", TODAY) + dates.find_ranges("Jan 2020 - Dec 2021", TODAY)
    assert dates.total_years(rs, TODAY) == 4.0


def test_strip_dates():
    assert dates.strip_dates("Backend Engineer, Jan 2020 - Present").strip(" ,") == "Backend Engineer"


# ---------------------------------------------------------------- extract helpers

def test_clean_normalises_glyphs():
    assert clean("ﬁnance team") == "finance team"


def test_extract_rejects_non_pdf():
    with pytest.raises(ExtractError):
        extract_pdf(b"not a pdf at all")


# ---------------------------------------------------------------- sections

@pytest.mark.parametrize("text,key", [
    ("WORK EXPERIENCE", "experience"),
    ("Professional Experience", "experience"),
    ("Education", "education"),
    ("Technical Skills", "skills"),
    ("Certifications", "certifications"),
])
def test_heading_key(text, key):
    assert heading_key(row(text, bold=True, size=12))[0] == key


def test_long_sentence_is_not_a_heading():
    assert heading_key(row("I gained experience building payment systems at scale")) is None


def test_segment_groups_rows():
    secs = segment(rows("Jane Doe", "SKILLS", "Python, Go", "EDUCATION", "B.Tech, IIT Delhi, 2016 - 2020"))
    keys = [s.key for s in secs]
    assert "skills" in keys and "education" in keys
    assert "Python" in next(s for s in secs if s.key == "skills").text


# ---------------------------------------------------------------- skills

CAT = [("s-react", "React"), ("s-rn", "React Native"), ("s-node", "Node.js"),
       ("s-go", "Go"), ("s-k8s", "Kubernetes"), ("s-pg", "PostgreSQL")]


def test_longest_term_wins_and_aliases():
    hits = SkillMatcher(CAT).find([("skills", "React Native, k8s, Postgres, NodeJS")])
    assert set(hits) == {"s-rn", "s-k8s", "s-pg", "s-node"}


def test_weak_term_only_counts_in_skills_section():
    m = SkillMatcher(CAT)
    assert "s-go" not in m.find([("experience", "Helped the team go live in March")])
    assert "s-go" in m.find([("skills", "Go, Python")])


# ---------------------------------------------------------------- entries

def test_merge_wrapped_joins_continuations_only():
    out = entries.merge_wrapped([
        "M.Sc (Statistics)", "University of Hyderabad, 2015 - 2017",
        "B.Sc (Mathematics)", "Osmania University, 2012 - 2015",
    ])
    assert len(out) == 4
    assert entries.merge_wrapped(["Built a payments platform used by", "millions of customers"]) == [
        "Built a payments platform used by millions of customers"]


@pytest.mark.parametrize("text,level", [
    ("B.E. (Information Technology)", "Bachelor's"),
    ("M.Sc. Statistics", "Master's"),
    ("B.Des in Communication Design", "Bachelor's"),
    ("Bachelor of Technology in Computer Science", "Bachelor's"),
    ("PhD in Physics", "PhD"),
])
def test_degree_levels(text, level):
    assert entries._degree(text)[1] == level


def test_parse_work_title_company_dates():
    work = entries.parse_work(rows(
        "Senior Backend Engineer | Jan 2021 - Present",
        "Acme Payments, Bengaluru",
        "• Built the ledger service in Go",
        "Software Engineer | Jul 2018 - Dec 2020",
        "Globex Ltd",
    ), TODAY)
    assert [w["title"] for w in work] == ["Senior Backend Engineer", "Software Engineer"]
    assert work[0]["company"].startswith("Acme Payments")
    assert work[0]["isCurrent"] is True and work[0]["startDate"].startswith("2021-01")
    assert work[1]["endDate"].startswith("2020-12")


def test_parse_education_table():
    edu = entries.parse_education(rows(
        "Degree | Institute | CGPA/% | Year",
        "M.Tech | IIT Jodhpur | 8.1 | 2026",
        "B.Tech | NIT Surat | 8.6 | 2022",
    ), TODAY)
    assert [(e["degreeLevel"], e["endYear"]) for e in edu] == [("Master's", 2026), ("Bachelor's", 2022)]
    assert edu[0]["institution"] == "IIT Jodhpur"


def test_languages_and_links():
    langs = entries.parse_languages("English (Fluent), Hindi - Native, Tamil")
    assert [(l["language"], l["fluency"]) for l in langs] == [
        ("English", "FLUENT"), ("Hindi", "NATIVE"), ("Tamil", None)]
    found = entries.links("github.com/jane · linkedin.com/in/jane · Node.js, Vue.js")
    assert "github" in json.dumps(found).lower() and "node.js" not in json.dumps(found).lower()


# ---------------------------------------------------------------- end to end on a generated PDF

def test_parse_generated_pdf():
    from evals.resume import make_pdf
    spec = json.loads(Path("evals/resume/golden_resumes.json").read_text(encoding="utf-8"))["specs"][0]
    out = parse(extract_pdf(make_pdf.classic(spec)), SkillMatcher([(n, n) for n in spec["expected_skills"]]), TODAY)
    assert {s["name"] for s in out["skills"]} == set(spec["expected_skills"])
    assert len(out["work"]) == len(spec["work"])
    assert out["education"]


# ---------------------------------------------------------------- storage

@pytest.fixture
def upload_dir(tmp_path, monkeypatch):
    settings = SimpleNamespace(resume_upload_dir=str(tmp_path), resume_url_prefixes="https://cdn.example.com/",
                               resume_max_bytes=1000)
    monkeypatch.setattr(storage, "get_settings", lambda: settings)
    return tmp_path


def test_storage_reads_local_upload(upload_dir):
    (upload_dir / "1-cv.pdf").write_bytes(b"%PDF-1.7 hello")
    assert storage.read_resume("http://localhost:4000/uploads/1-cv.pdf").startswith(b"%PDF-")


@pytest.mark.parametrize("url,code", [
    ("http://localhost:4000/uploads/..%2F..%2Fsecret.pdf", "bad_path"),
    ("http://localhost:4000/uploads/.env", "bad_path"),
    ("http://localhost:4000/uploads/missing.pdf", "file_missing"),
    ("http://169.254.169.254/latest/meta-data", "source_not_allowed"),
    ("file:///etc/passwd", "source_not_allowed"),
])
def test_storage_rejects(upload_dir, url, code):
    with pytest.raises(storage.StorageError) as exc:
        storage.read_resume(url)
    assert exc.value.code == code


def test_storage_rejects_non_pdf_and_large(upload_dir):
    (upload_dir / "a.pdf").write_bytes(b"MZ not a pdf")
    (upload_dir / "b.pdf").write_bytes(b"%PDF-" + b"x" * 2000)
    for name, code in [("a.pdf", "not_pdf"), ("b.pdf", "too_large")]:
        with pytest.raises(storage.StorageError) as exc:
            storage.read_resume(f"http://localhost:4000/uploads/{name}")
        assert exc.value.code == code
