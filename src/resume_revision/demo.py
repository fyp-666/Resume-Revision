"""Demo and test endpoints for the local web page (`/demo/*`).

Only the models are scripted here, so every run is free and repeatable. The code under test is the real one:
`rewrite_resume` + `check_rewrite` (Phase 3), `FailoverClient` and the image masking (Phase 4A).
The one exception is /demo/phase4/live/*, which calls Gemini and OpenAI with the keys in .env, also in mock mode.

    GET  /demo/status                     which models and backups this server would use; changes when it restarts
    GET  /demo/sample/{name}              dummy resume PDF from samples/
    POST /demo/phase3/scenario/{name}     one planted rewrite through the whole gate + retry flow
    POST /demo/phase3/gate                Layer A only, on any text typed into the page
    POST /demo/phase4/failover/{name}     one simulated outage through the failover chain
    POST /demo/phase4/live                real model call, optionally with keys broken on purpose
    GET  /demo/phase4/masking/{name}      a sample's first page before and after masking
"""

from __future__ import annotations

import base64
import os
import tempfile
import time
import uuid
from pathlib import Path
from typing import Literal

import pymupdf
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import llm_client
from .config import load_settings
from .llm_client import AllLayersFailed, FailoverClient
from .reader import read_resume
from .rewrite import ModelRole, rewrite_resume
from .rewrite.fact_gate import check_rewrite
from .rewrite.mock import MockRewriteClient
from .schemas import (
    GradedBullet,
    GradingReport,
    ModelVote,
    PanelTiming,
    Placeholder,
    RedactionSummary,
    RewriteReport,
    RubricAnswers,
    Usage,
    VerifiedFacts,
    Violation,
)

SAMPLES_DIR = Path("samples")
SampleName = Literal["sample_resume", "two_column", "sidebar_photo", "image_only"]


# --- status ------------------------------------------------------------------------------------------------

class RoleChain(BaseModel):
    role: str
    models: list[str]


class StatusResponse(BaseModel):
    mode: Literal["mock", "real"]
    instance: str = Field(description="Random per server start, so the page can show that a restart lost nothing")
    has_api_key: bool
    has_backup_key: bool
    has_openai_key: bool
    allow_fallback: bool
    public: bool = Field(description="Deployed: the page must ask for the access code")
    chains: list[RoleChain]


# --- Phase 3 -----------------------------------------------------------------------------------------------

Phase3Scenario = Literal["fake_metric", "scope", "format", "fix_on_retry", "judge_down"]
# scenario → (final status of the planted bullet, the layer that must block its first attempt)
_PHASE3_EXPECTED: dict[str, tuple[str, str | None]] = {
    "fake_metric": ("fallback_original", "A"),
    "scope": ("fallback_original", "B"),
    "format": ("accepted", None),
    "fix_on_retry": ("accepted_after_retry", "A"),
    "judge_down": ("not_finished", None),
}
DEMO_FACTS = VerifiedFacts(tools=["QuickBooks", "Excel"],
                           metrics=["~1,000 client records", "2-3 times per week", "10 daily journal entries"])
_DEMO_BULLETS = [
    ("b1", "Various reconciliation tasks for client accounts in QuickBooks", True),
    ("b2", "Migrated approximately ~1,000 client records to the new ledger, checking entries 2-3 times per week", True),
    ("b3", "Posted 10 daily journal entries in Excel, keeping monthly financial reports accurate", False),
]


class Phase3Result(BaseModel):
    scenario: Phase3Scenario
    target: str = Field(description="The bullet the bad (or harmless) rewrite was planted on")
    expected_status: str
    actual_status: str
    expected_block: Literal["A", "B"] | None
    actual_block: Literal["A", "B"] | None
    ok: bool
    report: RewriteReport


class GateRequest(BaseModel):
    original: str = Field(min_length=1, max_length=2000)
    rewritten: str = Field(max_length=2000)
    facts: VerifiedFacts = Field(default_factory=VerifiedFacts)


class GateResponse(BaseModel):
    passed: bool
    violations: list[Violation]
    placeholders: list[Placeholder]
    duration_ms: float


