"""[C8] failover: primary → Layer 1 (backup key) → Layer 2 (backup model) → Layer 3 (OpenAI). Offline."""

import json
import logging

import httpx2
import pytest
from google.genai import errors

from resume_revision import llm_client
from resume_revision.config import Settings
from resume_revision.grading import PanelMember, grade_resume
from resume_revision.grading.mock import MockClient
from resume_revision.llm_client import AllLayersFailed, FailoverClient, OpenAIClient, OpenAIError, build_clients, strict_schema
from resume_revision.reader import read_resume
from resume_revision.schemas import LlmGradingResponse, LlmJudgeResponse, LlmRewriteResponse, VisionLayoutResponse

@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(llm_client.time, "sleep", lambda s: None)


OK = VisionLayoutResponse(summary="fine", issues=[])


def err(code, msg="x"):
    return errors.APIError(code, {"error": {"code": code, "message": msg, "status": "X"}})


class Fake:
    """Answers unless (model) is listed in `fail`; records every model it was asked for."""

    provider = "gemini"

    def __init__(self, fail=None):
        self.fail, self.asked = fail or {}, []

    def generate_json(self, model, prompt, schema, images=None, usage=None):
        self.asked.append(model)
        if model in self.fail:
            raise self.fail[model]
        return OK


def call(client):
    usage = []
    client.generate_json("big", "p", VisionLayoutResponse, usage=usage)
    u = usage[0]
    return u.model_used, u.key_slot, u.fallback_triggered


def test_primary_answers_without_fallback():
    p, b = Fake(), Fake()
    assert call(FailoverClient([("primary", p), ("backup", b)], ["small"])) == ("big", "primary", False)
    assert b.asked == []


@pytest.mark.parametrize("e", [err(400, "API key not valid. Please pass a valid API key."), err(401), err(403)])
def test_layer1_bad_key_uses_backup_key_and_drops_the_bad_one(e):
    p, b = Fake({"big": e, "small": e}), Fake()
    c = FailoverClient([("primary", p), ("backup", b)], ["small"])
    assert call(c) == ("big", "backup", True)
    call(c)
    assert p.asked == ["big"]  # not tried again within the request


def test_429_never_moves_to_the_backup_key():
    p, b = Fake({"big": err(429), "small": err(429)}), Fake()
    with pytest.raises(AllLayersFailed):
        call(FailoverClient([("primary", p), ("backup", b)], ["small"]))
    assert (p.asked, b.asked) == (["big", "small"], [])


@pytest.mark.parametrize("e", [err(429), err(503), err(504), err(404), TimeoutError("slow"), ValueError("malformed JSON")])
def test_layer2_model_trouble_skips_the_backup_key(e):
    p, b = Fake({"big": e}), Fake({"big": e})
    assert call(FailoverClient([("primary", p), ("backup", b)], ["small"])) == ("small", "primary", True)
    assert b.asked == []


def test_allow_fallback_false_stops_immediately():
    p, b = Fake({"big": err(429)}), Fake()
    c = FailoverClient([("primary", p), ("backup", b)], ["small"], allow_fallback=False)
    with pytest.raises(AllLayersFailed, match="Fallback is off.*429"):
        call(c)
    assert (p.asked, b.asked) == (["big"], [])


def test_everything_down_lists_every_attempt_and_logs(caplog):
    caplog.set_level(logging.INFO)
    c = FailoverClient([("primary", Fake({"big": err(503), "small": err(429)}))], ["small"])
    with pytest.raises(AllLayersFailed) as e:
        call(c)
    assert "big (primary key)" in str(e.value) and "small (primary key)" in str(e.value)
    call(FailoverClient([("primary", Fake({"big": err(503)}))], ["small"]))
    assert "provider_used=gemini model_used=small key_slot=primary fallback_triggered=True" in caplog.text


def settings(**kw):
    return Settings(**{**dict(grader_model_a="a", grader_model_b="b", vision_model="v", rewriter_model="r",
                              judge_model="j", has_api_key=True, grader_b_backups=("b2",), judge_backups=("j2",)), **kw})


