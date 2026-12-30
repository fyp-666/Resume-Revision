"""The web page's demo endpoints: scripted models, real Phase 3 gate and Phase 4A failover / masking."""

import pytest
from fastapi.testclient import TestClient

from resume_revision import api, demo, llm_client
from resume_revision.schemas import VisionLayoutResponse


@pytest.fixture
def client(tmp_path, samples, monkeypatch):
    monkeypatch.setattr(demo, "SAMPLES_DIR", samples)
    monkeypatch.setattr(llm_client.time, "sleep", lambda s: None)
    return TestClient(api.create_app(mock=True, feedback_path=tmp_path / "feedback.jsonl"))


@pytest.mark.parametrize("name", list(demo._PHASE3_EXPECTED))
def test_phase3_scenarios_do_what_the_page_promises(client, name):
    r = client.post(f"/demo/phase3/scenario/{name}").json()
    assert r["ok"], (r["expected_status"], r["actual_status"], r["expected_block"], r["actual_block"])
    assert r["report"]["completed"] == (name != "judge_down")


def test_format_change_really_changes_the_numbers(client):
    r = client.post("/demo/phase3/scenario/format").json()
    final = next(b["final"] for b in r["report"]["bullets"] if b["bullet_id"] == r["target"])
    assert "about 1k" in final and "two to three" in final


def test_gate_on_typed_text(client):
    def gate(text):
        return client.post("/demo/phase3/gate", json={
            "original": "Processed 1,000 invoices in Excel", "rewritten": text, "facts": {"tools": ["QuickBooks"]}}).json()

    assert gate("Handled 1k invoices in Microsoft Excel")["passed"]
    bad = gate("Processed 1,000 invoices in NetSuite, 30% faster")
    assert {v["kind"] for v in bad["violations"]} == {"unknown_number", "unknown_tool"}
    assert gate("Processed 1,000 invoices for [ADD: client type] in Excel")["placeholders"][0]["hint"] == "client type"


@pytest.mark.parametrize("name,tried", [
    ("healthy", 1), ("bad_key", 2), ("quota", 2), ("overloaded", 3), ("gemini_down", 3), ("all_down", 3), ("no_fallback", 1)])
def test_failover_scenarios(client, name, tried):
    r = client.post(f"/demo/phase4/failover/{name}").json()
    assert r["ok"], (r["expected"], r["actual"])
    assert len(r["attempts"]) == tried
    assert (r["answered_by"] is None) == (name in ("all_down", "no_fallback"))


def test_masking_shows_before_and_after(client):
    r = client.get("/demo/phase4/masking/sidebar_photo").json()
    assert r["before"].startswith("data:image/png") and r["after"].startswith("data:image/png")
    assert r["before"] != r["after"] and r["redactions"]["names"]
    refused = client.get("/demo/phase4/masking/image_only").json()
    assert refused["after"] is None and "image-only" in refused["note"]


def test_samples_and_unknown_names(client, monkeypatch, tmp_path):
    assert client.get("/demo/sample/two_column").content.startswith(b"%PDF-")
    assert client.get("/demo/sample/..%2F..%2F.env").status_code in (404, 422)
    monkeypatch.setattr(demo, "SAMPLES_DIR", tmp_path)
    r = client.get("/demo/sample/two_column")
    assert r.status_code == 404 and "make_samples.py" in r.json()["detail"]


def test_status_never_contains_a_key(client, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "secret-1")
    monkeypatch.setenv("GEMINI_API_KEY_BACKUP", "secret-2")
    r = client.get("/demo/status")
    assert r.json()["has_backup_key"] and "secret" not in r.text
    other = TestClient(api.create_app(mock=True)).get("/demo/status").json()
    assert other["instance"] != r.json()["instance"]


def test_analyze_with_layout_review(client, samples):
    def analyze(**data):
        files = {"file": ("x.pdf", (samples / "sample_resume.pdf").read_bytes(), "application/pdf")}
        return client.post("/analyze", files=files, data=data).json()

    plain, seen = analyze(), analyze(vision="true")
    assert plain["reader"]["layout"]["status"] == "skipped" and plain["masked_pages"] == []
    assert seen["reader"]["layout"]["status"] == "ok" and seen["reader"]["layout"]["masked_image_paths"] == []
    assert seen["masked_pages"][0].startswith("data:image/png")


