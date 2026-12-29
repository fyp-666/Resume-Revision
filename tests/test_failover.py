"""[C8] failover: primary → Layer 1 (backup key) → Layer 2 (backup model). Offline."""

import logging

import pytest
from google.genai import errors

from resume_revision import llm_client
from resume_revision.config import Settings
from resume_revision.grading import PanelMember, grade_resume
from resume_revision.grading.mock import MockClient
from resume_revision.llm_client import AllLayersFailed, FailoverClient, build_clients
from resume_revision.reader import read_resume
from resume_revision.schemas import VisionLayoutResponse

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


def test_429_goes_through_layer_1_then_layer_2():
    p, b = Fake({"big": err(429)}), Fake({"big": err(429)})
    assert call(FailoverClient([("primary", p), ("backup", b)], ["small"])) == ("small", "primary", True)
    assert (p.asked, b.asked) == (["big", "small"], ["big"])


@pytest.mark.parametrize("e", [err(503), err(504), err(404), TimeoutError("slow"), ValueError("malformed JSON")])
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
