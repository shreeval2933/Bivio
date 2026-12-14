from datetime import date, timedelta

import pytest

from app.ai.redaction import redact
from app.matching import education, engine, filters, scorers
from app.matching.models import (
    Candidate, CandidateSkill, Job, JobSkill, Portfolio, PortfolioProject, WorkItem,
)
from app.matching.text import candidate_document, mentions

NODE = JobSkill("s-node", "Node.js", mandatory=True)
PG = JobSkill("s-pg", "PostgreSQL", mandatory=True)
KAFKA = JobSkill("s-kafka", "Kafka")


def backend_job(**kw) -> Job:
    base = dict(id="j1", job_type="FULL_TIME", title="Backend Engineer", description="Payments services",
                min_experience_years=5, max_experience_years=9, min_education_level="BACHELORS",
                notice_period_preference="DAYS_60", location="Bengaluru (Hybrid)", skills=[NODE, PG, KAFKA])
    base.update(kw)
    return Job(**base)


def cand(**kw) -> Candidate:
    base = dict(id="c1", experience_years=6, highest_education="B.Tech, Computer Science",
                location="Bengaluru", notice_period="DAYS_30",
                skills=[CandidateSkill("s-node", "Node.js", 5, 6), CandidateSkill("s-pg", "PostgreSQL", 4, 5)])
    base.update(kw)
    return Candidate(**base)


# ── filters ────────────────────────────────────────────────────────────────
def test_missing_mandatory_skill_is_excluded():
    r = filters.check(backend_job(), cand(skills=[CandidateSkill("s-node", "Node.js", 4, 4)]))
    assert not r.eligible and "PostgreSQL" in r.reasons[0]


def test_mandatory_skill_mentioned_in_work_counts():
    c = cand(skills=[CandidateSkill("s-node", "Node.js", 4, 4)],
             work=[WorkItem("Engineer", "Acme", "Built ledgers on PostgreSQL")])
    assert filters.check(backend_job(), c).eligible


def test_far_too_junior_is_excluded_but_one_year_short_is_not():
    assert not filters.check(backend_job(), cand(experience_years=2)).eligible
    assert filters.check(backend_job(), cand(experience_years=4)).eligible


def test_freelance_requires_openness_and_availability():
    job = Job(id="j", job_type="FREELANCE", title="RN sprint", skills=[])
    assert not filters.check(job, cand(open_to_freelance=False)).eligible
    assert filters.check(job, cand(open_to_freelance=True)).eligible
    assert not filters.check(job, cand(open_to_freelance=True, portfolio=Portfolio(is_available=False))).eligible


# ── scorers ────────────────────────────────────────────────────────────────
def test_skill_factor_rewards_depth_and_flags_missing():
    strong = scorers.skill_factor(backend_job(), cand())
    weak = scorers.skill_factor(backend_job(), cand(skills=[CandidateSkill("s-node", "Node.js", 1, 0.5),
                                                            CandidateSkill("s-pg", "PostgreSQL", 1, 0.5)]))
    assert strong.score > weak.score
    assert any("Kafka" in g for g in strong.gaps)


@pytest.mark.parametrize("years,expected", [(6, 100), (4, 75), (3, 50), (12, 70), (30, 50)])
def test_experience_curve(years, expected):
    assert scorers.experience_factor(backend_job(), cand(experience_years=years)).score == pytest.approx(expected)


def test_experience_unknown_is_low_data():
    f = scorers.experience_factor(backend_job(), cand(experience_years=None))
    assert f.low_data and f.score == 40


def test_experience_range_from_level_when_no_years_given():
    job = backend_job(min_experience_years=None, max_experience_years=None, experience_level="MID")
    assert scorers.experience_factor(job, cand(experience_years=3)).score == 100


def test_education_levels():
    assert education.parse_level("M.Sc., Statistics") == 2
    assert education.parse_level("B.Des, Communication Design") == 1
    assert education.parse_level("PhD in Physics") == 3
    assert education.parse_level("High school") is None
    job = backend_job(min_education_level="MASTERS")
    assert scorers.education_factor(job, cand(highest_education="B.Tech")).score == 60
    assert scorers.education_factor(job, cand(highest_education="M.Tech")).score == 100


def test_practical_fit_notice_and_location():
    good = scorers.practical_fit_factor(backend_job(), cand())
    far = scorers.practical_fit_factor(backend_job(), cand(location="Kolkata", notice_period="DAYS_90"))
    assert good.score == 100 and far.score < 60 and far.gaps


def test_remote_job_ignores_location():
    assert scorers.practical_fit_factor(backend_job(is_remote=True), cand(location="Kolkata")).score == 100


def test_rate_fit_fixed_budget_converts_to_hourly():
    job = Job(id="j", job_type="FREELANCE", title="x", budget=80_000, budget_type="FIXED",
              project_length_estimate="W1_4")       # 80 hours -> ₹1000/h ceiling
    assert scorers.rate_fit_factor(job, cand(portfolio=Portfolio(hourly_rate=900))).score == 100
    assert scorers.rate_fit_factor(job, cand(portfolio=Portfolio(hourly_rate=1500))).score == pytest.approx(25)


def test_track_record_newcomer_is_neutral_not_zero():
    newcomer = scorers.track_record_factor(cand(portfolio=Portfolio()))
    veteran = scorers.track_record_factor(cand(portfolio=Portfolio(total_contracts=20, avg_rating=4.9)))
    assert 55 < newcomer.score < 70 and veteran.score > 85


