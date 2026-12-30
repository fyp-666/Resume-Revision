"""[C5] Phase 3 orchestration: GradingReport → RewriteReport (spec §5).

    rewrite (1 batch call) → Layer A (Python) → judge (1 batch call, only A-passed)
      → failed set F → retry (1 call: first prompt + RETRY block) → Layer A → rejudge → else original

At most 4 model calls per resume and 2 attempts per bullet. Any call failure or Layer A exception stops the
run and returns a partial report (`completed=False`, `failure` says where it broke); unfinished bullets keep
their original text.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field

from ..llm_client import LLMClient
from ..schemas import (
    Attempt,
    BulletRewrite,
    CallRecord,
    GradedBullet,
    GradingReport,
    LlmJudgeResponse,
    LlmRewriteResponse,
    RewriteError,
    RewriteReport,
    RewriteStats,
    Usage,
    Violation,
)
from .fact_gate import check_rewrite
from .prompts import PROMPT_VERSION, build_judge_prompt, build_retry_suffix, build_rewrite_prompt

log = logging.getLogger(__name__)
MAX_CALLS = 4


@dataclass
class ModelRole:
    model: str
    client: LLMClient


class _StepFailed(Exception):
    def __init__(self, step: str, model: str | None, error: str, bullet_ids: list[str]):
        super().__init__(error)
        self.step, self.model, self.error, self.bullet_ids = step, model, error, bullet_ids


@dataclass
class _State:
    bullet: GradedBullet
    attempts: list[Attempt] = field(default_factory=list)
    status: str | None = None  # None = still in progress
    placeholders: list = field(default_factory=list)


def _hint(step: str, error: str) -> str:
    e = error.lower()
    if step == "layer_a":
        return "Bug in the local fact gate (Layer A): see the error, fix the code, then re-run."
    if "429" in e or "resource_exhausted" in e or "quota" in e:
        return "Quota exhausted: wait for the daily reset or change the model in .env, then re-run."
    if any(x in e for x in ("500", "503", "504", "unavailable", "deadline", "timeout", "timed out")):
        return "Model overloaded or timed out: re-run later."
    if "validation" in e or "missing bullet" in e:
        return "The model returned an incomplete or malformed answer: re-run; if it repeats, check the prompt."
    return "Check the error above, then re-run."


def _common_prefix(a: str, b: str) -> int:
    return len(os.path.commonprefix([a, b]))


class _Runner:
    def __init__(self, rewriter: ModelRole, judge: ModelRole):
        self.rewriter, self.judge = rewriter, judge
        self.calls: list[CallRecord] = []
        self.last_prompt: dict[str, str] = {}

    def call(self, purpose: str, role: ModelRole, prompt: str, schema, ids: list[str]):
        if len(self.calls) >= MAX_CALLS:  # cannot happen by construction; guards against future edits
            raise RuntimeError("call budget exceeded")
        family = "rewrite" if purpose in ("rewrite", "retry") else "judge"
        prev = self.last_prompt.get(family)
        usage: list[Usage] = []
        t0 = time.perf_counter()
        try:
            resp = role.client.generate_json(role.model, prompt, schema, usage=usage)
            err = None
        except Exception as e:  # noqa: BLE001 — every failure must become a clear report, not a crash
            resp, err = None, f"{type(e).__name__}: {e}"
        u = usage[0] if usage else Usage()
        self.calls.append(CallRecord(
            purpose=purpose, model=role.model, ok=err is None, error=err,
            duration_s=round(time.perf_counter() - t0, 3),
            prompt_tokens=u.prompt_tokens, cached_tokens=u.cached_tokens, output_tokens=u.output_tokens,
            provider_used=u.provider_used, model_used=u.model_used, key_slot=u.key_slot,
            fallback_triggered=u.fallback_triggered,
            shared_prefix_chars=_common_prefix(prev, prompt) if prev is not None else None,
        ))
        self.last_prompt[family] = prompt
        log.info("[rewrite] %-7s %-24s %s", purpose, role.model, "ok" if err is None else f"FAILED {err}")
        if err is not None:
            raise _StepFailed(purpose, role.model, err, ids)
        return resp

    @property
    def last_model(self) -> str:
        """The model that really answered the latest call (a backup may have stepped in)."""
        return self.calls[-1].model_used or self.calls[-1].model


def rewrite_resume(report: GradingReport, rewriter: ModelRole, judge: ModelRole, jd: str | None = None
                   ) -> RewriteReport:
    if rewriter.model == judge.model:
        raise ValueError(f"Layer B must be independent: JUDGE_MODEL equals REWRITER_MODEL ({judge.model})")

    weak = [b for b in report.bullets if b.needs_rewrite and b.avg_score is not None]
    skipped = [b.bullet_id for b in report.bullets if b not in weak]
    states = {b.bullet_id: _State(b) for b in weak}
    run = _Runner(rewriter, judge)
    facts = report.verified_facts
    failure: RewriteError | None = None

    def gate(n: int, items: dict[str, str], ids: list[str]) -> list[str]:
        """Layer A on this round's outputs; returns ids that passed A (to be judged)."""
        passed = []
        wrote = run.last_model
        for bid in ids:
            st = states[bid]
            text = items.get(bid)
            if text is None:
                st.attempts.append(Attempt(n=n, rewritten=None, layer_a_passed=False, rewriter_used=wrote, violations=[Violation(
                    layer="A", kind="missing_output",
                    detail="No rewrite was returned for this bullet_id. Return exactly one item for it.")]))
                continue
            try:
                res = check_rewrite(st.bullet.text, text, facts)
            except Exception as e:  # noqa: BLE001
                raise _StepFailed("layer_a", None, f"{type(e).__name__}: {e} (bullet {bid})",
                                  [b for b, s in states.items() if s.status is None]) from e
            st.attempts.append(Attempt(n=n, rewritten=text, layer_a_passed=res.passed, violations=res.violations,
                                       rewriter_used=wrote))
            if res.passed:
                st.placeholders = res.placeholders
                passed.append(bid)
        return passed

    def judge_round(purpose: str, ids: list[str]) -> None:
        if not ids:
            return
        pairs = [{"bullet_id": b, "original": states[b].bullet.text, "rewritten": states[b].attempts[-1].rewritten}
                 for b in ids]
        resp: LlmJudgeResponse = run.call(purpose, judge, build_judge_prompt(facts, pairs), LlmJudgeResponse, ids)
        verdicts = {i.bullet_id: i for i in resp.items}
        missing = [b for b in ids if b not in verdicts]
        if missing:
            raise _StepFailed(purpose, judge.model, f"judge returned no verdict for missing bullet(s) "
                              f"{', '.join(missing)}", ids)
        for b in ids:
            att, v = states[b].attempts[-1], verdicts[b]
            att.layer_b_passed = v.verdict == "pass"
            att.judge_used = run.last_model
            if not att.layer_b_passed:
                issues = v.issues or []
                att.violations = [Violation(
                    layer="B", kind="scope_inflation", scope_type=i.type, span=i.rewritten_span,
                    detail=f"Layer B ({i.type}): '{i.rewritten_span}'"
                           + (f" vs original '{i.original_span}'" if i.original_span else "")
                           + f": {i.explanation}",
                ) for i in issues] or [Violation(layer="B", kind="scope_inflation",
                                                 detail="Layer B: the rewrite claims more than the original.")]

    def settle(n: int) -> None:
        for st in states.values():
            if st.status is None and len(st.attempts) == n:
                att = st.attempts[-1]
                if att.layer_a_passed and att.layer_b_passed:
                    att.adopted = True
                    st.status = "accepted" if n == 1 else "accepted_after_retry"
                elif n == 2:
                    st.status = "fallback_original"

    try:
        if weak:
            ids = list(states)
            first = build_rewrite_prompt(weak, facts, jd)
            resp: LlmRewriteResponse = run.call("rewrite", rewriter, first, LlmRewriteResponse, ids)
            judge_round("judge", gate(1, {i.bullet_id: i.rewritten for i in resp.items}, ids))
            settle(1)

            failed = [b for b, s in states.items() if s.status is None]
            if failed:
                retry = first + build_retry_suffix(
                    {b: (states[b].attempts[-1].rewritten, states[b].attempts[-1].violations) for b in failed})
                resp = run.call("retry", rewriter, retry, LlmRewriteResponse, failed)
                judge_round("rejudge", gate(2, {i.bullet_id: i.rewritten for i in resp.items}, failed))
                settle(2)
    except _StepFailed as f:
        unfinished = [b for b, s in states.items() if s.status is None]
        failure = RewriteError(failed_step=f.step, model=f.model, error=f.error, bullet_ids=unfinished,
                               hint=_hint(f.step, f.error))
        for b in unfinished:
            states[b].status = "not_finished"
        log.error("[rewrite] stopped at step '%s' (%s): %s", f.step, f.model or "local", f.error)

    bullets = []
    for b, st in states.items():
        adopted = next((a for a in st.attempts if a.adopted), None)
        bullets.append(BulletRewrite(
            bullet_id=b, original=st.bullet.text,
            final=adopted.rewritten if adopted else st.bullet.text,
            status=st.status,
            fallback_reason="failed_twice" if st.status == "fallback_original" else None,
            placeholders=st.placeholders if adopted else [],
            attempts=st.attempts,
        ))
    all_attempts = [a for s in states.values() for a in s.attempts]
    stats = RewriteStats(
        to_rewrite=len(weak),
        accepted=sum(b.status == "accepted" for b in bullets),
        accepted_after_retry=sum(b.status == "accepted_after_retry" for b in bullets),
        fallback_original=sum(b.status == "fallback_original" for b in bullets),
        not_finished=sum(b.status == "not_finished" for b in bullets),
        layer_a_blocks=sum(not a.layer_a_passed for a in all_attempts),
        layer_b_blocks=sum(a.layer_b_passed is False for a in all_attempts),
        placeholders=sum(len(b.placeholders) for b in bullets),
    )
    return RewriteReport(
        resume_id=report.resume_id, rewriter_model=rewriter.model, judge_model=judge.model,
        prompt_version=PROMPT_VERSION, jd_provided=bool(jd), completed=failure is None, failure=failure, bullets=bullets,
        skipped=skipped, stats=stats, calls=run.calls,
    )
