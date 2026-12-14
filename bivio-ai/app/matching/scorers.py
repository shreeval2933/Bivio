"""Stage 2 — factor scoring. Each factor returns 0..100 plus human-readable
evidence, then the recruiter's weights combine them.

Why a weighted sum: the recruiter controls the weights through a UI that
already exists, every number is explainable, the same input always gives the
same output, and each factor can be unit-tested on its own.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

from app.matching import education
from app.matching.filters import candidate_text_for_skills, has_skill
from app.matching.models import Candidate, Job
from app.matching.text import mentions

FULL_TIME_FACTORS = ("skill", "experience", "education", "domain", "practicalFit")
FREELANCE_FACTORS = ("skill", "portfolio", "rateFit", "trackRecord", "availability")

# Used when the recruiter saved no weightage (same split the UI shows by default).
DEFAULT_WEIGHTS = {
    "FULL_TIME": {"skill": 35, "experience": 25, "education": 15, "domain": 15, "practicalFit": 10},
    "FREELANCE": {"skill": 35, "portfolio": 30, "rateFit": 15, "trackRecord": 15, "availability": 5},
}

# Keys the frontend's breakdown popover reads.
UI_KEYS = {
    "FULL_TIME": {"skill": "skills", "experience": "exp", "education": "edu", "domain": "domain",
                  "practicalFit": "practical"},
    "FREELANCE": {"skill": "skill", "portfolio": "portfolio", "rateFit": "rate",
                  "trackRecord": "trackRecord", "availability": "availability"},
}

LEVEL_RANGES = {  # years of experience implied by the job's level
    "ENTRY": (0, 2), "MID": (2, 5), "SENIOR": (5, 9), "LEAD": (8, 14), "EXECUTIVE": (12, 30),
    "INTERMEDIATE": (2, 5), "EXPERT": (5, 30),
}
NOTICE_DAYS = {"IMMEDIATE": 0, "DAYS_15": 15, "DAYS_30": 30, "DAYS_60": 60, "DAYS_90": 90}
# Rough hours behind a fixed-price budget, to compare with an hourly rate.
PROJECT_HOURS = {"UNDER_1_WEEK": 20, "W1_4": 80, "M1_3": 250, "M3_PLUS": 500}


@dataclass
class Factor:
    score: float                      # 0..100
    strengths: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    low_data: bool = False


def clamp(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


# ── weights ────────────────────────────────────────────────────────────────
def resolve_weights(job: Job) -> dict[str, float]:
    factors = FULL_TIME_FACTORS if job.job_type == "FULL_TIME" else FREELANCE_FACTORS
    raw = {f: float((job.weights or {}).get(f, 0) or 0) for f in factors}
    total = sum(raw.values())
    if total <= 0:
        return {f: float(w) for f, w in DEFAULT_WEIGHTS[job.job_type].items()}
    return {f: raw[f] * 100.0 / total for f in factors}


# ── shared factors ─────────────────────────────────────────────────────────
def skill_factor(job: Job, c: Candidate) -> Factor:
    if not job.skills:
        return Factor(60.0, gaps=[], low_data=True)
    text = candidate_text_for_skills(c)
    # Self-listed skills are claims; the work history / résumé / projects are
    # evidence. When there IS narrative text, a listed skill it never mentions
    # gets less credit than a corroborated one. (Profiles with no narrative at
    # all are not penalised: there is nothing to check against.) The summary
    # counts as evidence (it's prose with context); the headline and the skill
    # list itself do not.
    narrative = "\n".join(
        [c.summary or "", *(f"{w.title} {w.description or ''}" for w in c.work), c.resume_text or ""]
        + ([f"{p.title} {p.description or ''}" for p in c.portfolio.projects] if c.portfolio else [])
    ).strip()
    by_id = {s.skill_id: s for s in c.skills}
    total = matched = 0.0
    strong: list[str] = []
    missing: list[str] = []
    unbacked: list[str] = []
    for js in job.skills:
        total += js.importance
        cs = by_id.get(js.skill_id)
        if cs is not None:
            depth_signals = []
            if cs.proficiency:
                depth_signals.append(cs.proficiency / 5.0)
            if cs.years is not None:
                depth_signals.append(min(cs.years / 4.0, 1.0))
            depth = sum(depth_signals) / len(depth_signals) if depth_signals else 0.5
            corroborated = not narrative or mentions(narrative, js.name)
            if corroborated:
                matched += js.importance * (0.7 + 0.3 * depth)
                if depth >= 0.6:
                    strong.append(js.name)
            else:
                matched += js.importance * (0.45 + 0.2 * depth)
                unbacked.append(js.name)
        elif has_skill(js.skill_id, js.name, c, text):
            matched += js.importance * 0.5   # mentioned in experience but not listed
        else:
            missing.append(js.name)
    score = 100.0 * matched / total
    strengths = [f"Strong in {', '.join(strong[:4])}"] if strong else []
    gaps = [f"No evidence of {', '.join(missing[:4])}"] if missing else []
    if len(unbacked) >= max(2, len(job.skills) // 2):
        gaps.append(f"Listed {', '.join(unbacked[:3])} but their experience doesn't mention them")
    return Factor(score, strengths, gaps)


def _range_score(years: float, lo: float, hi: float) -> float:
    if lo <= years <= hi:
        return 100.0
    if years < lo:
        return clamp(100.0 - 25.0 * (lo - years))      # 1 year short -> 75
    return clamp(100.0 - 10.0 * (years - hi), 50.0)     # over-qualified: mild, floor 50


def _experience_range(job: Job) -> tuple[float, float] | None:
    lo, hi = job.min_experience_years, job.max_experience_years
    if lo is not None or hi is not None:
        lo = lo if lo is not None else 0.0
        hi = hi if hi is not None else lo + 6.0
        return (lo, hi)
    level = job.experience_level or job.freelance_experience_level
    return LEVEL_RANGES.get(level or "")


def experience_factor(job: Job, c: Candidate) -> Factor:
    if c.experience_years is None:
        return Factor(40.0, gaps=["Years of experience not provided"], low_data=True)
    rng = _experience_range(job)
    if rng is None:
        return Factor(70.0, low_data=True)
    lo, hi = rng
    score = _range_score(c.experience_years, lo, hi)
    y = f"{c.experience_years:g} year{'' if c.experience_years == 1 else 's'}"
    if score == 100.0:
        return Factor(score, strengths=[f"{y} of experience fits the {lo:g}–{hi:g} year range"])
    if c.experience_years < lo:
        return Factor(score, gaps=[f"{y} of experience, below the {lo:g}+ years asked"])
    return Factor(score, gaps=[f"{y} of experience, above the {lo:g}–{hi:g} year range"])


# ── full-time factors ──────────────────────────────────────────────────────
def education_factor(job: Job, c: Candidate) -> Factor:
    need = education.required_level(job.min_education_level)
    have = education.candidate_level(c.highest_education, c.education_degrees)
    if need == 0:
        return Factor(100.0)
    if have is None:
        return Factor(50.0, gaps=["Education level not clear from profile"], low_data=True)
    if have >= need:
        return Factor(100.0)
    score = 60.0 if need - have == 1 else 30.0
    return Factor(score, gaps=["Below the minimum education level asked"])


def domain_factor(similarity: float | None, floor: float, ceil: float) -> Factor:
    """Semantic fit: cosine similarity of the job and profile embeddings."""
    if similarity is None:
        return Factor(50.0, low_data=True)
    score = clamp((similarity - floor) / max(ceil - floor, 1e-6) * 100.0)
    if score >= 70:
        return Factor(score, strengths=["Background closely related to this role"])
    if score <= 25:
        return Factor(score, gaps=["Past work looks unrelated to this role"])
    return Factor(score)


def _place_tokens(text: str) -> set[str]:
    cleaned = text.lower()
    for sep in [",", "/", "(", ")", "-", "|"]:
        cleaned = cleaned.replace(sep, " ")
    stop = {"remote", "hybrid", "india", "days", "in", "office", "onsite", "on", "site", "and", "or"}
    return {t for t in cleaned.split() if len(t) > 2 and t not in stop and not t.isdigit()}


def practical_fit_factor(job: Job, c: Candidate) -> Factor:
    parts: list[float] = []
    strengths: list[str] = []
    gaps: list[str] = []

    pref = NOTICE_DAYS.get(job.notice_period_preference or "")
    have = NOTICE_DAYS.get(c.notice_period or "")
    if pref is None:
        parts.append(100.0)
    elif have is None:
        parts.append(60.0)
    elif have <= pref:
        parts.append(100.0)
        if have == 0:
            strengths.append("Can join immediately")
    else:
        parts.append(clamp(100.0 - (have - pref) / 90.0 * 100.0, 20.0))
        gaps.append(f"Notice period {have} days vs. {pref} preferred")

    if job.is_remote or not job.location:
        parts.append(100.0)
    elif not c.location:
        parts.append(60.0)
    elif _place_tokens(job.location) & _place_tokens(c.location):
        parts.append(100.0)
        strengths.append(f"Based in {c.location}")
    else:
        parts.append(40.0)
        gaps.append(f"Based in {c.location}; role is in {job.location}")

    return Factor(sum(parts) / len(parts), strengths, gaps)


# ── freelance factors ──────────────────────────────────────────────────────
def portfolio_factor(job: Job, c: Candidate, similarity: float | None, floor: float, ceil: float) -> Factor:
    projects = c.portfolio.projects if c.portfolio else []
    if not projects:
        return Factor(20.0, gaps=["No portfolio projects yet"], low_data=True)
    job_skill_ids = {s.skill_id for s in job.skills}
    project_skill_ids = {sid for p in projects for sid in p.skill_ids}
    project_text = " ".join(f"{p.title} {p.description or ''}" for p in projects)
    covered = {s.skill_id for s in job.skills if s.skill_id in project_skill_ids or mentions(project_text, s.name)}
    coverage = len(covered) / len(job_skill_ids) if job_skill_ids else 0.5
    semantic = domain_factor(similarity, floor, ceil).score / 100.0
    volume = min(len(projects) / 3.0, 1.0)
    score = 40.0 * coverage + 40.0 * semantic + 20.0 * volume
    n = len(projects)
    strengths = [f"{n} portfolio project{'' if n == 1 else 's'} using the required skills"] if coverage >= 0.5 else []
    return Factor(score, strengths=strengths)


def rate_fit_factor(job: Job, c: Candidate) -> Factor:
    rate = c.portfolio.hourly_rate if c.portfolio else None
    if rate is None or not job.budget:
        return Factor(60.0, low_data=True)
    if c.portfolio and c.portfolio.currency != job.currency:
        return Factor(60.0, low_data=True)
    if job.budget_type == "HOURLY":
        ceiling = job.budget
    else:
        hours = PROJECT_HOURS.get(job.project_length_estimate or "", 80)
        ceiling = job.budget / hours
    if rate <= ceiling:
        return Factor(100.0, strengths=[f"Rate ₹{rate:,.0f}/h fits the budget"])
    over = (rate - ceiling) / ceiling
    return Factor(clamp(100.0 - over * 150.0), gaps=[f"Rate ₹{rate:,.0f}/h is above the budget"])


# Bayesian average: a newcomer starts at a neutral 3.5/5 instead of 0, and the
# score moves toward their real rating as completed contracts accumulate.
PRIOR_CONTRACTS = 3
PRIOR_RATING = 3.5


def track_record_factor(c: Candidate) -> Factor:
    n = c.portfolio.total_contracts if c.portfolio else 0
    r = c.portfolio.avg_rating if c.portfolio and c.portfolio.avg_rating is not None else PRIOR_RATING
    adjusted = (n * r + PRIOR_CONTRACTS * PRIOR_RATING) / (n + PRIOR_CONTRACTS)
    score = clamp((adjusted - 1.0) / 4.0 * 100.0)
    if n == 0:
        return Factor(score, low_data=True)
    if r >= 4.5:
        return Factor(score, strengths=[f"{n} completed contract(s), rated {r:.1f}/5"])
    return Factor(score)


def availability_factor(c: Candidate, today: date | None = None) -> Factor:
    today = today or date.today()
    p = c.portfolio
    if p is None:
        return Factor(60.0, low_data=True)
    if p.available_from is None or p.available_from <= today:
        return Factor(100.0, strengths=["Available now"])
    days = (p.available_from - today).days
    if days <= 14:
        return Factor(80.0)
    if days <= 30:
        return Factor(60.0, gaps=[f"Available in {days} days"])
    return Factor(30.0, gaps=[f"Not available for {days} days"])


# ── all factors for one candidate ──────────────────────────────────────────
def compute_factors(
    job: Job, c: Candidate, similarity: float | None, floor: float, ceil: float, today: date | None = None
) -> dict[str, Factor]:
    if job.job_type == "FULL_TIME":
        return {
            "skill": skill_factor(job, c),
            "experience": experience_factor(job, c),
            "education": education_factor(job, c),
            "domain": domain_factor(similarity, floor, ceil),
            "practicalFit": practical_fit_factor(job, c),
        }
    return {
        "skill": skill_factor(job, c),
        "portfolio": portfolio_factor(job, c, similarity, floor, ceil),
        "rateFit": rate_fit_factor(job, c),
        "trackRecord": track_record_factor(c),
        "availability": availability_factor(c, today),
    }


def combine(job: Job, factors: dict[str, Factor]) -> tuple[float, dict[str, dict[str, float]]]:
    """Weighted total (0..100) and the UI breakdown {uiKey: {score, max}}, where
    score is the points this factor contributed and max is its weight."""
    weights = resolve_weights(job)
    ui = UI_KEYS[job.job_type]
    breakdown: dict[str, dict[str, float]] = {}
    total = 0.0
    for name, weight in weights.items():
        points = weight * factors[name].score / 100.0
        total += points
        breakdown[ui[name]] = {"score": round(points, 1), "max": round(weight, 1)}
    return clamp(total), breakdown


def is_finite(x: float) -> bool:
    return not (math.isnan(x) or math.isinf(x))
