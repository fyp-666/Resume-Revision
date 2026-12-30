"""Phase 3 flow: batch rewrite → Layer A → Layer B → bounded retry → fallback / partial report.

Spec §5–§8, test table §9.2. All offline: a scripted client plays the two models.
"""

from __future__ import annotations

import json

import pytest

from resume_revision.cli import main
from resume_revision.rewrite import ModelRole, rewrite_resume
from resume_revision.rewrite import pipeline as rw_pipeline
from resume_revision.rewrite.report import render_markdown
from resume_revision.schemas import (
    GradedBullet,
    GradingReport,
    LlmJudgeResponse,
    LlmRewriteResponse,
    ModelVote,
    PanelTiming,
    RubricAnswers,
    Usage,
    VerifiedFacts,
)

RW, JG = "rewriter-model", "judge-model"

ORIG = {
    "b1": "Utilized QuickBooks daily to process checks, credits, deposits, and expenses for clients and "
          "reconciling accounts",
    "b2": "Graded approximately ~300 student assignments over course of semester, ensuring consistent "
          "evaluation standards",
    "b3": "Contributed to wage projections and reformatting trial balances 2-3 times per week",
    "b4": "Independently posted 10 daily journal entries and contributed to accurate preparation of monthly "
          "financial reports",  # strong bullet: not rewritten
}
GOOD = {
    "b1": "Processed daily checks, credits, deposits and expenses in QuickBooks and reconciled client accounts",
    "b2": "Graded about 300 student assignments per semester against consistent evaluation standards",
    "b3": "Prepared wage projections and reformatted trial balances two to three times weekly",
}
FAKE_METRIC = "Processed 500+ transactions in QuickBooks and NetSuite, cutting reconciliation time by 30%"
SCOPE = "Led grading for about 300 student assignments and set evaluation standards for the course"
FACTS = VerifiedFacts(tools=["QuickBooks", "Excel"], metrics=["~300 student assignments", "2-3 times per week",
                                                              "10 daily journal entries"])


def _answers(ok: bool) -> RubricAnswers:
    return RubricAnswers(action_verb=ok, quantified=ok, specific_detail=ok, clear_impact=ok, concise=ok)


def grading_report(weak=("b1", "b2", "b3")) -> GradingReport:
    bullets = []
    for bid, text in ORIG.items():
        bad = bid in weak
        votes = [ModelVote(model=m, score=1 if bad else 5, answers=_answers(not bad)) for m in ("A", "B")]
        bullets.append(GradedBullet(bullet_id=bid, text=text, scores=[v.score for v in votes],
                                    avg_score=1.0 if bad else 5.0, score_gap=0, needs_rewrite=bad, votes=votes))
    return GradingReport(resume_id="resume_test", panel=["A", "B"], routing_rule="r", panel_complete=True,
                         bullets=bullets, verified_facts=FACTS,
                         timing=PanelTiming(wall_clock_s=0, sum_of_calls_s=0, max_call_s=0, concurrent=True, calls=[]),
                         jd_provided=False)


def rw(**items) -> dict:
    return {"items": [{"bullet_id": k, "rewritten": v, "facts_used": [], "placeholders": []} for k, v in items.items()]}


def jd(**verdicts) -> dict:
    out = []
    for k, v in verdicts.items():
        issues = [] if v == "pass" else [{"type": "verb_upgrade", "original_span": "Graded",
                                          "rewritten_span": "Led grading", "explanation": "grader became lead"}]
        out.append({"bullet_id": k, "verdict": v, "issues": issues})
    return {"items": out}