@pytest.fixture
def made(monkeypatch):
    calls = []
    monkeypatch.setattr(llm_client, "load_dotenv", lambda: None)
    monkeypatch.setattr(llm_client, "GeminiClient", lambda **kw: calls.append(kw) or Fake())
    monkeypatch.delenv("GEMINI_API_KEY_BACKUP", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    return calls


def test_build_clients_fast_with_backups_patient_without(made, monkeypatch):
    c = build_clients(settings())
    assert made == [{"timeout_s": 30.0, "retry_delays": ()}] and c["judge"].backup_models == ["j2"]
    made.clear()
    monkeypatch.setenv("GEMINI_API_KEY_BACKUP", "k2")
    assert [slot for slot, _ in build_clients(settings())["judge"].keys] == ["primary", "backup"]
    made.clear()
    locked = build_clients(settings(), allow_fallback=False)["judge"]
    assert made == [{}] and len(locked.keys) == 1 and not locked.allow_fallback


@pytest.mark.parametrize("bad", [{"judge_backups": ("r",)}, {"rewriter_backups": ("j2",)}, {"grader_b_backups": ("a",)}])
def test_independent_roles_may_never_share_a_model(made, bad):
    with pytest.raises(ValueError, match="independent"):
        build_clients(settings(**bad))


def test_panel_votes_name_the_model_that_really_graded(samples):
    class Down(MockClient):
        def generate_json(self, model, *a, **kw):
            if model == "b":
                raise err(503)
            return super().generate_json(model, *a, **kw)

    report = read_resume(samples / "sample_resume.pdf")
    g = grade_resume(report, [PanelMember("a", MockClient()), PanelMember("b", FailoverClient([("primary", Down())], ["b2"]))])
    assert g.panel == ["a", "b"] and g.panel_complete
    assert {v.model for b in g.bullets for v in b.votes} == {"a", "b2"}
    assert [(c.model_used, c.fallback_triggered) for c in g.timing.calls] == [(None, False), ("b2", True)]


def test_second_round_when_every_model_was_briefly_busy():
    class Busy(Fake):
        busy_for = 2

        def generate_json(self, model, *a, **kw):
            if model == "big" and self.asked.count("big") == self.busy_for:
                self.fail = {k: v for k, v in self.fail.items() if k != "big"}
            return super().generate_json(model, *a, **kw)

    p = Busy({"big": err(503), "small": err(429)})
    assert call(FailoverClient([("primary", p)], ["small"])) == ("big", "primary", False)
    assert p.asked == ["big", "big", "small", "big"]  # quick retry, backup, second round without the 429 model

    p = Busy({"big": err(503)})
    p.busy_for = 1
    assert call(FailoverClient([("primary", p)], ["small"])) == ("big", "primary", False)
    assert p.asked == ["big", "big"]  # the quick retry was enough: no fallback


def test_no_second_round_after_a_slow_first_round(monkeypatch):
    monkeypatch.setattr(llm_client, "SECOND_ROUND_WITHIN_S", -1)
    p = Fake({"big": err(503)})
    with pytest.raises(AllLayersFailed):
        call(FailoverClient([("primary", p)]))
    assert p.asked == ["big", "big"]


def test_layer3_answers_only_when_all_of_gemini_failed():
    openai = Fake()
    openai.provider = "openai"
    last = ("gpt", "openai", openai)
    assert call(FailoverClient([("primary", Fake({"big": err(503)}))], ["small"], last_resort=last)) == ("small", "primary", True)
    assert openai.asked == []
    down = FailoverClient([("primary", Fake({"big": err(429), "small": err(429)}))], ["small"], last_resort=last)
    usage = []
    down.generate_json("big", "p", VisionLayoutResponse, usage=usage)
    assert (usage[0].provider_used, usage[0].model_used, usage[0].fallback_triggered) == ("openai", "gpt", True)


def test_layer3_is_built_with_two_models_and_only_with_a_key(made, monkeypatch):
    s = settings(openai_model="gpt-a", openai_model_b="gpt-b")
    assert build_clients(s)["judge"].last_resort is None
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    c = build_clients(s)
    assert {role: x.last_resort[0] for role, x in c.items()} == {
        "grader_a": "gpt-a", "grader_b": "gpt-b", "rewriter": "gpt-a", "judge": "gpt-b", "vision": "gpt-a"}
    assert build_clients(s, allow_fallback=False)["judge"].last_resort is None
    with pytest.raises(ValueError, match="independent"):
        build_clients(settings(openai_model="gpt-a", openai_model_b="gpt-a"))


def openai_client(status, body, seen=None):
    def handle(request):
        if seen is not None:
            seen.append(json.loads(request.content))
        return httpx2.Response(status, json=body)

    return OpenAIClient("sk-test", transport=httpx2.MockTransport(handle))


def answer(*parts, status="completed"):
    return {"status": status, "usage": {"input_tokens": 9, "output_tokens": 4},
            "output": [{"type": "reasoning"}, {"type": "message", "content": list(parts)}]}


def test_openai_request_and_answer():
    seen, usage = [], []
    c = openai_client(200, answer({"type": "output_text", "text": OK.model_dump_json()}), seen)
    assert c.generate_json("gpt", "p", VisionLayoutResponse, images=[b"x"], usage=usage) == OK
    assert (usage[0].prompt_tokens, usage[0].output_tokens) == (9, 4)
    assert seen[0]["store"] is False and seen[0]["text"]["format"]["strict"] is True
    assert [p["type"] for p in seen[0]["input"][0]["content"]] == ["input_text", "input_image"]


def test_openai_problems_become_errors_without_the_key():
    with pytest.raises(OpenAIError) as e:
        openai_client(401, {"error": {"message": "Incorrect API key provided: sk-ab**yz."}}).generate_json("gpt", "p", VisionLayoutResponse)
    assert e.value.code == 401 and "sk-" not in str(e.value)
    for body in (answer({"type": "refusal", "refusal": "no"}), answer(status="incomplete")):
        with pytest.raises(ValueError, match="no complete answer"):
            openai_client(200, body).generate_json("gpt", "p", VisionLayoutResponse)


@pytest.mark.parametrize("schema", [LlmGradingResponse, LlmRewriteResponse, LlmJudgeResponse, VisionLayoutResponse])
def test_strict_schema_requires_every_field(schema):
    def check(node):
        if isinstance(node, list):
            return [check(x) for x in node]
        if isinstance(node, dict):
            assert "$ref" not in node or len(node) == 1
            if "properties" in node:
                assert node["required"] == list(node["properties"]) and node["additionalProperties"] is False
            [check(v) for v in node.values()]

    check(strict_schema(schema.model_json_schema()))
