"""OpenAI-compatible provider (Gemini / Groq / xAI) against fake HTTP responses."""
import json

import httpx
import pytest

from app.ai.gateway import build_provider
from app.ai.providers import OpenAICompatibleProvider, ProviderError
from app.config import Settings

SCHEMA = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"]}


def _resp(status, payload):
    return httpx.Response(status, json=payload, request=httpx.Request("POST", "https://x/chat/completions"))


def _ok(text, finish="stop"):
    return _resp(200, {"model": "m", "choices": [{"message": {"content": text}, "finish_reason": finish}],
                       "usage": {"prompt_tokens": 11, "completion_tokens": 3}})


def _provider(json_mode="json_schema"):
    return OpenAICompatibleProvider(name="gemini", base_url="https://x/", api_key="k",
                                    json_mode=json_mode, timeout_seconds=5)


def _call(p):
    return p.complete_json(model="m", system="s", user="u", schema=SCHEMA, max_tokens=100, effort="low")


def test_parses_json_and_usage(monkeypatch):
    sent = []
    monkeypatch.setattr(httpx, "post", lambda url, **kw: sent.append(kw) or _ok('```json\n{"a": 1}\n```'))
    r = _call(_provider())
    assert json.loads(r.text) == {"a": 1} and (r.input_tokens, r.output_tokens) == (11, 3)
    assert sent[0]["json"]["response_format"]["type"] == "json_schema"
    assert sent[0]["headers"]["Authorization"] == "Bearer k"


def test_falls_back_to_json_object_when_schema_mode_unsupported(monkeypatch):
    calls = []

    def post(url, **kw):
        calls.append(kw["json"]["response_format"]["type"])
        if len(calls) == 1:
            return _resp(400, {"error": {"message": "response_format json_schema not supported"}})
        return _ok('{"a": 2}')

    monkeypatch.setattr(httpx, "post", post)
    p = _provider()
    assert json.loads(_call(p).text) == {"a": 2}
    assert calls == ["json_schema", "json_object"]
    _call(p)                                # remembered for later calls
    assert calls[-1] == "json_object"


@pytest.mark.parametrize("status,code", [(401, "auth"), (403, "auth"), (400, "bad_request")])
def test_http_errors_map_to_provider_errors(monkeypatch, status, code):
    monkeypatch.setattr(httpx, "post", lambda url, **kw: _resp(status, {"error": "x"}))
    with pytest.raises(ProviderError) as e:
        _call(_provider("json_object"))
    assert e.value.code == code


def test_rate_limit_retries_then_succeeds(monkeypatch):
    import app.ai.providers as prov
    monkeypatch.setattr(prov.time, "sleep", lambda s: None)
    seq = iter([_resp(429, {}), _ok('{"a": 3}')])
    monkeypatch.setattr(httpx, "post", lambda url, **kw: next(seq))
    assert json.loads(_call(_provider()).text) == {"a": 3}


def test_truncated_output_is_an_error(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda url, **kw: _ok('{"a":', finish="length"))
    with pytest.raises(ProviderError) as e:
        _call(_provider())
    assert e.value.code == "max_tokens"


def test_build_provider_presets_and_missing_key():
    base = dict(database_url="postgresql://x", _env_file=None)
    assert build_provider(Settings(**base, llm_provider="none")) is None
    assert build_provider(Settings(**base, llm_provider="groq")) is None          # no key: LLM off, no crash
    s = Settings(**base, llm_provider="groq", llm_api_key="k")
    p = build_provider(s)
    assert p.name == "groq" and "api.groq.com" in p._url and s.resolved_llm_model == "llama-3.3-70b-versatile"
    assert Settings(**base, llm_provider="gemini").resolved_llm_model == "gemini-2.5-flash"
    assert Settings(**base, llm_provider="gemini", llm_model="gemini-2.0-flash").resolved_llm_model == "gemini-2.0-flash"