def demo_grading() -> GradingReport:
    bullets = []
    for bid, text, weak in _DEMO_BULLETS:
        a = RubricAnswers(action_verb=not weak, quantified=not weak, specific_detail=True, clear_impact=not weak,
                          concise=not weak)
        votes = [ModelVote(model=m, score=a.score(), answers=a) for m in ("mock-a", "mock-b")]
        bullets.append(GradedBullet(bullet_id=bid, text=text, scores=[v.score for v in votes], avg_score=a.score(),
                                    score_gap=0, needs_rewrite=weak, votes=votes))
    return GradingReport(
        resume_id="resume_000000000000", panel=["mock-a", "mock-b"], routing_rule="demo", panel_complete=True,
        bullets=bullets, verified_facts=DEMO_FACTS, jd_provided=False,
        timing=PanelTiming(wall_clock_s=0, sum_of_calls_s=0, max_call_s=0, concurrent=True, calls=[]))


def run_phase3(scenario: Phase3Scenario) -> Phase3Result:
    client = MockRewriteClient(plant=scenario)
    report = rewrite_resume(demo_grading(), ModelRole("mock-rewriter", client), ModelRole("mock-judge", client))
    bullet = next(b for b in report.bullets if b.bullet_id == client.target)
    first = bullet.attempts[0]
    block = "A" if not first.layer_a_passed else "B" if first.layer_b_passed is False else None
    status, layer = _PHASE3_EXPECTED[scenario]
    return Phase3Result(scenario=scenario, target=bullet.bullet_id, expected_status=status, actual_status=bullet.status,
                        expected_block=layer, actual_block=block, ok=(bullet.status, block) == (status, layer),
                        report=report)


# --- Phase 4 -----------------------------------------------------------------------------------------------

FailoverScenario = Literal["healthy", "bad_key", "quota", "overloaded", "gemini_down", "all_down", "no_fallback"]
PRIMARY, BACKUP = "primary-model", "backup-model"
OPENAI = ("openai-model", "openai")  # Layer 3
_CELLS = [(m, s) for m in (PRIMARY, BACKUP) for s in ("primary", "backup")]
# scenario → ({(model, key slot): HTTP error it returns}, (model, key slot) that must answer or None)
_FAILOVER: dict[str, tuple[dict[tuple[str, str], int], tuple[str, str] | None]] = {
    "healthy": ({}, (PRIMARY, "primary")),
    "bad_key": ({c: 401 for c in _CELLS if c[1] == "primary"}, (PRIMARY, "backup")),
    "quota": ({c: 429 for c in _CELLS if c[0] == PRIMARY}, (BACKUP, "primary")),
    "overloaded": ({c: 503 for c in _CELLS if c[0] == PRIMARY}, (BACKUP, "primary")),
    "gemini_down": ({c: 429 for c in _CELLS}, OPENAI),
    "all_down": ({c: 429 for c in [*_CELLS, OPENAI]}, None),
    "no_fallback": ({(PRIMARY, "primary"): 429}, None),
}
_ERROR_TEXT = {401: "API key not valid", 429: "quota exceeded", 503: "model overloaded"}


class FailoverAttempt(BaseModel):
    model: str
    key_slot: str
    ok: bool
    code: int | None = None


class FailoverResult(BaseModel):
    scenario: FailoverScenario
    allow_fallback: bool
    attempts: list[FailoverAttempt]
    answered_by: Usage | None = None
    error: str | None = None
    expected: str
    actual: str
    ok: bool
    duration_s: float


class _SimulatedError(Exception):
    def __init__(self, code: int):
        super().__init__(f"{code} {_ERROR_TEXT[code]} (simulated)")
        self.code = code


class _Ping(BaseModel):
    ok: bool = True


class _ScriptedProvider:
    provider = "simulated"

    def __init__(self, slot: str, errors: dict[tuple[str, str], int], trail: list[FailoverAttempt]):
        self.slot, self.errors, self.trail = slot, errors, trail

    def generate_json(self, model, prompt, schema, images=None, usage=None):
        code = self.errors.get((model, self.slot))
        self.trail.append(FailoverAttempt(model=model, key_slot=self.slot, ok=code is None, code=code))
        if code is not None:
            raise _SimulatedError(code)
        return schema()


