"""LLM provider adapters. The gateway talks to this interface only, so a
provider can be swapped or added without touching any feature code."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any, Protocol


class ProviderError(Exception):
    """A call failed in a way the caller should degrade around (not crash on)."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code


@dataclass
class ProviderResult:
    text: str
    input_tokens: int
    output_tokens: int
    model: str


class Provider(Protocol):
    name: str

    def complete_json(
        self, *, model: str, system: str, user: str, schema: dict[str, Any], max_tokens: int, effort: str
    ) -> ProviderResult: ...


class AnthropicProvider:
    """Claude via the official Anthropic SDK, with structured JSON output."""

    name = "anthropic"

    def __init__(self, timeout_seconds: float, server_fallbacks: bool) -> None:
        import anthropic

        self._anthropic = anthropic
        # The SDK already retries 429/5xx/connection errors with backoff
        # (max_retries); no extra retry loop here.
        self._client = anthropic.Anthropic(timeout=timeout_seconds, max_retries=2)
        self._server_fallbacks = server_fallbacks

    def complete_json(
        self, *, model: str, system: str, user: str, schema: dict[str, Any], max_tokens: int, effort: str
    ) -> ProviderResult:
        a = self._anthropic
        params: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "output_config": {"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        }
        try:
            if self._server_fallbacks:
                # On a safety decline the API re-runs the request on a fallback
                # model inside the same call instead of returning nothing.
                resp = self._client.beta.messages.create(
                    **params, betas=["server-side-fallback-2026-07-01"], fallbacks="default"
                )
            else:
                resp = self._client.messages.create(**params)
        except a.AuthenticationError as exc:
            raise ProviderError("auth", str(exc)) from exc
        except a.RateLimitError as exc:
            raise ProviderError("rate_limited", str(exc)) from exc
        except a.BadRequestError as exc:
            raise ProviderError("bad_request", str(exc)) from exc
        except a.APIStatusError as exc:
            raise ProviderError(f"http_{exc.status_code}", str(exc)) from exc
        except a.APITimeoutError as exc:
            raise ProviderError("timeout", str(exc)) from exc
        except a.APIConnectionError as exc:
            raise ProviderError("connection", str(exc)) from exc

        if resp.stop_reason == "refusal":
            raise ProviderError("refusal")
        if resp.stop_reason == "max_tokens":
            raise ProviderError("max_tokens")
        text = next((b.text for b in resp.content if b.type == "text"), None)
        if text is None:
            raise ProviderError("no_text")
        return ProviderResult(
            text=text,
            input_tokens=resp.usage.input_tokens or 0,
            output_tokens=resp.usage.output_tokens or 0,
            model=resp.model,
        )


class OpenAICompatibleProvider:
    """Any OpenAI-style /chat/completions endpoint: Google Gemini, Groq, xAI Grok.

    JSON is requested with ``response_format``. Strict ``json_schema`` mode is
    not supported by every model on these services (e.g. most Groq models), so
    on a 400 about the response format the provider switches to plain
    ``json_object`` mode for the rest of the process. The schema is always
    restated in the system prompt, and the gateway validates every answer with
    pydantic, so a model that ignores it is rejected rather than trusted.
    """

    def __init__(
        self, *, name: str, base_url: str, api_key: str, json_mode: str,
        timeout_seconds: float, max_retries: int = 2,
    ) -> None:
        import httpx

        self.name = name
        self._httpx = httpx
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        self._json_mode = json_mode
        self._timeout = timeout_seconds
        self._max_retries = max_retries

    def _response_format(self, schema: dict[str, Any]) -> dict[str, Any]:
        if self._json_mode == "json_schema":
            return {"type": "json_schema", "json_schema": {"name": "output", "schema": schema}}
        return {"type": "json_object"}

    def _post(self, body: dict[str, Any]):
        httpx = self._httpx
        for attempt in range(self._max_retries + 1):
            try:
                resp = httpx.post(self._url, headers=self._headers, json=body, timeout=self._timeout)
            except httpx.TimeoutException as exc:
                raise ProviderError("timeout", str(exc)) from exc
            except httpx.HTTPError as exc:
                raise ProviderError("connection", str(exc)) from exc
            # Free tiers rate-limit hard: honour Retry-After (capped) a couple of times.
            if resp.status_code in (429, 500, 502, 503) and attempt < self._max_retries:
                try:
                    wait = min(float(resp.headers.get("retry-after", "")), 30.0)
                except ValueError:
                    wait = 2.0 * (attempt + 1)
                time.sleep(wait)
                continue
            return resp
        return resp

    def complete_json(
        self, *, model: str, system: str, user: str, schema: dict[str, Any], max_tokens: int, effort: str
    ) -> ProviderResult:
        system_with_schema = (
            f"{system}\n\nRespond with a single JSON object only (no markdown, no prose) "
            f"that matches this JSON Schema:\n{json.dumps(schema)}"
        )
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": system_with_schema},
                {"role": "user", "content": user},
            ],
            "response_format": self._response_format(schema),
        }
        resp = self._post(body)
        if resp.status_code == 400 and self._json_mode == "json_schema" and "response_format" in resp.text:
            self._json_mode = "json_object"
            body["response_format"] = self._response_format(schema)
            resp = self._post(body)

        # Gemini answers a bad key with 400 INVALID_ARGUMENT, not 401
        bad_key = resp.status_code == 400 and re.search(r"api[_ ]?key|auth", resp.text, re.I)
        if resp.status_code in (401, 403) or bad_key:
            raise ProviderError("auth", _short(resp.text))
        if resp.status_code == 429:
            raise ProviderError("rate_limited", _short(resp.text))
        if resp.status_code == 400:
            raise ProviderError("bad_request", _short(resp.text))
        if resp.status_code >= 300:
            raise ProviderError(f"http_{resp.status_code}", _short(resp.text))

        try:
            data = resp.json()
            choice = data["choices"][0]
            text = choice["message"].get("content")
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ProviderError("bad_response", _short(resp.text)) from exc
        if choice.get("finish_reason") == "length":
            raise ProviderError("max_tokens")
        if choice.get("finish_reason") == "content_filter":
            raise ProviderError("refusal")
        if not text:
            raise ProviderError("no_text")
        usage = data.get("usage") or {}
        return ProviderResult(
            text=_strip_fences(text),
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
            model=data.get("model") or model,
        )


def _short(text: str, limit: int = 300) -> str:
    return text[:limit]


def _strip_fences(text: str) -> str:
    """Some models wrap JSON in ```json fences even in JSON mode."""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
    return t.strip()


# Presets for OpenAI-compatible services: base URL, default model, JSON mode.
# Model names change often; override with LLM_MODEL / LLM_BASE_URL if needed.
OPENAI_COMPATIBLE_PRESETS: dict[str, dict[str, str]] = {
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-2.5-flash",
        "json_mode": "json_schema",
    },
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "model": "llama-3.3-70b-versatile",
        "json_mode": "json_object",
    },
    "xai": {
        "base_url": "https://api.x.ai/v1",
        "model": "grok-3-mini",
        "json_mode": "json_schema",
    },
}
