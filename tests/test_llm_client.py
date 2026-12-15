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
