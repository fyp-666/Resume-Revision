"""[C2] Phase 4A backend: a stateless REST layer over the Phase 1-3 functions.

    GET  /health    is the server up, and is it using mock or real models
    POST /analyze   PDF (+ optional JD) → Phase 1 report + Phase 2 grading
    POST /rewrite   the `grading` object returned by /analyze (+ optional JD) → Phase 3 report
    POST /feedback  one Accept / Edit / Reject event → append-only log
    GET  /feedback  the latest rows of that log
    GET  /access    public server only: is the access code right
    /demo/*         scripted tests for the web page, see demo.py

Nothing is kept between calls: the caller holds the /analyze response and sends `grading` back to /rewrite,
so a server restart in between loses nothing. The uploaded PDF only exists in a temp dir while it is read.

Endpoints are plain `def` on purpose: FastAPI runs them in worker threads, so the blocking LLM calls do not
freeze the server and `run_panel`'s own `asyncio.run()` keeps working.
"""

from __future__ import annotations

import logging
import secrets
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import unquote

import pymupdf
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .config import load_settings
from .demo import demo_router, png_data_url
from .grading import PanelFailed, PanelMember, grade_resume
from .reader import read_resume
from .reader.pii import scrub_text
from .rewrite import ModelRole, rewrite_resume
from .schemas import GradingReport, ReaderReport, RewriteReport, VerifiedFacts

log = logging.getLogger(__name__)
MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_JD_CHARS = 20_000
WEB_ORIGINS = ["http://127.0.0.1:3000", "http://localhost:3000"]  # the local web page, nobody else
# What a public server answers without the access code: nothing here calls a model or shows anyone's resume.
OPEN_PATHS = ("/health", "/demo/status", "/demo/sample/", "/demo/phase3/", "/demo/phase4/failover/", "/demo/phase4/masking/")
_PDF_LOCK = threading.Lock()  # PyMuPDF is not thread-safe: read one PDF at a time
_LOG_LOCK = threading.Lock()


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    mode: Literal["mock", "real"]


class AnalyzeResponse(BaseModel):
    reader: ReaderReport
    grading: GradingReport = Field(description="Keep this and send it back unchanged to /rewrite")
    masked_pages: list[str] = Field(default_factory=list, description="With `vision`: the exact images the model saw")


class RewriteRequest(BaseModel):
    grading: GradingReport
    jd: str | None = Field(None, max_length=MAX_JD_CHARS)


class FeedbackEvent(BaseModel):
    """The Blueprint's fields plus IDs: Phase 5 must split its test set by resume, so `resume_id` is required."""

    model_config = ConfigDict(extra="forbid")

    resume_id: str = Field(pattern=r"^resume_[0-9a-f]{12}$")
    bullet_id: str = Field(max_length=20)
    original_bullet: str = Field(max_length=2000)
    rewritten_bullet: str = Field(max_length=2000)
    edited_bullet: str | None = Field(None, max_length=2000, description="Required for 'edit', otherwise omitted")
    user_action: Literal["accept", "edit", "reject"]
    grader_scores: list[int]
    verified_fact_list: VerifiedFacts
    # Where the rewrite came from: without this, Phase 5 cannot tell a better prompt from a model that was swapped in.
    grader_models_used: list[Annotated[str, Field(max_length=100)]] = Field(description="Same order as grader_scores")
    rewriter_model_used: str = Field(max_length=100)
    judge_model_used: str | None = Field(max_length=100, description="null when Layer A blocked it before the judge")
    prompt_version: str = Field(pattern=r"^[0-9a-f]{8}$")
    rewrite_status: Literal["accepted", "accepted_after_retry", "fallback_original"]

    @model_validator(mode="after")
    def _edit_has_text(self) -> FeedbackEvent:
        if (self.user_action == "edit") != bool((self.edited_bullet or "").strip()):
            raise ValueError("edited_bullet is required for 'edit' and must be omitted for 'accept' / 'reject'")
        return self


class FeedbackRow(FeedbackEvent):
    # Rows logged before 2026-12-30 do not have these.
    grader_models_used: list[str] | None = None
    rewriter_model_used: str | None = None
    judge_model_used: str | None = None
    prompt_version: str | None = None
    rewrite_status: Literal["accepted", "accepted_after_retry", "fallback_original"] | None = None
    received_at: str
    mode: Literal["mock", "real"]


class FeedbackResponse(BaseModel):
    status: Literal["logged"] = "logged"


def _panel_and_roles(mock: bool, allow_fallback: bool = True):
    """Models for one request: (grading panel, rewriter, judge)."""
    if mock:
        from .grading.mock import MockClient
        from .rewrite.mock import MockRewriteClient

        c = MockRewriteClient()
        return ([PanelMember("mock-a", MockClient()), PanelMember("mock-b-strict", MockClient(strict=True))],
                ModelRole("mock-rewriter", c), ModelRole("mock-judge", c))
    from .llm_client import build_clients

    s = load_settings()
    try:
        c = build_clients(s, allow_fallback)
    except (RuntimeError, ValueError) as e:  # no key configured, or roles share a model
        raise HTTPException(503, str(e)) from e
    return ([PanelMember(s.grader_model_a, c["grader_a"]), PanelMember(s.grader_model_b, c["grader_b"])],
            ModelRole(s.rewriter_model, c["rewriter"]), ModelRole(s.judge_model, c["judge"]))


def _vision_client(mock: bool, allow_fallback: bool = True):
    """(client, model) for the optional layout review."""
    if mock:
        from .grading.mock import MockClient

        return MockClient(), "mock-vision"
    from .llm_client import build_clients

    s = load_settings()
    try:
        return build_clients(s, allow_fallback)["vision"], s.vision_model
    except (RuntimeError, ValueError) as e:
        raise HTTPException(503, str(e)) from e


