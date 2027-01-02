"""Phase 4A REST layer, offline (mock models)."""

import json

import pymupdf
import pytest
from fastapi.testclient import TestClient

from resume_revision import api
from resume_revision.grading import PanelMember
from resume_revision.grading.mock import MockClient
from resume_revision.rewrite import ModelRole
from resume_revision.rewrite.mock import MockRewriteClient


@pytest.fixture
def log_file(tmp_path):
    return tmp_path / "feedback.jsonl"


@pytest.fixture
def client(log_file):
    return TestClient(api.create_app(mock=True, feedback_path=log_file))


def _upload(client, path, name="Jane_Doe.pdf", **data):
    return client.post("/analyze", files={"file": (name, path.read_bytes(), "application/pdf")}, data=data)


def _event(**kw):
    return {"resume_id": "resume_0a0c662d34ff", "bullet_id": "b1", "original_bullet": "Helped build a tool",
            "rewritten_bullet": "Supported building a tool", "user_action": "accept", "grader_scores": [2, 1],
            "verified_fact_list": {"tools": ["Python"], "metrics": [], "projects": []}, "grader_models_used": ["g-a", "g-b"],
            "rewriter_model_used": "r", "judge_model_used": "j", "prompt_version": "0123abcd",
            "rewrite_status": "accepted", **kw}


def test_health(client):
    assert client.get("/health").json() == {"status": "ok", "mode": "mock"}


def test_analyze_then_rewrite_on_a_restarted_server(client, samples, log_file):
    r = _upload(client, samples / "sample_resume.pdf", jd="Backend engineer")
    assert r.status_code == 200
    body = r.json()
    assert body["reader"]["resume_id"] == body["grading"]["resume_id"]
    assert body["grading"]["panel_complete"] and body["grading"]["jd_provided"]
    assert any(b["needs_rewrite"] for b in body["grading"]["bullets"])
    for secret in ["jane", "doe", "example.com", "123-4567"]:
        assert secret not in r.text.lower()

    fresh = TestClient(api.create_app(mock=True, feedback_path=log_file))  # no shared state with `client`
    rw = fresh.post("/rewrite", json={"grading": body["grading"]}).json()
    assert rw["completed"] and rw["resume_id"] == body["grading"]["resume_id"]
    assert {b["bullet_id"] for b in rw["bullets"]} == {
        b["bullet_id"] for b in body["grading"]["bullets"] if b["needs_rewrite"]}


def test_rejects_bad_uploads(client, samples, tmp_path, monkeypatch):
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    monkeypatch.setattr(api.tempfile, "tempdir", str(scratch))

    def post(data):
        return client.post("/analyze", files={"file": ("x.pdf", data, "application/pdf")}).status_code

    assert post(b"hello") == 415
    assert post(b"%PDF-1.7 broken") == 422
    locked = tmp_path / "locked.pdf"
    with pymupdf.open(samples / "sample_resume.pdf") as d:
        d.save(locked, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="pw")
    assert post(locked.read_bytes()) == 422
    monkeypatch.setattr(api, "MAX_PDF_BYTES", 100)
    assert post((samples / "sample_resume.pdf").read_bytes()) == 413
    assert client.post("/analyze").status_code == 422
    assert not list(scratch.glob("resume_*"))  # no copy of an upload is left behind


def test_image_only_pdf_explains_itself(client, samples):
    r = _upload(client, samples / "image_only.pdf")
    assert r.status_code == 422 and "no usable text layer" in r.json()["detail"]


def test_model_failures(client, samples, monkeypatch):
    grading = _upload(client, samples / "sample_resume.pdf").json()["grading"]
    down, judge_down = MockClient(fail=True), MockRewriteClient(plant="judge_down")
    monkeypatch.setattr(api, "_panel_and_roles", lambda *_: (
        [PanelMember("a", down), PanelMember("b", down)], ModelRole("rw", judge_down), ModelRole("jg", judge_down)))
    assert _upload(client, samples / "sample_resume.pdf").status_code == 503
    r = client.post("/rewrite", json={"grading": grading})
    assert r.status_code == 200 and not r.json()["completed"] and r.json()["failure"]["failed_step"] == "judge"