def test_layout_review_uses_the_vision_model(samples, tmp_path, monkeypatch):
    class Vision:
        asked = []

        def generate_json(self, model, prompt, schema, images=None, usage=None):
            self.asked.append((model, len(images)))
            return VisionLayoutResponse(summary="ok", issues=[])

    report, pages = api._read_upload((samples / "sample_resume.pdf").read_bytes(), (Vision(), "eyes"))
    assert Vision.asked == [("eyes", 1)] and report.layout.model == "eyes" and len(pages) == 1


def test_recent_feedback_newest_first(client):
    assert client.get("/feedback").json() == []
    for action in ("accept", "reject"):
        client.post("/feedback", json={
            "resume_id": "resume_0a0c662d34ff", "bullet_id": "b1", "original_bullet": "a", "rewritten_bullet": "b",
            "user_action": action, "grader_scores": [1, 2], "verified_fact_list": {},
            "grader_models_used": ["g-a", "g-b"], "rewriter_model_used": "r", "judge_model_used": "j",
            "prompt_version": "0123abcd", "rewrite_status": "accepted"})
    assert [r["user_action"] for r in client.get("/feedback").json()] == ["reject", "accept"]
    assert len(client.get("/feedback?limit=1").json()) == 1


def test_only_the_local_page_may_call(client):
    def origin(o):
        return client.get("/health", headers={"Origin": o}).headers.get("access-control-allow-origin")

    assert origin("http://127.0.0.1:3000") and origin("http://localhost:3000")
    assert origin("https://example.com") is None
    assert client.get("/health", headers={"Host": "evil.example"}).status_code == 400


@pytest.fixture
def live(monkeypatch):
    """Fake Gemini and OpenAI: only keys starting with "good" work."""
    class Provider:
        def __init__(self, api_key=None, *a, **kw):
            self.key = api_key

        def generate_json(self, model, prompt, schema, images=None, usage=None):
            if not self.key.startswith("good"):
                e = RuntimeError("API key not valid (good-1)")
                e.code = 400
                raise e
            return schema(rewritten="Cleaned data")

    monkeypatch.setattr(llm_client, "GeminiClient", type("G", (Provider,), {"provider": "gemini"}))
    monkeypatch.setattr(llm_client, "OpenAIClient", type("O", (Provider,), {"provider": "openai"}))
    for i, name in enumerate(["GEMINI_API_KEY", "GEMINI_API_KEY_BACKUP", "OPENAI_API_KEY"], 1):
        monkeypatch.setenv(name, f"good-{i}")


@pytest.mark.parametrize("name,slots", [
    ("healthy", ["primary"]), ("bad_key", ["primary", "backup"]), ("gemini_down", ["primary", "backup", "openai"])])
def test_live_switch_goes_to_the_next_working_key(client, live, name, slots):
    r = client.post("/demo/phase4/live", json={"scenario": name})
    body = r.json()
    assert body["ok"] and [a["key_slot"] for a in body["attempts"]] == slots
    assert body["answered_by"]["fallback_triggered"] == (name != "healthy") and body["rewritten"] == "Cleaned data"
    assert body["answered_by"]["provider_used"] == ("openai" if name == "gemini_down" else "gemini")
    assert "good-" not in r.text


def test_live_switch_never_spends_openai_balance_unasked(client, live, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY_BACKUP", "expired")
    r = client.post("/demo/phase4/live", json={"scenario": "bad_key"}).json()
    assert not r["ok"] and r["answered_by"] is None and [a["key_slot"] for a in r["attempts"]] == ["primary", "backup"]


def test_live_switch_names_the_missing_key(client, live, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")
    assert client.post("/demo/phase4/live", json={"scenario": "bad_key"}).json()["ok"]
    r = client.post("/demo/phase4/live", json={"scenario": "gemini_down"})
    assert r.status_code == 503 and "OPENAI_API_KEY" in r.json()["detail"]