def _read_upload(data: bytes, vision=None) -> tuple[ReaderReport, list[str]]:
    """`vision` = (client, model) also sends masked page images; returns the report and those images."""
    if len(data) > MAX_PDF_BYTES:
        raise HTTPException(413, f"PDF is larger than {MAX_PDF_BYTES // 1024 // 1024} MB")
    if b"%PDF-" not in data[:1024]:
        raise HTTPException(415, "The file is not a PDF")
    try:
        with _PDF_LOCK:
            # Check in memory first: on Windows a damaged file stays open and its temp copy could not be deleted.
            with pymupdf.open(stream=data, filetype="pdf") as doc:
                if doc.needs_pass or doc.page_count == 0:
                    raise ValueError("password-protected or empty")
            with tempfile.TemporaryDirectory(prefix="resume_") as d:
                path = Path(d) / "upload.pdf"  # the user's file name may contain their name: never used or logged
                path.write_bytes(data)
                if vision is None:
                    return read_resume(path), []
                report = read_resume(path, vision=True, client=vision[0], vision_model=vision[1], out_dir=Path(d) / "masked")
                pages = [png_data_url(Path(p).read_bytes()) for p in report.layout.masked_image_paths]
                report.layout.masked_image_paths = []  # the temp files are gone after this block
                return report, pages
    except Exception as e:  # noqa: BLE001
        log.warning("[api] unreadable PDF: %s", type(e).__name__)
        raise HTTPException(422, "The PDF could not be read (damaged or password-protected?)") from e


def create_app(*, mock: bool = False, allow_fallback: bool = True,
               feedback_path: str | Path = "outputs/feedback.jsonl",
               access_code: str | None = None, web_origin: str = "") -> FastAPI:
    """`access_code` makes this a public server: `web_origin` is then the only page allowed to call it."""
    app = FastAPI(title="Resume Revision API", version="0.4.0")
    mode = "mock" if mock else "real"
    feedback_file = Path(feedback_path)
    public = access_code is not None
    if public:
        @app.middleware("http")
        async def guard(request, call_next):  # runs before the body is read, so a refused upload costs nothing
            sent = unquote(request.headers.get("x-access-code", ""))
            if not (request.url.path.startswith(OPEN_PATHS) or secrets.compare_digest(sent.encode(), access_code.encode())):
                return JSONResponse({"detail": "access code required"}, 401)
            if int(request.headers.get("content-length") or 0) > MAX_PDF_BYTES + 200_000:  # PDF + JD + form overhead
                return JSONResponse({"detail": "request too large"}, 413)
            return await call_next(request)
    # Added after the guard, so it wraps it: the page can also read a 401.
    app.add_middleware(CORSMiddleware, allow_origins=[web_origin.rstrip("/")] if public else WEB_ORIGINS,
                       allow_methods=["GET", "POST"], allow_headers=["*"])
    if not public:
        # A website cannot reach this server by pointing its own domain name at 127.0.0.1.
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
    app.include_router(demo_router(mode, allow_fallback, _PDF_LOCK, public))

    @app.get("/health")
    def health() -> HealthResponse:
        return HealthResponse(mode=mode)

    @app.get("/access", status_code=204)
    def access() -> None:
        """The guard has already checked the code."""

    @app.post("/analyze")
    def analyze(
        file: Annotated[UploadFile, File(description="Resume PDF")],
        jd: Annotated[str | None, Form(max_length=MAX_JD_CHARS, description="Optional job description")] = None,
        vision: Annotated[bool, Form(description="Also review the layout from masked page images")] = False,
    ) -> AnalyzeResponse:
        reader, pages = _read_upload(file.file.read(MAX_PDF_BYTES + 1),
                                     _vision_client(mock, allow_fallback) if vision else None)
        members, _, _ = _panel_and_roles(mock, allow_fallback)
        try:
            grading = grade_resume(reader, members, jd)
        except PanelFailed as e:
            raise HTTPException(503, str(e)) from e
        except ValueError as e:  # nothing to grade: image-only PDF or no bullets found
            raise HTTPException(422, str(e)) from e
        return AnalyzeResponse(reader=reader, grading=grading, masked_pages=pages)

    @app.post("/rewrite")
    def rewrite(req: RewriteRequest) -> RewriteReport:
        """A model failure midway still returns 200 with `completed: false`, `failure`, and what was finished."""
        _, rewriter, judge = _panel_and_roles(mock, allow_fallback)
        return rewrite_resume(req.grading, rewriter, judge, jd=req.jd)

    @app.post("/feedback", status_code=201)
    def feedback(event: FeedbackEvent) -> FeedbackResponse:
        data = event.model_dump()
        for k in ("original_bullet", "rewritten_bullet", "edited_bullet"):  # a user may type contact details
            if data[k]:
                data[k] = scrub_text(data[k]).text
        row = FeedbackRow(**data, received_at=datetime.now(timezone.utc).isoformat(timespec="seconds"), mode=mode)
        with _LOG_LOCK:
            feedback_file.parent.mkdir(parents=True, exist_ok=True)
            with feedback_file.open("a", encoding="utf-8") as f:
                f.write(row.model_dump_json() + "\n")
        return FeedbackResponse()

    @app.get("/feedback")
    def recent_feedback(limit: Annotated[int, Query(ge=1, le=100)] = 10) -> list[FeedbackRow]:
        """Newest first."""
        with _LOG_LOCK:
            lines = feedback_file.read_text(encoding="utf-8").splitlines() if feedback_file.exists() else []
        return [FeedbackRow.model_validate_json(x) for x in reversed(lines[-limit:])]

    return app
