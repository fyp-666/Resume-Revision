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
    addresses: int = 0
    handles: int = 0
    birth_dates: int = 0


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
    resume_id: str = Field(
        description="Anonymous ID ('resume_' + first 12 hex chars of the PDF's SHA-256). "
        "The original file name may contain the candidate's name, so it is never stored."
    )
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
    provider_used: str | None = None
    model_used: str | None = Field(None, description="The model that actually answered")
    key_slot: str | None = None
    fallback_triggered: bool = False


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
    resume_id: str
    panel: list[str]
    routing_rule: str
    panel_complete: bool
    bullets: list[GradedBullet]
    verified_facts: VerifiedFacts
    dropped_facts: list[DroppedFact] = Field(default_factory=list)
    timing: PanelTiming
    jd_provided: bool


# ---------------------------------------------------------------------------
# Phase 3 — Rewrite & Fact Gate  [C5]
# ---------------------------------------------------------------------------


class Usage(BaseModel):
    """Token usage of one LLM call (filled by llm_client when the caller asks for it)."""

    prompt_tokens: int | None = None
    cached_tokens: int | None = None
    output_tokens: int | None = None
    provider_used: str | None = None
    model_used: str | None = Field(None, description="The model that actually answered")
    key_slot: str | None = None
    fallback_triggered: bool = False


class RewriteItem(BaseModel):
    bullet_id: str
    rewritten: str
    facts_used: list[str] = Field(default_factory=list, description="Facts copied from FACTS or the original bullet")
    placeholders: list[str] = Field(default_factory=list, description="[ADD: ...] placeholders used, verbatim")


class LlmRewriteResponse(BaseModel):
    """Shape the rewriter must return (one batch call)."""

    items: list[RewriteItem]


ScopeIssueType = Literal[
    "verb_upgrade", "ownership_inflation", "scale_inflation", "invented_outcome",
    "misattributed_fact", "new_tool", "meaning_change", "placeholder_misuse",
]


class ScopeIssue(BaseModel):
    type: ScopeIssueType
    original_span: str | None = None
    rewritten_span: str
    explanation: str


class JudgeItem(BaseModel):
    bullet_id: str
    verdict: Literal["pass", "fail"]
    issues: list[ScopeIssue] = Field(default_factory=list)


class LlmJudgeResponse(BaseModel):
    """Shape the independent Layer B judge must return (one batch call)."""

    items: list[JudgeItem]


ViolationKind = Literal[
    "unknown_number", "unknown_tool", "unknown_date", "bad_placeholder",
    "pii_placeholder_added", "missing_output", "empty_rewrite",
    "scope_inflation",
]


class Violation(BaseModel):
    layer: Literal["A", "B"]
    kind: ViolationKind
    span: str | None = None
    detail: str = Field(description="Shown to the user and passed verbatim to the retry prompt")
    scope_type: ScopeIssueType | None = None


class Attempt(BaseModel):
    n: Literal[1, 2]
    rewritten: str | None
    layer_a_passed: bool
    layer_b_passed: bool | None = Field(None, description="None = not sent to Layer B")
    violations: list[Violation] = Field(default_factory=list)
    adopted: bool = False
    rewriter_used: str | None = Field(None, description="The model that actually wrote this attempt")
    judge_used: str | None = Field(None, description="The model that actually judged it; None = not sent to Layer B")


class Placeholder(BaseModel):
    token: str
    hint: str


BulletStatus = Literal["accepted", "accepted_after_retry", "fallback_original", "not_finished"]


class BulletRewrite(BaseModel):
    bullet_id: str
    original: str
    final: str
    status: BulletStatus
    fallback_reason: Literal["failed_twice"] | None = None
    placeholders: list[Placeholder] = Field(default_factory=list, description="Gaps for the user to fill in")
    attempts: list[Attempt] = Field(default_factory=list)


CallPurpose = Literal["rewrite", "judge", "retry", "rejudge"]


class CallRecord(BaseModel):
    purpose: CallPurpose
    model: str
    ok: bool
    error: str | None = None
    duration_s: float
    prompt_tokens: int | None = None
    cached_tokens: int | None = None
    output_tokens: int | None = None
    provider_used: str | None = None
    model_used: str | None = Field(None, description="The model that actually answered")
    key_slot: str | None = None
    fallback_triggered: bool = False
    shared_prefix_chars: int | None = Field(
        None, description="Common prefix with the previous prompt of the same family (retry↔rewrite, rejudge↔judge)"
    )


class RewriteStats(BaseModel):
    to_rewrite: int = 0
    accepted: int = 0
    accepted_after_retry: int = 0
    fallback_original: int = 0
    not_finished: int = 0
    layer_a_blocks: int = 0
    layer_b_blocks: int = 0
    placeholders: int = 0


class RewriteError(BaseModel):
    failed_step: Literal["rewrite", "judge", "retry", "rejudge", "layer_a"]
    model: str | None
    error: str
    bullet_ids: list[str] = Field(description="Bullets left unfinished because of this failure")
    hint: str


class RewriteReport(BaseModel):
    resume_id: str
    rewriter_model: str
    judge_model: str
    prompt_version: str = Field("", description="Hash of the rewriter and judge prompts; changes with any wording change")
    jd_provided: bool
    completed: bool = True
    failure: RewriteError | None = None
    bullets: list[BulletRewrite]
    skipped: list[str] = Field(default_factory=list, description="bullet_ids not rewritten (strong or ungraded)")
    stats: RewriteStats
    calls: list[CallRecord] = Field(default_factory=list)
