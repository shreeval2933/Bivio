"""Service configuration, read from environment variables / bivio-ai/.env."""
from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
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
    # anthropic:            Claude via the Anthropic SDK (`ant auth login` or ANTHROPIC_API_KEY)
    # gemini / groq / xai:  OpenAI-compatible APIs with a free tier; set LLM_API_KEY
    # openai_compatible:    any other OpenAI-style endpoint; set LLM_BASE_URL + LLM_MODEL
    llm_provider: Literal["anthropic", "gemini", "groq", "xai", "openai_compatible", "none"] = "none"
    llm_model: str | None = None         # empty = the provider's default (see resolved_llm_model)
    llm_api_key: SecretStr | None = None # gemini / groq / xai / openai_compatible
    llm_base_url: str | None = None      # override the preset URL
    llm_json_mode: Literal["json_schema", "json_object"] | None = None
    llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"   # Anthropic only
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

    # ── Résumé parsing (rule-based, no LLM) ──
    # Folder where bivio-backend saves uploads (same machine). Unset = disabled.
    resume_upload_dir: str | None = None
    # Comma-separated URL prefixes allowed to be fetched (e.g. a storage bucket).
    resume_url_prefixes: str | None = None
    resume_max_bytes: int = 5 * 1024 * 1024
    resume_parse_timeout_seconds: float = 30.0

    # ── Cache (optional). Upstash works: rediss://default:<token>@<host>:6379
    redis_url: str | None = None
    cache_ttl_seconds: int = 7 * 24 * 3600


    @property
    def resolved_llm_model(self) -> str:
        if self.llm_model:
            return self.llm_model
        if self.llm_provider == "anthropic":
            return "claude-opus-5-5"
        from app.ai.providers import OPENAI_COMPATIBLE_PRESETS

        return OPENAI_COMPATIBLE_PRESETS.get(self.llm_provider, {}).get("model", "")


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