def run_failover(scenario: FailoverScenario) -> FailoverResult:
    errors, winner = _FAILOVER[scenario]
    allow = scenario != "no_fallback"
    trail: list[FailoverAttempt] = []
    client = FailoverClient([(s, _ScriptedProvider(s, errors, trail)) for s in ("primary", "backup")], [BACKUP], allow,
                            last_resort=(*OPENAI, _ScriptedProvider(OPENAI[1], errors, trail)))
    usage: list[Usage] = []
    error = None
    t0 = time.perf_counter()
    try:
        client.generate_json(PRIMARY, "ping", _Ping, usage=usage)
    except AllLayersFailed as e:
        error = str(e)
    used = usage[0] if usage else None
    expected = " / ".join(winner) if winner else "stopped"
    actual = f"{used.model_used} / {used.key_slot}" if used else "stopped"
    # With fallback off, "stopped" is only right if nothing else was tried.
    ok = expected == actual and (allow or len(trail) == 1)
    return FailoverResult(scenario=scenario, allow_fallback=allow, attempts=trail, answered_by=used, error=error,
                          expected=expected, actual=actual, ok=ok, duration_s=round(time.perf_counter() - t0, 2))


LIVE_BULLET = "Responsible for various data cleaning tasks"
_LIVE_PROMPT = f"""Rewrite this resume bullet with a stronger verb and no filler. Do not add any fact, number or tool.
BULLET: {LIVE_BULLET}"""
_BROKEN_KEY = "broken-on-purpose"


LiveScenario = Literal["healthy", "bad_key", "gemini_down"]
_LIVE: dict[str, tuple[set[str], str]] = {  # scenario → (keys broken on purpose, the key that must answer)
    "healthy": (set(), "primary"),
    "bad_key": ({"primary"}, "backup"),
    "gemini_down": ({"primary", "backup"}, "openai"),
}


class LiveRequest(BaseModel):
    scenario: LiveScenario


class LiveAttempt(FailoverAttempt):
    duration_s: float
    error: str | None = None


class LiveResult(BaseModel):
    scenario: LiveScenario
    attempts: list[LiveAttempt]
    answered_by: Usage | None = None
    original: str = LIVE_BULLET
    rewritten: str | None = None
    ok: bool = Field(description="The key named in _LIVE answered")


class _LiveAnswer(BaseModel):
    rewritten: str


class _Recorded:
    """Passes calls on to a real client and notes the outcome. Error texts never include a key."""

    def __init__(self, slot: str, client, secrets: list[str], trail: list[LiveAttempt]):
        self.provider = client.provider
        self.slot, self.client, self.secrets, self.trail = slot, client, secrets, trail

    def generate_json(self, model, prompt, schema, images=None, usage=None):
        t0 = time.perf_counter()
        error = code = None
        try:
            return self.client.generate_json(model, prompt, schema, images=images, usage=usage)
        except Exception as e:
            code = getattr(e, "code", None)
            error = str(getattr(e, "message", None) or e)
            for s in self.secrets:
                error = error.replace(s, "[KEY]")
            error = error[:200]
            raise
        finally:
            self.trail.append(LiveAttempt(model=model, key_slot=self.slot, ok=error is None, code=code, error=error,
                                          duration_s=round(time.perf_counter() - t0, 2)))


def run_live(scenario: LiveScenario) -> LiveResult:
    """A broken key exists only in this call: .env and the server's own keys are not touched."""
    s = load_settings()
    broken, winner = _LIVE[scenario]
    env = {"primary": "GEMINI_API_KEY", "backup": "GEMINI_API_KEY_BACKUP"}
    if winner == "openai":
        env["openai"] = "OPENAI_API_KEY"
    real = {slot: os.getenv(name) or "" for slot, name in env.items()}
    if not all(real.values()):
        raise HTTPException(503, f"live test needs {', '.join(env[k] for k, v in real.items() if not v)} in .env")
    trail: list[LiveAttempt] = []

    def recorded(slot: str, client) -> _Recorded:
        return _Recorded(slot, client, list(real.values()), trail)

    keys = [(slot, recorded(slot, llm_client.GeminiClient(
        api_key=_BROKEN_KEY if slot in broken else real[slot], timeout_s=s.attempt_timeout_s, retry_delays=())))
        for slot in ("primary", "backup")]
    last = None
    if winner == "openai":  # only here, so the key switch above can never cost OpenAI balance
        last = (s.openai_model, "openai", recorded("openai", llm_client.OpenAIClient(real["openai"], s.attempt_timeout_s)))
    usage: list[Usage] = []
    try:
        answer = FailoverClient(keys, list(s.rewriter_backups), last_resort=last).generate_json(
            s.rewriter_model, _LIVE_PROMPT, _LiveAnswer, usage=usage)
    except AllLayersFailed:  # the attempts already say why
        return LiveResult(scenario=scenario, attempts=trail, ok=False)
    return LiveResult(scenario=scenario, attempts=trail, answered_by=usage[0], rewritten=answer.rewritten,
                      ok=usage[0].key_slot == winner)


