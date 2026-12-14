"""Load jobs and candidates from Postgres into engine dataclasses.

Child rows are fetched in batches (`= ANY(ids)`), one query per table, so
loading the whole talent pool is a fixed handful of queries, not N+1.
"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Any

import psycopg

from app.matching.models import (
    Candidate, CandidateSkill, Job, JobSkill, Portfolio, PortfolioProject, WorkItem,
)


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (Decimal, int, float)) else None


def _s(v: Any) -> str | None:
    return None if v is None else str(v)


def load_job(conn: psycopg.Connection, job_id: str) -> Job | None:
    row = conn.execute(
        """SELECT j.id, j.job_type::text AS job_type, j.status::text AS status, j.title, j.description,
                  j.responsibilities, j.deliverables, j.location, j.is_remote, j.currency,
                  j.experience_level::text AS experience_level, j.min_experience_years, j.max_experience_years,
                  j.min_education_level::text AS min_education_level,
                  j.notice_period_preference::text AS notice_period_preference,
                  j.budget, j.budget_type::text AS budget_type,
                  j.freelance_experience_level::text AS freelance_experience_level,
                  j.project_length_estimate::text AS project_length_estimate,
                  w.id AS w_id, w.skill_weight, w.experience_weight, w.education_weight, w.domain_weight,
                  w.practical_fit_weight, w.portfolio_weight, w.rate_fit_weight, w.track_record_weight,
                  w.availability_weight
           FROM jobs j LEFT JOIN ai_weightages w ON w.job_id = j.id
           WHERE j.id = %s""",
        (job_id,),
    ).fetchone()
    if row is None:
        return None
    skills = conn.execute(
        """SELECT js.skill_id, s.name, js.is_mandatory, js.weight
           FROM job_skills js JOIN skills s ON s.id = js.skill_id WHERE js.job_id = %s ORDER BY s.name""",
        (job_id,),
    ).fetchall()
    weights = None
    if row["w_id"] is not None:
        weights = {
            "skill": row["skill_weight"], "experience": row["experience_weight"],
            "education": row["education_weight"], "domain": row["domain_weight"],
            "practicalFit": row["practical_fit_weight"], "portfolio": row["portfolio_weight"],
            "rateFit": row["rate_fit_weight"], "trackRecord": row["track_record_weight"],
            "availability": row["availability_weight"],
        }
    return Job(
        id=str(row["id"]), job_type=row["job_type"], status=row["status"], title=row["title"],
        description=row["description"] or "", responsibilities=row["responsibilities"],
        deliverables=list(row["deliverables"] or []), location=row["location"], is_remote=row["is_remote"],
        currency=row["currency"], experience_level=row["experience_level"],
        min_experience_years=_f(row["min_experience_years"]), max_experience_years=_f(row["max_experience_years"]),
        min_education_level=row["min_education_level"], notice_period_preference=row["notice_period_preference"],
        budget=_f(row["budget"]), budget_type=row["budget_type"],
        freelance_experience_level=row["freelance_experience_level"],
        project_length_estimate=row["project_length_estimate"],
        skills=[JobSkill(str(s["skill_id"]), s["name"], bool(s["is_mandatory"]), s["weight"]) for s in skills],
        weights=weights,
    )


def open_job_ids(conn: psycopg.Connection) -> list[str]:
    return [str(r["id"]) for r in conn.execute("SELECT id FROM jobs WHERE status = 'OPEN' ORDER BY published_at")]


def load_candidates(conn: psycopg.Connection, candidate_ids: list[str] | None = None) -> list[Candidate]:
    """Active candidates only (suspended, banned, deleted and unverified accounts are never ranked)."""
    sql = """SELECT cp.id, cp.headline, cp.summary, cp.location, cp.experience_years, cp.highest_education,
                    cp.current_status::text AS current_status, cp.notice_period::text AS notice_period,
                    cp.open_to_full_time, cp.open_to_freelance
             FROM candidate_profiles cp JOIN users u ON u.id = cp.user_id
             WHERE u.account_status = 'ACTIVE' AND u.deleted_at IS NULL"""
    params: tuple = ()
    if candidate_ids is not None:
        sql += " AND cp.id = ANY(%s::uuid[])"
        params = (candidate_ids,)
    rows = conn.execute(sql + " ORDER BY cp.created_at", params).fetchall()
    if not rows:
        return []
    ids = [str(r["id"]) for r in rows]

    skills = defaultdict(list)
    for r in conn.execute(
        """SELECT cs.candidate_id, cs.skill_id, s.name, cs.proficiency, cs.years_of_experience
           FROM candidate_skills cs JOIN skills s ON s.id = cs.skill_id WHERE cs.candidate_id = ANY(%s::uuid[])""",
        (ids,),
    ):
        skills[str(r["candidate_id"])].append(
            CandidateSkill(str(r["skill_id"]), r["name"], r["proficiency"], _f(r["years_of_experience"])))

    work = defaultdict(list)
    for r in conn.execute(
        """SELECT candidate_id, title, company, description, start_date, end_date, is_current
           FROM work_experiences WHERE candidate_id = ANY(%s::uuid[]) ORDER BY start_date DESC""",
        (ids,),
    ):
        work[str(r["candidate_id"])].append(
            WorkItem(r["title"], r["company"], r["description"], r["start_date"], r["end_date"], r["is_current"]))

    degrees = defaultdict(list)
    for r in conn.execute(
        "SELECT candidate_id, degree, field_of_study FROM candidate_education WHERE candidate_id = ANY(%s::uuid[])",
        (ids,),
    ):
        degrees[str(r["candidate_id"])].append(f"{r['degree']} {r['field_of_study']}")

    resumes = {
        str(r["candidate_id"]): r["parsed_text"]
        for r in conn.execute(
            """SELECT DISTINCT ON (candidate_id) candidate_id, parsed_text FROM resumes
               WHERE candidate_id = ANY(%s::uuid[]) AND parsed_text IS NOT NULL
               ORDER BY candidate_id, is_primary DESC, version DESC""",
            (ids,),
        )
    }

    portfolios: dict[str, Portfolio] = {}
    portfolio_owner: dict[str, str] = {}
    for r in conn.execute(
        """SELECT id, candidate_id, bio, hourly_rate, currency, available_from, is_available, avg_rating,
                  total_contracts FROM freelance_portfolios WHERE candidate_id = ANY(%s::uuid[])""",
        (ids,),
    ):
        cid = str(r["candidate_id"])
        portfolios[cid] = Portfolio(
            bio=r["bio"], hourly_rate=_f(r["hourly_rate"]), currency=r["currency"],
            available_from=r["available_from"], is_available=r["is_available"],
            avg_rating=_f(r["avg_rating"]), total_contracts=r["total_contracts"] or 0,
        )
        portfolio_owner[str(r["id"])] = cid
    if portfolio_owner:
        for r in conn.execute(
            """SELECT pp.portfolio_id, pp.title, pp.description, pp.role,
                      COALESCE(array_agg(pps.skill_id::text) FILTER (WHERE pps.skill_id IS NOT NULL), '{}') AS skill_ids
               FROM portfolio_projects pp LEFT JOIN portfolio_project_skills pps ON pps.project_id = pp.id
               WHERE pp.portfolio_id = ANY(%s::uuid[])
               GROUP BY pp.id ORDER BY MIN(pp.display_order)""",
            (list(portfolio_owner),),
        ):
            portfolios[portfolio_owner[str(r["portfolio_id"])]].projects.append(
                PortfolioProject(r["title"], r["description"], r["role"], tuple(r["skill_ids"] or ())))

    out = []
    for r in rows:
        cid = str(r["id"])
        out.append(Candidate(
            id=cid, headline=r["headline"], summary=r["summary"], location=r["location"],
            experience_years=_f(r["experience_years"]), highest_education=r["highest_education"],
            education_degrees=degrees.get(cid, []), notice_period=r["notice_period"],
            current_status=r["current_status"], open_to_full_time=r["open_to_full_time"],
            open_to_freelance=r["open_to_freelance"], skills=skills.get(cid, []), work=work.get(cid, []),
            resume_text=resumes.get(cid), portfolio=portfolios.get(cid),
        ))
    return out
