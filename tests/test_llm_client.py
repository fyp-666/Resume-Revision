from types import SimpleNamespace

import pytest
from google.genai import errors

from resume_revision import llm_client
from resume_revision.llm_client import GeminiClient
from resume_revision.schemas import VisionLayoutResponse

OK = SimpleNamespace(text='```json\n{"summary": "fine", "issues": []}\n```')


def _client(monkeypatch, outcomes):
    monkeypatch.setattr(llm_client.time, "sleep", lambda s: None)
    c = GeminiClient(api_key="test-key-not-real")
    calls = iter(outcomes)

    def fake(**kw):
        o = next(calls)
        if isinstance(o, Exception):
            raise o
        return o

    c._client = SimpleNamespace(models=SimpleNamespace(generate_content=fake))
    return c


def _err(code):
    return errors.APIError(code, {"error": {"code": code, "message": "x", "status": "X"}})


def test_retries_transient_503_then_succeeds(monkeypatch):
    c = _client(monkeypatch, [_err(503), _err(503), OK])
    assert c.generate_json("m", "p", VisionLayoutResponse).summary == "fine"


def test_gives_up_after_retries(monkeypatch):
    c = _client(monkeypatch, [_err(503)] * 3)
    with pytest.raises(errors.APIError):
        c.generate_json("m", "p", VisionLayoutResponse)


def test_quota_429_is_not_retried(monkeypatch):
    c = _client(monkeypatch, [_err(429), OK])
    with pytest.raises(errors.APIError):
        c.generate_json("m", "p", VisionLayoutResponse)


def test_usage_is_reported_when_asked(monkeypatch):
    resp = SimpleNamespace(text=OK.text, usage_metadata=SimpleNamespace(
        prompt_token_count=1200, cached_content_token_count=1024, candidates_token_count=50))
    c = _client(monkeypatch, [resp])
    usage = []
    c.generate_json("m", "p", VisionLayoutResponse, usage=usage)
    assert (usage[0].prompt_tokens, usage[0].cached_tokens, usage[0].output_tokens) == (1200, 1024, 50)
