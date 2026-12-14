"""AI gateway: the only place feature code calls an LLM through.

One call path gives every feature the same guarantees:
  - kill switch per feature (platform_settings, no deploy needed)
  - PII redaction of the user content
  - response cache (Redis or in-process)
  - validated, schema-shaped output (pydantic) — invalid output is rejected
  - cost / token / latency logging per feature in ai_usage
  - graceful degradation: any failure returns None and the feature falls back
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.ai.cache import get_cache
from app.ai.providers import (
    OPENAI_COMPATIBLE_PRESETS,
    AnthropicProvider,
    OpenAICompatibleProvider,
    Provider,
    ProviderError,
)
from app.ai.redaction import redact
from app.config import get_settings

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

# USD per 1M tokens (input, output). Used for the per-feature cost estimate.
PRICES_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.00, 40.00),
}


@dataclass
class GatewayResult:
    output: BaseModel
    cached: bool
    model: str


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    inp, out = PRICES_PER_MTOK.get(model, (0.0, 0.0))
    return (input_tokens * inp + output_tokens * out) / 1_000_000


class AIGateway:
    def __init__(self, provider: Provider | None, model: str, usage_sink=None) -> None:
        self.provider = provider
        self.model = model
        self._usage_sink = usage_sink if usage_sink is not None else _log_usage_to_db
        self._flags: dict[str, tuple[float, bool]] = {}

    @property
    def enabled(self) -> bool:
        return self.provider is not None

    # ── kill switch ─────────────────────────────────────────────────────────
    def feature_enabled(self, feature: str) -> bool:
        """platform_settings key AI_<FEATURE>_ENABLED = 'false' turns a feature off."""
        now = time.time()
        cached = self._flags.get(feature)
        if cached and cached[0] > now:
            return cached[1]
        enabled = True
        try:
            from app.db import connection

            with connection() as conn:
                row = conn.execute(
                    "SELECT value FROM platform_settings WHERE key = %s", (f"AI_{feature.upper()}_ENABLED",)
                ).fetchone()
            if row and str(row["value"]).strip().lower() in {"false", "0", "off", "no"}:
                enabled = False
        except Exception as exc:  # settings unreachable -> keep feature on
            log.warning("feature flag lookup failed for %s: %s", feature, exc)
        self._flags[feature] = (now + 60, enabled)
        return enabled

    # ── main entry point ────────────────────────────────────────────────────
    def complete_json(
        self,
        *,
        feature: str,
        prompt_version: str,
        system: str,
        user: str,
        output_model: type[T],
        schema: dict[str, Any],
        max_tokens: int | None = None,
        user_id: str | None = None,
    ) -> GatewayResult | None:
        if self.provider is None or not self.feature_enabled(feature):
            return None

        s = get_settings()
        safe_user = redact(user)
        key = "ai:" + hashlib.sha256(
            f"{feature}|{prompt_version}|{self.model}|{system}|{safe_user}".encode()
        ).hexdigest()

        cache = get_cache()
        hit = cache.get(key)
        if hit is not None:
            try:
                return GatewayResult(output_model.model_validate_json(hit), cached=True, model=self.model)
            except ValidationError:
                pass  # stale shape after a schema change: call again

        started = time.perf_counter()
        try:
            result = self.provider.complete_json(
                model=self.model, system=system, user=safe_user, schema=schema,
                max_tokens=max_tokens or s.llm_max_tokens, effort=s.llm_effort,
            )
        except ProviderError as exc:
            self._record(feature, prompt_version, started, 0, 0, False, exc.code, user_id)
            log.warning("[%s] LLM call failed: %s", feature, exc)
            return None

        try:
            parsed = output_model.model_validate(json.loads(result.text))
        except (json.JSONDecodeError, ValidationError) as exc:
            self._record(feature, prompt_version, started, result.input_tokens, result.output_tokens,
                         False, "invalid_output", user_id, result.model)
            log.warning("[%s] invalid LLM output: %s", feature, exc)
            return None

        self._record(feature, prompt_version, started, result.input_tokens, result.output_tokens,
                     True, None, user_id, result.model)
        cache.set(key, parsed.model_dump_json(), s.cache_ttl_seconds)
        return GatewayResult(parsed, cached=False, model=result.model)

    def _record(self, feature, prompt_version, started, inp, out, success, error_code, user_id, model=None):
        model = model or self.model
        row = {
            "feature": feature, "provider": self.provider.name if self.provider else "none", "model": model,
            "prompt_version": prompt_version, "input_tokens": inp, "output_tokens": out,
            "cost_usd": estimate_cost_usd(model, inp, out),
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "success": success, "error_code": error_code, "user_id": user_id,
        }
        try:
            self._usage_sink(row)
        except Exception as exc:  # usage logging must never break the feature
            log.warning("usage logging failed: %s", exc)


def _log_usage_to_db(row: dict) -> None:
    from app.db import connection

    with connection() as conn:
        conn.execute(
            """INSERT INTO ai_usage (id, feature, provider, model, prompt_version, input_tokens, output_tokens,
                                     cost_usd, latency_ms, success, cached, error_code, user_id, created_at)
               VALUES (gen_random_uuid(), %(feature)s, %(provider)s, %(model)s, %(prompt_version)s,
                       %(input_tokens)s, %(output_tokens)s, %(cost_usd)s, %(latency_ms)s, %(success)s, false,
                       %(error_code)s, %(user_id)s, now() AT TIME ZONE 'UTC')""",
            row,
        )


_gateway: AIGateway | None = None


def build_provider(s) -> Provider | None:
    """Pick the LLM provider from settings. A misconfiguration disables the
    LLM path (rules-only scoring keeps working) instead of crashing the service."""
    if s.llm_provider == "none":
        return None
    if s.llm_provider == "anthropic":
        return AnthropicProvider(s.llm_timeout_seconds, s.llm_server_fallbacks)

    preset = OPENAI_COMPATIBLE_PRESETS.get(s.llm_provider, {})
    base_url = s.llm_base_url or preset.get("base_url")
    api_key = s.llm_api_key.get_secret_value() if s.llm_api_key else None
    if not base_url or not api_key or not s.resolved_llm_model:
        log.error("LLM_PROVIDER=%s needs LLM_API_KEY%s; LLM path disabled", s.llm_provider,
                  "" if preset else ", LLM_BASE_URL and LLM_MODEL")
        return None
    return OpenAICompatibleProvider(
        name=s.llm_provider, base_url=base_url, api_key=api_key,
        json_mode=s.llm_json_mode or preset.get("json_mode", "json_object"),
        timeout_seconds=s.llm_timeout_seconds,
    )


def get_gateway() -> AIGateway:
    global _gateway
    if _gateway is None:
        s = get_settings()
        _gateway = AIGateway(build_provider(s), s.resolved_llm_model)
    return _gateway
