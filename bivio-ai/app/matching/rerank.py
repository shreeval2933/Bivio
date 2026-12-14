"""Stage 3 — LLM re-rank of the top candidates, with explanations.

Only the top N (default 20) by deterministic score are sent: that is where
nuance changes a recruiter's decision, and it keeps cost and latency bounded
no matter how many people applied. The LLM can move a score by at most
±rerank_max_adjustment points; it cannot override hard filters or weights.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pydantic import BaseModel, Field

from app.ai.gateway import AIGateway
from app.config import get_settings
from app.matching.models import Job

log = logging.getLogger(__name__)

PROMPT_VERSION = "match_explain_v1"
SYSTEM_PROMPT = (Path(__file__).resolve().parent.parent / "prompts" / f"{PROMPT_VERSION}.md").read_text("utf-8")
FEATURE = "match_explain"

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "adjustment": {"type": "integer", "description": "Change to the matcher score, from -10 to 10."},
        "strengths": {"type": "array", "items": {"type": "string"}, "description": "Up to 3 strengths."},
        "gaps": {"type": "array", "items": {"type": "string"}, "description": "Up to 3 gaps."},
        "summary": {"type": "string", "description": "One sentence for the recruiter."},
    },
    "required": ["adjustment", "strengths", "gaps", "summary"],
    "additionalProperties": False,
}


class RerankOutput(BaseModel):
    adjustment: int
    strengths: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    summary: str = ""


def build_user_message(job: Job, job_doc: str, candidate_doc: str, base_score: float,
                       factor_scores: dict[str, float]) -> str:
    factors = "\n".join(f"- {name}: {score:.0f}/100" for name, score in factor_scores.items())
    return (
        f"<job>\n{job_doc}\n</job>\n\n"
        f"<candidate_profile>\n{candidate_doc}\n</candidate_profile>\n\n"
        f"<matcher>\nScore: {base_score:.1f}/100\nFactor scores:\n{factors}\n</matcher>\n\n"
        "Return the adjustment, strengths, gaps and summary."
    )


def _clean(out: RerankOutput, max_adj: int) -> dict:
    trim = lambda items: [s.strip()[:140] for s in items if s and s.strip()][:3]  # noqa: E731
    return {
        "adjustment": max(-max_adj, min(max_adj, int(out.adjustment))),
        "strengths": trim(out.strengths),
        "gaps": trim(out.gaps),
        "summary": out.summary.strip()[:300],
    }


def rerank(gateway: AIGateway, job: Job, job_doc: str, items: list[dict]) -> dict[str, dict]:
    """items: [{candidate_id, candidate_doc, base_score, factor_scores}] -> {candidate_id: llm result}.
    Candidates whose call failed are simply absent (they keep the rules explanation)."""
    if not gateway.enabled or not items:
        return {}
    s = get_settings()

    def one(item: dict) -> tuple[str, dict | None]:
        res = gateway.complete_json(
            feature=FEATURE,
            prompt_version=PROMPT_VERSION,
            system=SYSTEM_PROMPT,
            user=build_user_message(job, job_doc, item["candidate_doc"], item["base_score"], item["factor_scores"]),
            output_model=RerankOutput,
            schema=OUTPUT_SCHEMA,
        )
        if res is None:
            return item["candidate_id"], None
        cleaned = _clean(res.output, s.rerank_max_adjustment)  # type: ignore[arg-type]
        cleaned.update({"model": res.model, "cached": res.cached, "promptVersion": PROMPT_VERSION})
        return item["candidate_id"], cleaned

    with ThreadPoolExecutor(max_workers=max(1, s.llm_max_concurrency)) as pool:
        results = list(pool.map(one, items))
    return {cid: r for cid, r in results if r is not None}
