"""bivio-ai — FastAPI service hosting the AI features and the queue worker.

Run:  uvicorn app.main:app --port 8000
"""
from __future__ import annotations

import logging
import secrets
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.concurrency import run_in_threadpool

from app.config import get_settings
from app.db import close_pool, connection
from app.matching import pipeline
from app.worker import Worker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
worker = Worker()


@asynccontextmanager
async def lifespan(_: FastAPI):
    if get_settings().worker_enabled:
        worker.start()
    yield
    worker.stop()
    close_pool()


app = FastAPI(title="bivio-ai", version="0.1.0", lifespan=lifespan)


def require_internal_key(x_internal_key: str | None = Header(default=None)) -> None:
    """Internal routes are for bivio-backend and operators only."""
    expected = get_settings().ai_internal_key
    if not expected:
        raise HTTPException(403, "Internal API disabled: set AI_INTERNAL_KEY")
    if not x_internal_key or not secrets.compare_digest(x_internal_key, expected):
        raise HTTPException(401, "Invalid internal key")


@app.get("/health")
def health() -> dict:
    s = get_settings()
    db_ok = True
    try:
        with connection() as conn:
            conn.execute("SELECT 1")
    except Exception:
        db_ok = False
    return {
        "status": "ok" if db_ok else "degraded",
        "db": db_ok,
        "worker": worker.running,
        "embeddingBackend": s.embedding_backend,
        "llmProvider": s.llm_provider,
        "modelVersion": s.match_model_version,
    }


@app.post("/internal/match/jobs/{job_id}", dependencies=[Depends(require_internal_key)])
async def score_job(job_id: str) -> dict:
    return await run_in_threadpool(pipeline.score_job, job_id)


@app.post("/internal/match/candidates/{candidate_id}", dependencies=[Depends(require_internal_key)])
async def score_candidate(candidate_id: str) -> dict:
    return await run_in_threadpool(pipeline.score_candidate, candidate_id)


@app.get("/internal/match/jobs/{job_id}/preview", dependencies=[Depends(require_internal_key)])
async def preview_job(job_id: str, limit: int = 10, llm: bool = False) -> dict:
    """Dry run: the ranking the engine would write, without writing it."""
    return await run_in_threadpool(pipeline.preview_job, job_id, min(max(limit, 1), 100), llm)
