import pytest

from resume_revision.grading import PanelFailed, PanelMember, grade_resume
from resume_revision.grading.facts import ground_facts
from resume_revision.grading.mock import MockClient
from resume_revision.grading.panel import aggregate
from resume_revision.llm_client import _FENCE
from resume_revision.reader import read_resume
from resume_revision.schemas import Bullet, LlmBulletGrade, LlmGradingResponse, RubricAnswers, VerifiedFacts


def _answers(score: int) -> RubricAnswers:
    flags = [True] * score + [False] * (5 - score)
    return RubricAnswers(action_verb=flags[0], quantified=flags[1], specific_detail=flags[2],
                         clear_impact=flags[3], concise=flags[4])


def _resp(scores: dict[str, int]) -> LlmGradingResponse:
    return LlmGradingResponse(grades=[LlmBulletGrade(bullet_id=k, answers=_answers(v)) for k, v in scores.items()],
                              facts=VerifiedFacts())


BULLETS = [Bullet(bullet_id=f"b{i}", text=f"bullet {i}", page=1) for i in (1, 2, 3)]


def test_wide_gap_forces_rewrite_even_with_good_average():
    out = aggregate(BULLETS, {"A": _resp({"b1": 3, "b2": 4, "b3": 2}), "B": _resp({"b1": 5, "b2": 4, "b3": 3})},
                    ["A", "B"])
    b1, b2, b3 = out
    assert b1.scores == [3, 5] and b1.avg_score == 4.0 and b1.needs_rewrite  # gap 2
    assert any("disagree" in r for r in b1.reasons)
    assert b2.avg_score == 4.0 and not b2.needs_rewrite
    assert b3.avg_score == 2.5 and b3.needs_rewrite


def test_missing_model_and_missing_bullet():
    out = aggregate(BULLETS, {"A": _resp({"b1": 5, "b2": 1})}, ["A", "B"])
    assert out[0].scores == [5] and not out[0].needs_rewrite and "panel incomplete" in out[0].reasons[0]
    assert out[1].needs_rewrite
    assert out[2].scores == [] and out[2].avg_score is None and "ungraded" in out[2].reasons[0]


def test_ground_facts_drops_hallucinations():
    text = "Built Redis cache cutting latency by 40% for 12k users; trained on 50,000 tickets (ResumeLens)"
    facts, dropped = ground_facts(
        [VerifiedFacts(tools=["Redis", "Kafka"], metrics=["40% latency reduction", "35% cost cut"],
                       projects=["ResumeLens"]),
         VerifiedFacts(tools=["redis"], metrics=["50000 tickets", "fast"], projects=["[NAME]'s site"])],
        text,
    )
    assert facts.tools == ["Redis"] and facts.projects == ["ResumeLens"]
    assert facts.metrics == ["40% latency reduction", "50000 tickets"]  # 50,000 == 50000
    reasons = {d.value: d.reason for d in dropped}
    assert "Kafka" in reasons and "35% cost cut" in reasons and "fast" in reasons and "[NAME]'s site" in reasons


def test_panel_runs_concurrently(samples):
    report = read_resume(samples / "sample_resume.pdf")
    members = [PanelMember("A", MockClient(delay_s=0.6)), PanelMember("B", MockClient(delay_s=0.6, strict=True))]
    g = grade_resume(report, members)
    t = g.timing
    assert t.sum_of_calls_s >= 1.2
    assert t.wall_clock_s < 0.9  # ≈ max(A, B), not A + B
    assert t.concurrent and g.panel_complete
    assert {d.value for d in g.dropped_facts} >= {"Kafka"}  # planted mock hallucination
    assert "Kafka" not in g.verified_facts.tools
    flagged = {b.bullet_id for b in g.bullets if b.needs_rewrite}
    assert {"b2", "b4", "b6", "b8"} <= flagged and "b1" not in flagged


def test_one_model_down_degrades_all_down_fails(samples):
    report = read_resume(samples / "sample_resume.pdf")
    g = grade_resume(report, [PanelMember("A", MockClient()), PanelMember("B", MockClient(fail=True))])
    assert not g.panel_complete and all(len(b.scores) == 1 for b in g.bullets)
    with pytest.raises(PanelFailed):
        grade_resume(report, [PanelMember("A", MockClient(fail=True)), PanelMember("B", MockClient(fail=True))])


def test_image_only_cannot_be_graded(samples):
    with pytest.raises(ValueError, match="no usable text layer"):
        grade_resume(read_resume(samples / "image_only.pdf"), [PanelMember("A", MockClient())])


def test_code_fence_stripping():
    assert _FENCE.sub("", '```json\n{"a": 1}\n```') == '{"a": 1}'


def test_metrics_drop_bare_numbers_and_fragments():
    text = "reducing API latency by 40% for 12k daily users; cutting runs from 9 per week to 1"
    facts, dropped = ground_facts([VerifiedFacts(metrics=[
        "40%", "1", "12k daily users", "9 per week", "reducing API latency by 40%",
        "cutting runs from 9 per week to 1"])], text)
    assert facts.metrics == ["12k daily users", "reducing API latency by 40%", "cutting runs from 9 per week to 1"]
    assert {d.value for d in dropped} == {"40%", "1", "9 per week"}


def test_spelled_out_quantities_are_metrics():
    text = "led rollout across ten schools; met twice a week with the CFO"
    facts, dropped = ground_facts([VerifiedFacts(metrics=["ten schools", "twice a week", "twelve teams", "great results"])], text)
    assert facts.metrics == ["ten schools", "twice a week"]
    assert {d.value for d in dropped} == {"twelve teams", "great results"}


def test_ground_facts_uses_shared_number_normalization():
    facts, dropped = ground_facts([VerifiedFacts(metrics=["1k records migrated", "35% cut"])],
                                  "Migrated 1,000 records across ten schools")
    assert facts.metrics == ["1k records migrated"] and [d.value for d in dropped] == ["35% cut"]