def test_availability():
    soon = cand(portfolio=Portfolio(available_from=date.today() + timedelta(days=45)))
    assert scorers.availability_factor(cand(portfolio=Portfolio())).score == 100
    assert scorers.availability_factor(soon).score == 30


def test_weights_default_and_normalised():
    assert sum(scorers.resolve_weights(backend_job()).values()) == pytest.approx(100)
    w = scorers.resolve_weights(backend_job(weights={"skill": 2, "experience": 2}))
    assert w["skill"] == pytest.approx(50) and w["education"] == 0


def test_combine_breakdown_uses_ui_keys_and_sums_to_total():
    factors = scorers.compute_factors(backend_job(), cand(), 0.8, 0.55, 0.85)
    total, breakdown = scorers.combine(backend_job(), factors)
    assert set(breakdown) == {"skills", "exp", "edu", "domain", "practical"}
    assert sum(v["score"] for v in breakdown.values()) == pytest.approx(total, abs=0.3)
    assert all(v["score"] <= v["max"] + 1e-6 for v in breakdown.values())


# ── engine ─────────────────────────────────────────────────────────────────
def test_rank_orders_and_excludes():
    good = cand(id="good")
    ok = cand(id="ok", experience_years=4, location="Pune")
    out = cand(id="out", skills=[])
    res = engine.rank(backend_job(), [ok, out, good], {"good": 0.8, "ok": 0.7},
                      semantic_floor=0.55, semantic_ceil=0.85)
    assert [r.candidate_id for r in res.ranked] == ["good", "ok"]
    assert "out" in res.excluded
    top = res.ranked[0]
    assert 0 <= top.score <= 100 and top.explanation["source"] == "rules" and top.explanation["summary"]


class FakeProvider:
    name = "fake"

    def __init__(self, payload: str):
        self.payload, self.calls = payload, []

    def complete_json(self, **kw):
        from app.ai.providers import ProviderResult
        self.calls.append(kw)
        return ProviderResult(self.payload, 100, 20, "fake-model")


def test_llm_adjustment_is_capped_and_explanations_merged(monkeypatch):
    from app.ai import gateway as gw

    monkeypatch.setattr(gw.AIGateway, "feature_enabled", lambda self, f: True)
    provider = FakeProvider('{"adjustment": 50, "strengths": ["Built a payments ledger"], '
                            '"gaps": [], "summary": "Strong payments background."}')
    usage = []
    g = gw.AIGateway(provider, "fake-model", usage_sink=usage.append)
    c = cand(summary="Call me at +91 98450 21873 or me@example.com")
    res = engine.rank(backend_job(), [c], {"c1": 0.8}, semantic_floor=0.55, semantic_ceil=0.85,
                      gateway=g, job_doc="job", candidate_docs={"c1": candidate_document(c)})
    top = res.ranked[0]
    assert top.score - top.base_score <= 10 + 1e-6           # capped at +10
    assert top.explanation["source"] == "llm"
    assert top.explanation["strengths"] == ["Built a payments ledger"]
    assert top.explanation["gaps"]                            # falls back to rules gaps when LLM gives none
    sent = provider.calls[0]["user"]
    assert "98450" not in sent and "me@example.com" not in sent   # PII never reaches the model
    assert usage and usage[0]["success"] is True


def test_invalid_llm_output_falls_back_to_rules(monkeypatch):
    from app.ai import gateway as gw

    monkeypatch.setattr(gw.AIGateway, "feature_enabled", lambda self, f: True)
    g = gw.AIGateway(FakeProvider("not json"), "fake-model", usage_sink=lambda r: None)
    c = cand()
    res = engine.rank(backend_job(), [c], {"c1": 0.8}, semantic_floor=0.55, semantic_ceil=0.85,
                      gateway=g, job_doc="job", candidate_docs={"c1": "doc"})
    assert res.ranked[0].explanation["source"] == "rules"
    assert res.ranked[0].score == res.ranked[0].base_score


# ── text & redaction ───────────────────────────────────────────────────────
def test_redaction_keeps_years_and_amounts():
    out = redact("Phone +91 98450 21873, mail a.b@c.in, PAN ABCDE1234F, worked 2019-2022, 12,000 SKUs")
    assert "[phone]" in out and "[email]" in out and "[id-number]" in out
    assert "2019-2022" in out and "12,000" in out


def test_candidate_document_has_no_contact_details():
    c = cand(headline="Engineer", resume_text="Reach me: me@x.com / 9845021873",
             portfolio=Portfolio(projects=[PortfolioProject("Ledger", "Double-entry ledger")]))
    doc = candidate_document(c)
    assert "me@x.com" not in doc and "9845021873" not in doc and "Ledger" in doc


def test_mentions_handles_symbols():
    assert mentions("Worked with C++ and Node.js daily", "C++")
    assert mentions("Worked with C++ and Node.js daily", "Node.js")
    assert not mentions("JavaScript developer", "Java")


def test_stored_embedding_is_converted_from_pgvector_type():
    # Regression: pgvector's psycopg adapter returns a ``Vector`` object, which
    # np.asarray cannot turn into floats; scoring crashed on every cached embedding.
    import numpy as np
    from pgvector import Vector

    from app.matching.store import _as_array

    out = _as_array(Vector([0.1, 0.2, 0.3]))
    assert out.dtype == np.float32 and out.shape == (3,)
    assert np.allclose(_as_array(np.array([1.0, 2.0])), [1.0, 2.0])