class MaskingResult(BaseModel):
    sample: SampleName
    before: str = Field(description="PNG data URL; samples only contain made-up people")
    after: str | None = Field(description="PNG data URL, or null when the page may not be sent at all")
    note: str | None = None
    redactions: RedactionSummary
    scrubbed_text: str


def png_data_url(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode()


def _sample_path(name: str) -> Path:
    path = SAMPLES_DIR / f"{name}.pdf"
    if not path.is_file():
        raise HTTPException(404, "Sample PDFs are missing. Run: uv run python samples/make_samples.py")
    return path


def run_masking(name: SampleName) -> MaskingResult:
    path = _sample_path(name)
    with pymupdf.open(path) as doc:
        before = doc[0].get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
    with tempfile.TemporaryDirectory(prefix="masking_") as d:
        report = read_resume(path, vision=True, client=None, out_dir=d)  # no client: masks, sends nothing
        saved = report.layout.masked_image_paths
        after = png_data_url(Path(saved[0]).read_bytes()) if saved else None
    return MaskingResult(sample=name, before=png_data_url(before), after=after,
                         note=None if saved else report.layout.reason, redactions=report.redactions,
                         scrubbed_text=report.scrubbed_text)


# --- router ------------------------------------------------------------------------------------------------

def demo_router(mode: Literal["mock", "real"], allow_fallback: bool, pdf_lock, public: bool = False) -> APIRouter:
    r = APIRouter(prefix="/demo", tags=["demo"])
    instance = uuid.uuid4().hex[:8]

    @r.get("/status")
    def status() -> StatusResponse:
        s = load_settings()
        openai_key = bool(os.getenv("OPENAI_API_KEY"))
        a, b = ([m] if openai_key and m else [] for m in (s.openai_model, s.openai_model_b))
        chains = [
            RoleChain(role="grader_a", models=[s.grader_model_a, *s.grader_a_backups, *a]),
            RoleChain(role="grader_b", models=[s.grader_model_b, *s.grader_b_backups, *b]),
            RoleChain(role="rewriter", models=[s.rewriter_model, *s.rewriter_backups, *a]),
            RoleChain(role="judge", models=[s.judge_model, *s.judge_backups, *b]),
            RoleChain(role="vision", models=[s.vision_model, *s.vision_backups, *a]),
        ]
        return StatusResponse(mode=mode, instance=instance, has_api_key=s.has_api_key,
                              has_backup_key=bool(os.getenv("GEMINI_API_KEY_BACKUP")), has_openai_key=openai_key,
                              allow_fallback=allow_fallback, public=public, chains=chains)

    @r.get("/sample/{name}")
    def sample(name: SampleName) -> FileResponse:
        return FileResponse(_sample_path(name), media_type="application/pdf")

    @r.post("/phase3/scenario/{name}")
    def phase3(name: Phase3Scenario) -> Phase3Result:
        return run_phase3(name)

    @r.post("/phase3/gate")
    def gate(req: GateRequest) -> GateResponse:
        t0 = time.perf_counter()
        res = check_rewrite(req.original, req.rewritten, req.facts)
        return GateResponse(passed=res.passed, violations=res.violations, placeholders=res.placeholders,
                            duration_ms=round((time.perf_counter() - t0) * 1000, 2))

    @r.post("/phase4/failover/{name}")
    def failover(name: FailoverScenario) -> FailoverResult:
        return run_failover(name)

    @r.post("/phase4/live")
    def live(req: LiveRequest) -> LiveResult:
        return run_live(req.scenario)

    @r.get("/phase4/masking/{name}")
    def masking(name: SampleName) -> MaskingResult:
        with pdf_lock:
            return run_masking(name)

    return r