def test_real_mode_without_key(samples, log_file, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "")  # set but empty: load_dotenv() will not override it
    c = TestClient(api.create_app(feedback_path=log_file))
    assert c.get("/health").json()["mode"] == "real"
    r = _upload(c, samples / "sample_resume.pdf")
    assert r.status_code == 503 and "GEMINI_API_KEY" in r.json()["detail"]


def test_feedback_is_appended_and_scrubbed(client, log_file):
    assert client.post("/feedback", json=_event()).status_code == 201
    edit = _event(user_action="edit", edited_bullet="Built a tool, ask jane@example.com")
    assert client.post("/feedback", json=edit).status_code == 201
    rows = [json.loads(x) for x in log_file.read_text(encoding="utf-8").splitlines()]
    assert [r["user_action"] for r in rows] == ["accept", "edit"]
    assert rows[1]["edited_bullet"] == "Built a tool, ask [EMAIL]"
    assert rows[1]["grader_scores"] == [2, 1] and rows[1]["verified_fact_list"]["tools"] == ["Python"]
    assert rows[1]["mode"] == "mock" and rows[1]["received_at"]
    assert (rows[1]["rewriter_model_used"], rows[1]["prompt_version"], rows[1]["rewrite_status"]) == ("r", "0123abcd", "accepted")


def test_rows_from_before_the_model_fields_can_still_be_read(client, log_file):
    new = ("grader_models_used", "rewriter_model_used", "judge_model_used", "prompt_version", "rewrite_status")
    old = {k: v for k, v in _event().items() if k not in new} | {"received_at": "2026-12-29T22:56:30+00:00", "mode": "real"}
    log_file.write_text(json.dumps(old) + "\n", encoding="utf-8")
    assert client.post("/feedback", json=_event()).status_code == 201
    rows = client.get("/feedback").json()
    assert [r["rewriter_model_used"] for r in rows] == ["r", None]


@pytest.mark.parametrize("bad", [
    {"user_action": "edit"}, {"edited_bullet": "x"}, {"user_action": "like"},
    {"resume_id": "Jane Doe"}, {"email": "jane@example.com"}, {"rewriter_model_used": None}, {"prompt_version": ""},
])
def test_feedback_rejects_incomplete_or_extra_fields(client, log_file, bad):
    assert client.post("/feedback", json=_event(**bad)).status_code == 422
    assert not log_file.exists()


def test_public_server_needs_the_access_code(samples, log_file):
    page = "https://demo.vercel.app"
    c = TestClient(api.create_app(mock=True, feedback_path=log_file, access_code="p@ss 口令123", web_origin=page + "/"))
    for path in ("/health", "/demo/status", "/demo/phase4/masking/nope"):
        assert c.get(path).status_code != 401
    for method, path in [("GET", "/access"), ("GET", "/feedback"), ("POST", "/feedback"), ("POST", "/analyze"),
                         ("POST", "/rewrite"), ("POST", "/demo/phase4/live"), ("GET", "/health/../feedback")]:
        r = c.request(method, path, headers={"Origin": page, "X-Access-Code": "wrong"})
        assert r.status_code == 401 and r.headers["access-control-allow-origin"] == page
    c.headers["X-Access-Code"] = "p%40ss%20%E5%8F%A3%E4%BB%A4123"
    assert c.get("/access").status_code == 204
    assert _upload(c, samples / "sample_resume.pdf").status_code == 200
    assert c.post("/rewrite", content=b"x" * (api.MAX_PDF_BYTES + 200_001)).status_code == 413
    assert "access-control-allow-origin" not in c.get("/health", headers={"Origin": "https://evil.example"}).headers


def test_public_serve_refuses_to_start_without_a_code(monkeypatch):
    from resume_revision.cli import main

    monkeypatch.setenv("ACCESS_CODE", "short")
    with pytest.raises(SystemExit):
        main(["serve", "--public"])
