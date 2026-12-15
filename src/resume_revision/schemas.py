"""Pydantic data contracts shared across phases.

Phase 1 (`ReaderReport`) is the *only* thing Phase 2 reads, so it must carry
everything downstream needs (scrubbed text + pre-split bullets). Phase 2
never re-opens the raw PDF.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Phase 1 — Read & Check  [C3]
# ---------------------------------------------------------------------------

LinkKind = Literal["email", "phone", "linkedin", "github", "portfolio", "other"]


class LinkInfo(BaseModel):
    page: int = Field(description="1-based page number")
    kind: LinkKind
    uri_redacted: str = Field(description="Personal links are replaced by a placeholder")
    well_formed: bool = Field(description="URI has a valid scheme/host (local syntax check only)")
    personal: bool = Field(description="True if the link points to the candidate (stripped before any API call)")


class AtsCheck(BaseModel):
    status: Literal["ok", "partial", "image_only", "garbled"]
    chars_per_page: list[int]
    pages_without_text: list[int] = Field(default_factory=list)
    garbled_ratio: float = 0.0
    multi_column_suspected: bool = False
    unlinked_urls_in_text: int = Field(
        0, description="URLs/emails that appear as text but are not clickable"
    )
    notes: list[str] = Field(default_factory=list)


class RedactionSummary(BaseModel):
    """Counts only — never the original values."""

    emails: int = 0
    phones: int = 0
    urls: int = 0
    names: int = 0


class LayoutNotes(BaseModel):
    status: Literal["ok", "skipped", "failed"]
    reason: str | None = None
    model: str | None = None
    summary: str | None = None
    issues: list[str] = Field(default_factory=list)
    masked_image_paths: list[str] = Field(default_factory=list)


class Bullet(BaseModel):
    bullet_id: str
    text: str
    page: int
    section: str | None = Field(None, description="Normalised section heading the bullet sits under")


class ReaderReport(BaseModel):
    source_file: str
    page_count: int
    links: list[LinkInfo]
    ats: AtsCheck
    redactions: RedactionSummary
    scrubbed_text: str
    bullets: list[Bullet]
    layout: LayoutNotes


# Shape the vision model must return.
class VisionLayoutResponse(BaseModel):
    summary: str = Field(description="2-3 sentence recruiter-style impression of the layout")
    issues: list[str] = Field(description="Concrete layout/readability problems, max 6")


# ---------------------------------------------------------------------------
# Phase 2 — Grade & Facts  [C4]
# ---------------------------------------------------------------------------


class RubricAnswers(BaseModel):
    """5 Yes/No questions. The score is summed in Python, never by the model."""

    action_verb: bool = Field(description="Starts with a strong, specific action verb")
    quantified: bool = Field(description="Contains a concrete number, metric, or scale")
    specific_detail: bool = Field(description="Names a concrete tool, technique, domain method or deliverable (any field)")
    clear_impact: bool = Field(description="States the outcome or why it mattered")
    concise: bool = Field(description="Specific and concise, no vague filler, about 1-2 lines")

    def score(self) -> int:
        return sum(
            [self.action_verb, self.quantified, self.specific_detail, self.clear_impact, self.concise]
        )


class LlmBulletGrade(BaseModel):
    bullet_id: str
    answers: RubricAnswers
    jd_relevant: bool | None = Field(
        None, description="Only when a JD is given: does the bullet match the JD? Not part of score."
    )


class VerifiedFacts(BaseModel):
    tools: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)
    projects: list[str] = Field(default_factory=list)


class LlmGradingResponse(BaseModel):
    """Shape each panel model must return (one request per model)."""

    grades: list[LlmBulletGrade]
    facts: VerifiedFacts


class ModelVote(BaseModel):
    model: str
    score: int
    answers: RubricAnswers


class GradedBullet(BaseModel):
    bullet_id: str
    text: str
    scores: list[int]
    avg_score: float | None
    score_gap: int | None
    needs_rewrite: bool
    reasons: list[str] = Field(default_factory=list)
    votes: list[ModelVote] = Field(default_factory=list)
    jd_relevant: bool | None = None


class ModelTiming(BaseModel):
    model: str
    start_s: float
    end_s: float
    duration_s: float
    ok: bool
    error: str | None = None


class PanelTiming(BaseModel):
    wall_clock_s: float
    sum_of_calls_s: float
    max_call_s: float
    concurrent: bool = Field(description="wall_clock ≈ max(calls), not sum(calls)")
    calls: list[ModelTiming]


class DroppedFact(BaseModel):
    category: Literal["tools", "metrics", "projects"]
    value: str
    reason: str


class GradingReport(BaseModel):
    panel: list[str]
    routing_rule: str
    panel_complete: bool
    bullets: list[GradedBullet]
    verified_facts: VerifiedFacts
    dropped_facts: list[DroppedFact] = Field(default_factory=list)
    timing: PanelTiming
    jd_provided: bool
