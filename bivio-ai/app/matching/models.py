"""Plain data objects the matching engine works on.

The scorers only ever see these dataclasses, never a database row, so they are
pure functions: easy to unit-test and to run in the offline eval.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Literal

JobType = Literal["FULL_TIME", "FREELANCE"]


@dataclass(frozen=True)
class JobSkill:
    skill_id: str
    name: str
    mandatory: bool = False
    weight: int | None = None  # optional per-skill importance set by the recruiter

    @property
    def importance(self) -> float:
        if self.weight and self.weight > 0:
            return float(self.weight)
        return 2.0 if self.mandatory else 1.0


@dataclass
class Job:
    id: str
    job_type: JobType
    title: str
    description: str = ""
    status: str = "OPEN"
    responsibilities: str | None = None
    deliverables: list[str] = field(default_factory=list)
    location: str | None = None
    is_remote: bool = False
    currency: str = "INR"
    # full-time
    experience_level: str | None = None        # ENTRY | MID | SENIOR | LEAD | EXECUTIVE
    min_experience_years: float | None = None
    max_experience_years: float | None = None
    min_education_level: str | None = None     # ANY | BACHELORS | MASTERS | PHD
    notice_period_preference: str | None = None
    # freelance
    budget: float | None = None
    budget_type: str | None = None             # FIXED | HOURLY
    freelance_experience_level: str | None = None  # ENTRY | INTERMEDIATE | EXPERT
    project_length_estimate: str | None = None
    skills: list[JobSkill] = field(default_factory=list)
    # recruiter-chosen factor weights (raw, from ai_weightages); None = defaults
    weights: dict[str, int] | None = None


@dataclass(frozen=True)
class CandidateSkill:
    skill_id: str
    name: str
    proficiency: int | None = None             # 1..5
    years: float | None = None


@dataclass(frozen=True)
class WorkItem:
    title: str
    company: str
    description: str | None = None
    start: date | None = None
    end: date | None = None
    is_current: bool = False


@dataclass(frozen=True)
class PortfolioProject:
    title: str
    description: str | None = None
    role: str | None = None
    skill_ids: tuple[str, ...] = ()


@dataclass
class Portfolio:
    bio: str | None = None
    hourly_rate: float | None = None
    currency: str = "INR"
    available_from: date | None = None
    is_available: bool = True
    avg_rating: float | None = None
    total_contracts: int = 0
    projects: list[PortfolioProject] = field(default_factory=list)


@dataclass
class Candidate:
    id: str
    headline: str | None = None
    summary: str | None = None
    location: str | None = None
    experience_years: float | None = None
    highest_education: str | None = None       # free text, e.g. "B.Tech, Computer Science"
    education_degrees: list[str] = field(default_factory=list)
    notice_period: str | None = None
    current_status: str | None = None
    open_to_full_time: bool = True
    open_to_freelance: bool = False
    skills: list[CandidateSkill] = field(default_factory=list)
    work: list[WorkItem] = field(default_factory=list)
    resume_text: str | None = None
    portfolio: Portfolio | None = None

    def skill_ids(self) -> set[str]:
        return {s.skill_id for s in self.skills}
