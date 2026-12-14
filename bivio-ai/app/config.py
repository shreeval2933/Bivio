"""Service configuration, read from environment variables / bivio-ai/.env."""
from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # ── Database (same Neon Postgres as bivio-backend) ──
    database_url: str

    # ── Internal API auth (Node -> Python). Internal routes are disabled when unset.
    ai_internal_key: str | None = None

    # ── Worker ──
    worker_enabled: bool = True          # run the queue consumer inside the API process
    worker_poll_seconds: float = 2.0
    worker_max_attempts: int = 3

    # ── Embeddings ──
    # "fastembed": local ONNX model, free, no API key.
    # "hashing":   deterministic bag-of-words vectors; offline tests / baseline only.
    embedding_backend: Literal["fastembed", "hashing"] = "fastembed"
    embedding_model: str = "BAAI/bge-small-en-v1.5"

    # Cosine similarity -> 0..100 "domain" score. bge-small puts unrelated
    # professional texts around 0.55 and near-duplicates near 0.9.
    semantic_floor: float = 0.55
    semantic_ceil: float = 0.85

    # ── LLM (re-rank + explanations). "none" keeps the deterministic engine only.
    llm_provider: Literal["anthropic", "none"] = "none"
    llm_model: str = "claude-opus-5-5"
    llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    llm_max_tokens: int = 4096
    llm_timeout_seconds: float = 45.0
    llm_server_fallbacks: bool = True    # Anthropic server-side refusal fallback
    llm_max_concurrency: int = 4

    # ── Matching ──
    match_model_version: str = "hybrid-v1"
    rerank_top_n: int = 20
    rerank_max_adjustment: int = 10
    candidate_pool_limit: int = 2000     # above this, prefilter by vector similarity first
    resume_text_max_chars: int = 6000

    # ── Cache (optional). Upstash works: rediss://default:<token>@<host>:6379
    redis_url: str | None = None
    cache_ttl_seconds: int = 7 * 24 * 3600


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
