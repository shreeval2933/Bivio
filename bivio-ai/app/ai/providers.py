"""LLM provider adapters. The gateway talks to this interface only, so a
provider can be swapped or added without touching any feature code."""
from __future__ import annotations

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