class Scripted:
    """Plays both models from queues; records every call."""

    def __init__(self, rewriter: list, judge: list):
        self.queues = {RW: list(rewriter), JG: list(judge)}
        self.calls: list[tuple[str, str]] = []  # (model, prompt)

    def generate_json(self, model, prompt, schema, images=None, usage=None):
        self.calls.append((model, prompt))
        nxt = self.queues[model].pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        if usage is not None:
            usage.append(Usage(prompt_tokens=len(prompt) // 4, cached_tokens=7, output_tokens=20))
        assert schema in (LlmRewriteResponse, LlmJudgeResponse)
        return schema.model_validate(nxt)

    def prompts(self, model):
        return [p for m, p in self.calls if m == model]


def run(rewriter, judge, report=None):
    c = Scripted(rewriter, judge)
    rep = rewrite_resume(report or grading_report(), ModelRole(RW, c), ModelRole(JG, c))
    by = {b.bullet_id: b for b in rep.bullets}
    # AC5: never more than 4 calls, never more than 2 attempts per bullet
    assert len(rep.calls) <= 4 and all(len(b.attempts) <= 2 for b in rep.bullets)
    return rep, by, c


# P1 + P5 (format changes pass) + usage recorded
def test_all_clean_first_pass():
    rep, by, c = run([rw(**GOOD)], [jd(b1="pass", b2="pass", b3="pass")])
    assert rep.completed and rep.failure is None
    assert {b.status for b in rep.bullets} == {"accepted"}
    assert by["b2"].final == GOOD["b2"] and by["b3"].final == GOOD["b3"]  # ~300→about 300, 2-3→two to three
    assert rep.skipped == ["b4"]
    assert [x.purpose for x in rep.calls] == ["rewrite", "judge"]
    assert rep.calls[0].cached_tokens == 7 and rep.calls[0].prompt_tokens
    assert rep.stats.accepted == 3 and rep.stats.fallback_original == 0
    assert all(a.adopted for b in rep.bullets for a in b.attempts)


# P2: planted fake metric/tool, blocked twice by Layer A → fallback; P10 retry prompt contract
def test_fake_metric_blocked_retried_then_fallback():
    rep, by, c = run([rw(b1=FAKE_METRIC, b2=GOOD["b2"], b3=GOOD["b3"]), rw(b1=FAKE_METRIC)],
                     [jd(b2="pass", b3="pass")])
    b1 = by["b1"]
    assert b1.status == "fallback_original" and b1.fallback_reason == "failed_twice"
    assert b1.final == ORIG["b1"]
    assert [a.layer_a_passed for a in b1.attempts] == [False, False]
    assert all(a.layer_b_passed is None and not a.adopted for a in b1.attempts)
    kinds = {v.kind for v in b1.attempts[0].violations}
    assert {"unknown_number", "unknown_tool"} <= kinds
    assert [x.purpose for x in rep.calls] == ["rewrite", "judge", "retry"]  # no rejudge: A failed again
    # Layer B never saw b1's bad rewrite
    assert FAKE_METRIC not in c.prompts(JG)[0]
    # P10: retry = first prompt verbatim + RETRY block with the exact violation text
    first, retry = c.prompts(RW)
    assert retry.startswith(first) and "<<<RETRY" in retry[len(first):]
    for v in b1.attempts[0].violations:
        assert v.detail in retry[len(first):]
    assert rep.calls[2].shared_prefix_chars == len(first)
    assert rep.stats.layer_a_blocks == 2 and rep.stats.fallback_original == 1


# P3: scope inflation passes A, blocked twice by B → fallback; P11 judge prompt prefix
def test_scope_inflation_blocked_by_layer_b_then_fallback():
    rep, by, c = run([rw(b1=GOOD["b1"], b2=SCOPE, b3=GOOD["b3"]), rw(b2=SCOPE)],
                     [jd(b1="pass", b2="fail", b3="pass"), jd(b2="fail")])
    b2 = by["b2"]
    assert b2.status == "fallback_original" and b2.final == ORIG["b2"]
    assert [(a.layer_a_passed, a.layer_b_passed) for a in b2.attempts] == [(True, False), (True, False)]
    v = b2.attempts[0].violations[0]
    assert v.layer == "B" and v.kind == "scope_inflation" and v.scope_type == "verb_upgrade"
    assert [x.purpose for x in rep.calls] == ["rewrite", "judge", "retry", "rejudge"]
    j1, j2 = c.prompts(JG)
    assert j1.split("<<<PAIRS")[0] == j2.split("<<<PAIRS")[0]  # J0 + J1 shared
    assert rep.calls[3].shared_prefix_chars >= len(j1.split("<<<PAIRS")[0])
    assert by["b1"].status == "accepted" and rep.stats.layer_b_blocks == 2


# P4
def test_fix_on_retry():
    rep, by, _ = run([rw(b1=FAKE_METRIC, b2=GOOD["b2"], b3=GOOD["b3"]), rw(b1=GOOD["b1"])],
                     [jd(b2="pass", b3="pass"), jd(b1="pass")])
    b1 = by["b1"]
    assert b1.status == "accepted_after_retry" and b1.final == GOOD["b1"]
    assert [a.adopted for a in b1.attempts] == [False, True]
    assert rep.stats.accepted_after_retry == 1


# P6
def test_missing_bullet_goes_to_retry():
    rep, by, _ = run([rw(b1=GOOD["b1"], b2=GOOD["b2"]), rw(b3=GOOD["b3"])],
                     [jd(b1="pass", b2="pass"), jd(b3="pass")])
    assert by["b3"].attempts[0].violations[0].kind == "missing_output"
    assert by["b3"].status == "accepted_after_retry"


# P7
def test_judge_failure_gives_partial_report():
    rep, by, _ = run([rw(**GOOD)], [RuntimeError("503 UNAVAILABLE")])
    assert not rep.completed
    f = rep.failure
    assert f.failed_step == "judge" and f.model == JG and "503" in f.error and f.hint
    assert sorted(f.bullet_ids) == ["b1", "b2", "b3"]
    for b in rep.bullets:
        assert b.status == "not_finished" and b.final == b.original
        assert not any(a.adopted for a in b.attempts)


# P8
def test_rewriter_failure_stops_everything():
    rep, by, c = run([RuntimeError("429 RESOURCE_EXHAUSTED")], [])
    assert not rep.completed and rep.failure.failed_step == "rewrite"
    assert "quota" in rep.failure.hint.lower()
    assert c.prompts(JG) == []
    assert {b.status for b in rep.bullets} == {"not_finished"}


# P8b
def test_layer_a_exception_is_a_failure(monkeypatch):
    def boom(*a, **k):
        raise ValueError("cannot parse")

    monkeypatch.setattr(rw_pipeline, "check_rewrite", boom)
    rep, by, c = run([rw(**GOOD)], [])
    assert not rep.completed
    assert rep.failure.failed_step == "layer_a" and rep.failure.model is None and "cannot parse" in rep.failure.error
    assert c.prompts(JG) == []


# P8c
def test_failure_during_retry_keeps_finished_bullets():
    rep, by, _ = run([rw(b1=FAKE_METRIC, b2=GOOD["b2"], b3=GOOD["b3"]), RuntimeError("504 DEADLINE_EXCEEDED")],
                     [jd(b2="pass", b3="pass")])
    assert not rep.completed and rep.failure.failed_step == "retry" and rep.failure.bullet_ids == ["b1"]
    assert by["b2"].status == "accepted" and by["b3"].status == "accepted"
    assert by["b1"].status == "not_finished" and by["b1"].final == ORIG["b1"]


def test_judge_skipping_a_bullet_is_a_failure():
    rep, by, _ = run([rw(**GOOD)], [jd(b1="pass", b2="pass")])
    assert not rep.completed and rep.failure.failed_step == "judge" and "b3" in rep.failure.error


# P12
def test_judge_must_differ_from_rewriter():
    c = Scripted([], [])
    with pytest.raises(ValueError):
        rewrite_resume(grading_report(), ModelRole(RW, c), ModelRole(RW, c))


# P13
def test_nothing_to_rewrite():
    rep, by, c = run([], [], report=grading_report(weak=()))
    assert rep.completed and rep.bullets == [] and rep.calls == [] and len(rep.skipped) == 4


# P15 + D6: readable report keeps blocked attempts as "not adopted" with reasons
def test_markdown_report():
    rep, _, _ = run([rw(b1=FAKE_METRIC, b2=GOOD["b2"], b3=GOOD["b3"]), rw(b1=FAKE_METRIC)],
                    [jd(b2="pass", b3="pass")])
    md = render_markdown(rep)
    assert "NOT ADOPTED" in md and FAKE_METRIC in md
    assert rep.bullets[0].attempts[0].violations[0].detail in md
    assert "INCOMPLETE" not in md

    rep2, _, _ = run([rw(**GOOD)], [RuntimeError("503 UNAVAILABLE")])
    head = render_markdown(rep2).strip().splitlines()[:4]
    assert "INCOMPLETE" in head[0] or "INCOMPLETE" in head[1]
    assert any("judge" in line and JG in line for line in head)


def test_retry_prompt_mentions_weak_rubric_items_and_facts():
    _, _, c = run([rw(**GOOD)], [jd(b1="pass", b2="pass", b3="pass")])
    p = c.prompts(RW)[0]
    assert "QuickBooks" in p.split("<<<BULLETS")[0]  # facts come before the bullets (stable prefix)
    assert "[ADD:" in p and "quantified" in p


def test_judge_prompt_owns_placeholder_rules():
    _, _, c = run([rw(**GOOD)], [jd(b1="pass", b2="pass", b3="pass")])
    j = c.prompts(JG)[0].split("<<<PAIRS")[0]
    assert "placeholder_misuse" in j and "[ADD: revenue source]" in j
    assert "specific detail" in j.lower()
    assert "presented findings to supervisor" in j  # professional wording for the same work is not inflation  # placeholders may ask for a number OR a specific detail
    r = c.prompts(RW)[0].split("<<<FACTS")[0]
    assert "SPECIFIC DETAIL" in r and "NUMBER" in r


# P14 / CLI (mock): normal run writes json + md; judge_down writes only partial files, exit != 0
@pytest.mark.parametrize("plant,ok", [("format", True), ("fake_metric", True), ("scope", True),
                                       ("fix_on_retry", True), ("judge_down", False)])
def test_cli_rewrite_mock(tmp_path, plant, ok):
    p2 = tmp_path / "r.phase2.json"
    p2.write_text(grading_report().model_dump_json(), encoding="utf-8")
    out = tmp_path / "r.phase3.json"
    rc = main(["rewrite", str(p2), "--mock", "--plant", plant, "-o", str(out)])
    partial_json, partial_md = tmp_path / "r.phase3.partial.json", tmp_path / "r.phase3.partial.md"
    if ok:
        assert rc == 0 and out.exists() and out.with_suffix(".md").exists() and not partial_json.exists()
        data = json.loads(out.read_text(encoding="utf-8"))
        statuses = {b["status"] for b in data["bullets"]}
        if plant in ("fake_metric", "scope"):
            assert "fallback_original" in statuses
        if plant == "fix_on_retry":
            assert "accepted_after_retry" in statuses
        if plant == "format":
            assert "fallback_original" not in statuses
    else:
        assert rc != 0 and not out.exists() and partial_json.exists() and partial_md.exists()
        assert "INCOMPLETE" in partial_md.read_text(encoding="utf-8")[:300]


def test_attempts_name_the_models_that_really_answered():
    from resume_revision.rewrite.mock import MockRewriteClient
    from resume_revision.rewrite.prompts import PROMPT_VERSION

    class Switching(MockRewriteClient):
        """A backup answers every call after the first."""
        n = 0

        def generate_json(self, model, prompt, schema, images=None, usage=None):
            self.n += 1
            resp = super().generate_json(model, prompt, schema, images=images)
            usage.append(Usage(model_used=model if self.n == 1 else f"{model}-backup"))
            return resp

    rep = rewrite_resume(grading_report(weak=("b1",)), ModelRole("r", Switching("fix_on_retry")), ModelRole("j", Switching()))
    first, second = rep.bullets[0].attempts
    assert (first.rewriter_used, first.judge_used) == ("r", None)  # blocked by Layer A, never judged
    assert second.rewriter_used == "r-backup" and second.judge_used == "j" and second.adopted
    assert rep.prompt_version == PROMPT_VERSION and len(PROMPT_VERSION) == 8
